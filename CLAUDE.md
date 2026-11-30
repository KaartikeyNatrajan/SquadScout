# Squad Scout: context for Claude Code

AI agent for Fantasy Premier League. See README.md for the overview and layout, docs/architecture.md for diagrams, docs/walkthrough.md for a beginner's tour.

```
client --HTTP/SSE :8080--> langgraph_service (FastAPI + LangGraph, Python)
                              |-- gRPC :50051 --> fpl_data_service (Python + SQLite) --> FPL public API
                              '-- OpenAI API :8000 --> vLLM (local model)
```

## Environment (important)

- Windows laptop; everything builds and runs in **WSL (Ubuntu)**. Repo is at `/mnt/d/Projects/squad_scout`.
- Never install tooling on Windows. C: is low on disk; the WSL distro lives on D:.
- Files on `/mnt/d` don't emit inotify events: reloaders must poll (the Makefile sets `WATCHFILES_FORCE_POLLING`).
- Line endings must stay LF (`.gitattributes`, `.editorconfig`). The Makefile uses `.RECIPEPREFIX = >` instead of tabs.
- Toolchain: uv (one project per service: `fpl_data_service/`, `langgraph_service/`), grpcurl. System Python is 3.14. Everything is Python; the original Go data service lives in `legacy/` for reference only (not built or run).
- GPU: **RTX 2060 (Turing, sm_75), ~4-5 GB of VRAM free.** No bfloat16 (use `--dtype half`), no FP8 checkpoints; use AWQ/GPTQ 4-bit. FlashAttention is unavailable.
- vLLM lives in its own venv, `~/.venvs/vllm` (not in langgraph_service). Model: `Qwen/Qwen2.5-3B-Instruct-AWQ`, served as `squad-scout-llm`, `--tool-call-parser hermes`. The settings are in `infrastructure/vllm/vllm_start.sh`.

## Commands (run from repo root in WSL)

| | |
|---|---|
| `make setup` / `make proto` | install deps / regenerate gRPC code after editing the `.proto` |
| `make run-data` | data service (gRPC) :50051; restart it after editing its code (no auto-reload) |
| `make run-py` | FastAPI :8080, auto-reloads |
| `make vllm` | vLLM :8000; check with `bash infrastructure/vllm/smoke_test.sh` |
| `make chat Q="..."` / `make chat-stream Q="..."` | end-to-end test; the stream shows tool_start/tool_end events (Q may contain any quotes: Python builds the JSON) |
| `make test` / `make fmt` | all tests (no GPU, servers or network needed) / format + lint both services |
| `cd fpl_data_service && uv run pytest tests/test_<topic>.py -v` | one test module |
| `grpcurl -plaintext -d '{"name":"saka"}' localhost:50051 squadscout.v1.FplDataService/SearchPlayers` | call the data service directly (more examples at the top of `src/fpl_data/server.py`) |
| `sqlite3 fpl_data_service/data/fpl.db "select * from sync_log"` | inspect the cache |

## Conventions

- `proto/squadscout/v1/fpl.proto` is the contract and the single source of truth. Edit it, then run `make proto`. Generated code (`fpl_data_service/src/squadscout/`, `langgraph_service/src/squadscout/`) is git-ignored; `make proto` writes both. Only ever add fields/RPCs with new field numbers; the Python side must keep working.
- Data service: gRPC only (`grpc.aio`, no HTTP server), health + reflection registered; stdlib `sqlite3`; `httpx` for the FPL API; Pydantic models for the FPL JSON. Handlers are plain `async` methods on `FplService` that raise `ServiceError`; `server.py` maps them to gRPC status codes. All database access happens on the event loop thread with no `await` inside a transaction, so one connection is enough.
- **Schema changes:** `src/fpl_data/db/schema.sql` is applied on startup (must be idempotent). After changing it, bump `SCHEMA_VERSION` in `db/store.py`: `Store.open` then drops and rebuilds every table (it's a re-downloadable cache). Add renamed/removed tables to `_ALL_TABLES`.
- Data service layering (see `docs/architecture.md`): `handlers` → `manager` / `projection` / `squad` / `lineup` / `optimizer` → `db` / `fpl` (`refresh` is run by `main.py`'s timer). `db` returns its own row types (never protobuf); `squad`, `lineup`, `projection` and `optimizer` are pure (no I/O), so the optimizer can run in a worker thread (`asyncio.to_thread`). Money is stored in tenths of £m (`now_cost` 95 = £9.5m) and converted to £m only in `handlers/convert.py`.
- Do arithmetic in the data service, not in the model: budgets, hits, totals, rule checks. Rule breaks in `EvaluateTransfers` are returned as plain-word `violations`, not gRPC errors.
- A transfer is worth the change in the projected points of the **best starting eleven** (`lineup.py`), not the sum of 15 players. `EvaluateTransfers.projected_points_net` and `SuggestTransfers` use the same rule and agree (a test checks it). Projections are never negative (the optimizer's pruning relies on it).
- gRPC error codes: InvalidArgument (bad request), NotFound (with a recovery hint), FailedPrecondition, Unavailable (FPL down or rate-limiting, and a manager's team isn't saved yet), Internal.
- Tests never hit the network: `tests/fake_fpl.py` is a fake FPL API (an `httpx.MockTransport`) serving the saved responses in `tests/testdata/` (bootstrap, fixtures, `/event/{1..5}/live/`, manager teams 1 and 6). Tests that check exact values depend on that snapshot.
- Python: all addresses and settings live in `src/config.py` (env / `.env`). Tools catch `grpc.aio.AioRpcError` and return an `ERROR: ...` string so the model can say "data unavailable" instead of crashing.
- Tool docstrings are written for the model. Keep the tool list small and the arguments simple.

## FPL API gotchas

- Send a browser-like User-Agent (403 otherwise). It rate-limits with **429** after many requests, especially around deadlines; a failed refresh retries after 1 minute.
- Many decimals arrive as strings (`"form": "6.2"`, `"expected_goals"`), and some numbers are null (scores, `chance_of_playing_next_round`: null = no concerns, 0 = out). Type nullable fields as `X | None` in the Pydantic models. Python's `round()` rounds halves to even; use `handlers/convert.round2` for anything sent to the caller.
- A manager's picks are only public after the deadline (404 before). After a Free Hit the squad reverts, so the service shows the previous gameweek's squad.
- Free transfers aren't published: `manager/rules.py` rebuilds them from the history. **No free transfer is gained in a Wildcard/Free Hit week** (checked against 343 recorded gameweeks of 61 real teams: 100% match; the alternative got 6 wrong). Purchase prices aren't published either: for players held since the start we use their price in the team's first gameweek (`/element-summary/{id}/`, stored forever in `player_prices`); only if that download fails is a selling price an estimate.
- Players who leave the Premier League mid-season stay in the bootstrap **at their old club**, with status `u` and news like "Has joined Al Hilal permanently" (106 of 675 players on 2026-11-29; `u` also covers loans elsewhere and "not included in squad"). Anything meaning "players at a club today" must leave out status `u` (`GetHeadToHead` players do; `MatchEvent.player_id` doesn't yet).
- FPL only shows a squad as of the last deadline, so the manager's later transfers are invisible. `EvaluateTransfers`/`SuggestTransfers` accept `current_squad_ids`, `current_bank` and `free_transfers_available` to override that.
- Rate limiting: the client allows 4 requests at once, honours `Retry-After` on 429 (waits up to 10 s, 2 retries), and otherwise raises `RateLimitedError`; `main.refresh_all` then waits as long as FPL asked before the next refresh.
- Transfer sentiment: `transfers_in/out_event` are per gameweek (reset at each deadline); the season totals feed `transfer_snapshots` (one per refresh, kept 8 days) so `net_transfers_24h` works across a deadline and stays unset until a snapshot 24-30 h old exists. `price_change_percent` is undocumented by FPL; we read it as progress towards the next price change (-100 fall .. +100 rise, ~0 after a change, sign follows net transfers) and its projections as that progress after the next 1-3 daily price updates (`sentiment.py` documents this). Thresholds: 0.5% of all managers = "heavily", 0.1% = "being" bought/sold (about the top 2.5% / 10% of players).
- FPL only publishes expected points (`ep_next`) for the next gameweek; `projection.py` estimates several (recent minutes and points shrunk towards the position average, availability, fixture difficulty). Constants were backtested on gameweeks 4-6: MAE 1.19 vs 1.25 for "his recent average" (2.62 vs 2.74 for regular starters); modest, football is noisy.

## Current state (2026-11-29)

- The data service was ported from Go to Python (2026-10-14). Port verified by sending 45 requests (all 10 RPCs, errors included) to both services against live FPL data: responses were identical. Go version: `legacy/fpl_data_service_go/`.
- Data service: all 13 RPCs (see README) work with live data, including `SuggestTransfers` (1-3 transfers, ~0.1-0.4 s). 384 pytest tests (agent: 54). Schema version 9.
- News (`fpl_data/news/`, `db/news.py`, `handlers/news.py`, RPCs `GetPlayerNews`/`GetTeamNews`): `main.news_forever` runs `NewsRefresher` on its own loop (checks every 10 min, reads the feeds when the data is over 1 h old, so a broken feed never delays FPL data). Sources are only publisher RSS (BBC, Guardian, Sky `rss/11661`) and Google News RSS (2 searches per club, `when:3d`). Stories are kept 3 days (`db/news.RETENTION`) and stored with the snippet the model is shown, built at ingest. **Code retrieves, the model interprets:** topics are not verdicts; never add a "status: injured" derived from keywords. Matching rules are in the `matching.py` docstring (full names always; a unique 4+ letter surname alone; shared or everyday-word surnames only with team context; one-word names must be capitalised; longest names are consumed first). `MANAGERS` in `matching.py` needs editing when managers change. Quality is measured with `tests/news_eval.py` against `tests/testdata/news_eval.json` (133, tuned on) and `news_eval_heldout.json` (60, honest numbers: story precision 0.89, recall 0.93); `news_eval_players.json` is the squad list those headlines need. Add new mistakes you find to the labeled set and keep the floors in `tests/test_news_eval.py` passing. The agent has no news tools yet; a `Player.news_items` count is not implemented.
- Requests are answered from SQLite. The background timer (every 10 min) refreshes bootstrap and fixtures when > 1 h old, and per-gameweek stats from `/event/{gw}/live/` (one download covers every player; the current and previous gameweeks refresh hourly, older ones are downloaded once). Freshness is tracked in `sync_log`.
- The only FPL call during a request: a manager's team (4-5 calls) the first time it's asked about in a gameweek. It's then saved in `manager_teams` until the next deadline (picks are hidden until then), survives restarts, and is served stale with a note if FPL is down.
- Head to head (`history/`, `head_to_head.py`, `db/results.py`, `handlers/head_to_head.py`, RPC `GetHeadToHead`, plus `head_to_head` lines on `GetFixtures`/`GetPlayerFixtures`): results with scorers, assists, own goals, penalties and red cards live in `match_results`/`match_events`, keyed by season and identified by FPL's lasting `code` (clubs and players; `teams.code`/`players.code` were added for this). Past seasons (the 5 before the current one) come from the vaastav archive on GitHub (`ARCHIVE_BASE_URL`), downloaded once by `HistoryRefresher` on its own timer (`main.repeat_forever`, shared with news; a failed season is retried 10 min later). The current season is rewritten from FPL's `/fixtures/` `stats` on every fixtures refresh. The current season label comes from the stored fixtures (`history/seasons.current`), not the clock, so tests are deterministic. Tests use `tests/fake_archive.py` with a real slice in `tests/testdata/archive/` (2024-25 and 2025-26: Arsenal v Liverpool, Ipswich, Sunderland). The "players today" list leaves out players with status `u` (left or on loan, see FPL API gotchas). Agent tool: `get_head_to_head(team, opponent)`, by club name.
- Club names other than FPL's ("Manchester City", "Tottenham") live in one place, `fpl_data/team_names.py`, used by team lookup (`ServiceBase.lookup_team`) and news.
- A match's side (`player_gameweek_matches.team_id`) is the player's club when the gameweek was first saved, kept on re-download. After a cache rebuild, a player who has since moved club has `team_id` NULL for fixtures his current club wasn't in, sent as `MatchResult.side_unknown` (about 25 rows live).
- Player stats are per gameweek (FPL's totals); FPL only splits minutes and points per match. `GetPlayerRecentForm.last_n` counts gameweeks.
- Agent model: `LLM_PROVIDER` in `langgraph_service/.env` picks `vllm` (default) or `anthropic` (Claude; defaults `claude-haiku-5-5` at effort `low`, set deliberately because Opus 5.5 cost 40x more for the same question). The server logs the model at startup and, per chat, every model call's tokens (input, cache read/write, output) and cost (`agent/usage.py`, a LangChain callback; prices in `PRICES`). Claude prompt caching: a marker on the system prompt plus top-level automatic caching (`CACHE_MARKER` in `graph.py`); keep `SYSTEM_PROMPT` and `TOOLS` unchanged during a conversation or the cache is lost. vLLM uses its own prefix caching (`--enable-prefix-caching`). Tool results are compact text from `agent/format.py`, not JSON (a player is ~1,400 characters instead of ~3,700; a manager's team ~3,400 instead of ~41,000). `format.py` already has a formatter for every planned tool's RPC (head to head, recent form, player fixtures, player/team news, find players, transfer trends, evaluate/suggest transfers; 2-15x smaller than the JSON live), unit-tested in `tests/test_format.py`; a new tool only needs to call it.
- Agent context: when a request carries `fpl_team_id`, the server loads the team itself (`agent/context.py`) and puts its summary in front of the question, labelled, in the first user message (never the system prompt, which must stay identical for caching). Long conversations: for vLLM, `agent/trim.py` replaces the oldest tool results with a note to fit `VLLM_CONTEXT_BUDGET_TOKENS` (only in what's sent, never in the state); for Claude, Anthropic's context editing (beta `context-management-2025-06-27`, `clear_tool_uses_20250919`) clears old tool results past `CLAUDE_CLEAR_TOOL_RESULTS_AT_TOKENS`, keeping the newest 3. The system prompt has length rules (about 120 words / 5 bullets unless asked for detail).
- Agent: `TOOLS` has `search_players`, `get_fixtures`, `get_head_to_head` and `get_player_form`. `get_player_form(player_id, last_n)` needs an id from `search_players` (so 3 model calls); `SYSTEM_PROMPT` keeps general "how is X playing" questions on `search_players` alone and sends only recent-matches / last-N / trend questions to `get_player_form` (the RPC clamps `last_n` itself). `get_fixtures(team, next_n)` and `get_head_to_head(team, opponent)` take club names (the data service's `lookup_team` resolves them), so no `search_players` call is needed first (a `SYSTEM_PROMPT` rule says so); `get_fixtures` clamps `next_n` to 1-10 because 0 means "all remaining" in the RPC. `GetFixtures` writes each `Fixture.head_to_head` from the requested club's side (also for its away games) and returns that club as `GetFixturesResponse.team_id`/`team_name`; `format.fixtures` names it once in a header line. The old `get_player_gameweek_stats` tool was deleted (the model can't know gameweek numbers), and with it `tools._to_json`: every tool returns formatter text. The other RPCs have no tools yet (`next_steps.md` item 3). The usage log doesn't name the tools called; `make chat-stream` (`tool_start` events) shows them.
- The graph has a `nudge` node: a reply with no tool calls that promises a lookup ("let me fetch...") is sent back once (`MAX_NUDGES = 1`). It doesn't reliably help: Qwen2.5-3B tends to repeat the promise, and `/chat/stream` streams both drafts. Likely cause was `status: "a"` being opaque; `Player.availability` and `news` now spell it out, but the agent hasn't been re-tested with them.
- Regression tests for the agent: "How has Saka been playing?" and "How is Odegaard doing?".

## Next tasks

The prioritised task list lives in `next_steps.md` (keep it there, not here).

## Working style

- Test changes yourself: run the servers in the background, run `make test` and `make chat-stream`, and read the logs before reporting back.
- Don't hammer the FPL API while testing (429s); use the saved testdata and the fake API where possible.
- The owner is learning. Briefly explain the why behind non-obvious changes. When they ask for instructions rather than code, give step-by-step instructions (file, place, what to write) and don't write the code.
