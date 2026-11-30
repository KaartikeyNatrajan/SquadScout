# Next steps

Everything pending, in priority order (updated 2026-11-29). This is the only task list;
CLAUDE.md points here. Tiers: **P1** = next up; **P2** = needed for a usable product;
**P3** = improvements; **P4** = later or optional.

No UI is built in this repo: a separate person builds the frontend. This repo's job is a
backend whose API, data formats and streamed events are complete and documented, so the
frontend can be built against them.

## Priority overview

| # | Item | Tier | Where |
|---|---|---|---|
| 1 | Cost: usage logging, prompt caching, smaller prompts (partly done) | P1 | langgraph_service |
| 2 | App backend: users, conversations, API contract and UI events | P1 | langgraph_service (new app DB) |
| 3 | Agent tools for the existing RPCs (only the 2 transfer tools left) | P2 | langgraph_service |
| 3b | Agent strategy: the model reasons, code supplies candidates and checks | P2 | both services |
| 4 | Eval set for the agent, plus a backtest of transfer advice | P2 | langgraph_service |
| 5 | Mini league (one per user) | P2 | both services |
| 6 | Remove or rethink the nudge node | P2 | langgraph_service |
| 7 | Real login (replaces anonymous users) | P2 | langgraph_service |
| 8 | Lineup-aware captain candidates (input for the model's pick, item 3b) | P3 | fpl_data_service |
| 9 | Season rollover | P3 | fpl_data_service |
| 10 | Dockerfiles + docker-compose for both services and the app DB | P3 | infrastructure |
| 11 | Resilience tests (kill the data service mid-query) | P3 | both |
| 12 | Test snapshot with a real double gameweek | P3 | fpl_data_service |
| 13 | `Player.news_items` count; agent `get_team_news` tool | P4 | both |
| 14 | PuLP/OR-Tools optimiser (only if > 3 transfers needed) | P4 | fpl_data_service |
| 15 | Local model track: Qwen3-4B-AWQ trial vs the eval set | P4 | infrastructure |

Why this order: 1 because spend was already noticeable (a simple question cost $0.025 on
Opus 5.5, then the default model, vs $0.0006 on Haiku 5.5) and real conversations (long
history, big team payloads, several tool calls) cost many times more; the same work also
makes a small local model usable (its 4,096-token context is the limit there). 2 is the
base everything else stands on (follow-ups, remembered team, history, the frontend's
contract, mini league, login). 3 adds the tools that make the agent useful; 1 and 2
first means each new tool is built on the final shapes (formatters, caching, events).
3b is the direction for the agent's advice (see there): the model does the FPL thinking,
the data service supplies candidates and checks every recommendation.

---

## 1. Cost (P1)

Done (2026-11-01):

- **Measuring.** Every model call's input, cache-read, cache-write and output tokens and
  its cost are logged, plus a total per chat request (`agent/usage.py`; the server
  passes a `UsageTracker` to the graph as a callback). Prices are in `PRICES`; models
  not listed (vLLM) log tokens without a cost.
- **Default model.** `claude-haiku-5-5` at effort `low` (`config.py`, `.env.example`).
  Choose a bigger model deliberately after comparing on the eval set (item 4).
- **Prompt caching.** Claude: a cache marker on the system prompt (caches tools + system
  prompt) and top-level automatic caching (moves a marker to the end of the conversation
  on each call), `CACHE_MARKER` in `graph.py`. vLLM: `--enable-prefix-caching` in
  `vllm_start.sh`. Measured: the second model call of a question reads ~60% of its input
  from the cache; a repeated question within 5 minutes reads 99.8%.
- **Smaller tool results.** `agent/format.py`: compact text instead of JSON for
  `search_players` (~1,400 characters per player instead of ~3,700) and `get_fixtures`.

Measured on "How has Saka been playing?" (Haiku 5.5, low effort): $0.00058 before,
$0.00034 now (cold cache), $0.00018-0.00021 with a warm cache. Most of what's left is
output tokens (~300-400 per answer, at 5x the input price).

Also done (2026-11-01, second round):

- **Preloaded team.** When a request has `fpl_team_id`, the server calls `GetManagerTeam`
  itself and puts a compact summary (`format.manager_team`, ~3,400 characters instead of
  ~41,000 of JSON; each player with next-GW and 5-GW projections) in front of the
  question (`agent/context.py`). "Who should I captain?" is one model call, ~$0.0005.
  With conversations (item 2) this happens once, at the start.
- **Trimming.** vLLM: `agent/trim.py` swaps the oldest tool results for a short note
  when the request would pass `VLLM_CONTEXT_BUDGET_TOKENS` (2,500); the current
  question's results are never removed. Claude: Anthropic's context editing clears old
  tool results once input passes `CLAUDE_CLEAR_TOOL_RESULTS_AT_TOKENS` (20,000), keeping
  the newest 3 (checked live on Haiku 5.5). Both only matter once conversations exist.
- **Formatters for every planned tool** (2026-11-07): see item 3.
- **Shorter answers.** Length rules in `SYSTEM_PROMPT`. On four test questions: answer
  words -36%, output tokens -25%, cost -12% (output also counts hidden thinking, which the
  rule doesn't shorten).

Still to do:

- **Reuse earlier results** in follow-ups: a system-prompt rule, once conversations
  exist (item 2).
- **Thinking tokens.** Even at effort `low`, some answers spend most output tokens on
  hidden thinking (531 output tokens for a 73-word answer). Measure on the eval set
  before changing anything: less thinking may cost answer quality.
- **Check the quality** of the shorter answers on the eval set (item 4).

## 2. App backend: users, conversations, API contract, UI events (P1)

`langgraph_service` becomes the app backend, with its **own** database (Postgres; SQLite
in dev). Never put user data in the data service's SQLite: that is a disposable cache,
dropped on every schema bump. Use Alembic migrations here (user data must survive schema
changes).

```
frontend (someone else) --HTTPS/SSE--> app backend (FastAPI: users, conversations, agent) --gRPC--> fpl_data_service
                                         |
                                         v
                                      app database (permanent)
```

Layout inside `langgraph_service/src/`: `api/` (thin HTTP routes), `services/` (logic),
`db/` (tables, queries, migrations), `agent/` (as now), `config.py`.

### Tables

| Table | Columns | Notes |
|---|---|---|
| `users` | id, login id (anonymous id for now), `fpl_team_id` (nullable), `mini_league_id` (nullable), created_at | One FPL team and one mini league per user, so both live on `users`; no profile table |
| `conversations` | id, user_id, title, created_at, updated_at | |
| `messages` | conversation_id, role, text, ui_events (JSON), created_at | What the user *saw*; the frontend replays the last N |
| LangGraph checkpoints | per conversation (thread_id = conversation id) | What the *model* needs: full history incl. tool results and thinking |

`messages` and the checkpoints are deliberately separate: one is small and ready to
redraw, the other is complete.

### Behaviour

- **Team remembered:** `fpl_team_id` is saved the first time the user gives it (`PATCH
  /me`, or the agent spots it in a message). Each chat turn loads the user row into the
  graph state, so the agent never asks again. The squad itself isn't stored here: the
  data service caches it until the deadline and refetches after.
- **Follow-ups:** compile the graph with a checkpointer (`MemorySaver` in dev ->
  `langgraph-checkpoint-sqlite` -> Postgres). History is append-only: never edit earlier
  messages (breaks Claude's thinking blocks and the prompt cache).
- **Returning after days:** `GET /conversations/{id}/messages?limit=50` returns the last N
  messages with their UI events, so the frontend redraws text *and* the pitch. For the
  model, start a new conversation (the old one stays readable) since squads and gameweeks
  will have changed.
- **User context for the model:** at the start of a conversation the backend adds a short
  message: "team 123456, mini league 7890". Not in the system prompt (keeps it frozen
  for caching, item 1).
- **Play style comes from the conversation, not a stored setting.** The user says "I'm
  happy to take risks"; the system prompt tells the model to adapt (e.g. `max_hit`, safer
  or differential picks). It lasts for the conversation because it's in the history.
- **Login for now:** an anonymous user id the frontend generates and sends as a header
  (`X-User-Id`). Real login is item 7 and replaces only this part.

### HTTP API

```
GET    /me                PATCH /me                  (fpl_team_id, mini_league_id)
GET    /conversations     POST /conversations
GET    /conversations/{id}/messages?limit=50
POST   /conversations/{id}/chat                      (SSE stream, events below)
DELETE /conversations/{id}
```

### UI events (the SSE stream)

The model doesn't write the data the frontend draws; the server sends typed events:

| Event | Payload | Produced by |
|---|---|---|
| `thinking` | reasoning summary text | the model (`thinking: {"type": "adaptive", "display": "summarized"}`; currently dropped by `/chat/stream`) |
| `status` | e.g. "Loading your team" | server, from tool start/end |
| `token` | answer text | the model |
| `squad` | the full team: 15 players, positions, captain, bench order, prices, availability, next fixtures; `changes` for proposed transfers | server, straight from a `GetManagerTeam` / `SuggestTransfers` result |
| `highlight` | player ids + a short note | a UI tool `highlight_players(player_ids, note)` the model calls; the server only emits the event |
| `done` / `error` | message id / error text | server |

The frontend keeps the current squad: `squad` replaces it, `highlight` refers to players
in it, other turns leave it alone. UI events are saved in `messages.ui_events`, so a
reloaded conversation redraws the same way.

### Deliverables for the frontend developer

- `docs/api.md`: every endpoint, request and response JSON, error format, the user-id
  header, and the SSE event list with a field-by-field schema and an example stream for
  each kind of turn (text only, new squad, highlights).
- FastAPI's `/docs` (OpenAPI) generated from the Pydantic models, so the REST shapes are
  machine-readable; SSE events also get Pydantic models so their schema can't drift from
  the code.
- Tests: endpoint tests with a fake graph; SSE tests asserting event order and payload
  shapes; persistence tests (restart -> conversation and team id still there).

## 3. Agent tools (P2)

`TOOLS` in `src/agent/tools.py` has 7 tools, all checked live on 2026-11-29:
`search_players`, `get_fixtures`, `get_head_to_head`, `get_player_form`,
`get_player_news`, `find_players` and `get_transfer_trends`. The club tools take names,
and Haiku calls them directly (~$0.0004 a question). The player tools chain after
`search_players` (3 model calls), and "How has Saka been playing?" still uses
`search_players` only. Only the two transfer tools are left (the owner implements them).
`tests/test_tools.py` checks each tool's request and error path with a fake stub.

How to add one (repeat per tool, test each before the next; `get_head_to_head` is the
model to copy):

1. Find the RPC's request/response messages in `proto/squadscout/v1/fpl.proto`. Use only
   the fields the model can fill sensibly (club *names*, not ids).
2. In `tools.py`, add an `@tool async def name(...) -> str:` with typed arguments and a
   docstring written for the model: what it returns and **when to use it**.
3. Body: build the `pb.<Rpc>Request`, `await stub().<Rpc>(request,
   timeout=settings.grpc_timeout_s)`, return `format.<formatter>(resp)` (see the table);
   catch `grpc.aio.AioRpcError` and return `_error(...)`.
4. Check without the model, from `langgraph_service/`: `uv run python -c "import asyncio,
   sys; sys.path.insert(0, 'src'); from agent.tools import <name>;
   print(asyncio.run(<name>.ainvoke({...})))"`, plus one bad argument (must return an
   `ERROR ...` string, not a traceback).
5. Add the function to `TOOLS` (the model and `ToolNode` both read that list).
6. Add routing rules to `SYSTEM_PROMPT` in `graph.py` where useful (one line each).
7. Check with `make chat-stream`: `tool_start` shows the right tool and arguments, and no
   unneeded extra call; also re-run "How has Saka been playing?" (must not use the new tool).

Planned tools (every formatter is written and unit-tested; only the tool is left):

| Tool | RPC | Formatter (`format.`) |
|---|---|---|
| `get_head_to_head(team, opponent)` - **done** | GetHeadToHead | `head_to_head` |
| `get_fixtures(team, next_n)` - **done** | GetFixtures by `team_name` | `fixtures` |
| `get_player_form(player_id, last_n)` - **done** | GetPlayerRecentForm | `player_form` |
| `get_player_news(player_id)` - **done** | GetPlayerNews | `player_news` |
| `find_players(position, max_price, sort_by)` - **done** | FindPlayers | `find_players` (top 5) |
| `get_transfer_trends(direction)` - **done** | GetTransferTrends | `transfer_trends` |
| `evaluate_transfers(out_ids, in_ids, max_hit, horizon)` | EvaluateTransfers | `evaluate_transfers` |
| `suggest_transfers(max_transfers, max_hit, horizon)` | SuggestTransfers | `suggest_transfers` (top 3) + later a `squad` UI event with `changes` |

Both transfer tools take `horizon` (gameweeks to project over; the RPC's default is 5, at
most 10) so "over the next 3 weeks" can be passed through. They are the two halves of the
strategy in item 3b: `suggest_transfers` gives candidates, `evaluate_transfers` checks
whatever the model ends up recommending.

Also written, for later tools: `player_fixtures` (GetPlayerFixtures), `team_news`
(GetTeamNews). **`get_manager_team` is deferred:** the server already preloads the user's
team (`agent/context.py`), so a tool would mostly make the model load it twice; add it
only for looking at another manager's team (mini league, item 5).

Details:

- Formatters live in `src/agent/format.py` and keep only what the model needs (always
  keep player ids). Unit-test new ones in `tests/test_format.py` with hand-built protobuf
  messages.
- Enums: the model passes words (`Literal["goalkeeper", ...]`), the tool maps them to
  `pb.POSITION_*` / `pb.PLAYER_SORT_*` / `pb.TRANSFER_DIRECTION_*` with a dict. LangChain
  checks `Literal` arguments before the function runs, so an unknown word never reaches
  the tool: `ToolNode` sends the model the allowed words instead (tested).
- `max_hit` is `optional` in the proto (unset = no limit, 0 = free transfers only): only
  pass it when not `None`.
- Tools needing the user's team id take it from the graph state, not from the model:
  `team_id: Annotated[int | None, InjectedState("fpl_team_id")]` (`langgraph.prebuilt`);
  `ToolNode` fills it and it is left out of the schema the model sees. `None` -> return an
  `ERROR: ...` string so the model asks for the team. (`fpl_team_id` is in the state today;
  later it comes from the `users` row, item 2.)
- Leave out `GetPlayerGameweekStats`, `GetPlayerFixtures`, `GetTeamNews` and the
  `current_squad_ids` overrides for now.
- **vLLM budget doesn't count the tools (to fix before using vLLM again).** The 7 tool
  schemas are ~4,600 characters (~1,150 tokens) and the system prompt ~510 tokens, sent on
  every call. `graph.agent_node` subtracts only the system prompt from
  `VLLM_CONTEXT_BUDGET_TOKENS` (2,500), so a full request can reach ~3,650 tokens of a
  4,096-token window, leaving ~450 for the answer. Subtract the tool schemas too
  (`convert_to_openai_tool` on `TOOLS`, measured once at startup), and consider giving the
  local model fewer tools.
- `find_players` doesn't pass `exclude_squad_of_team_id` yet: add it with the
  `InjectedState` team id once the transfer tools use that pattern.
- Optional: log the tool names per chat turn in `agent/usage.py`; today the log shows
  only call counts and tokens, so `make chat-stream` is needed to see which tool ran.

Follow-ups found while adding `get_head_to_head` and `get_fixtures`:

- **Done (2026-11-29): head-to-head line from the requested club's side.** `GetFixtures`
  used to write `Fixture.head_to_head` from the home team's side, so the model had to
  flip W/L and goals for away games. Now it's from the requested club's side, and
  `GetFixturesResponse.team_id`/`team_name` (new fields 2, 3) say which club that is.
  The field's meaning changed, which was OK only because this repo's formatter is its only
  reader; `format.fixtures` still labels lines by the home team if `team_name` is empty.

- **Departed players in match events.** `MatchEvent.player_id` ("his id today, if he's
  still in the Premier League") is still set for players FPL lists with status `u` (left
  or on loan, see the CLAUDE.md gotcha). Harmless while the formatter hides event ids;
  apply the same `status != "u"` rule when it matters.
- **Guardian feed: 403 Forbidden** on 2026-11-29 (`news/feeds.py`; the other feeds were
  fine). Check with one `curl` using the service's User-Agent: if it keeps failing, drop
  it or use the Guardian Open Platform API (official, free key). Don't disguise the
  client as a browser to get past it.

## 3b. Agent strategy: the model reasons, code supplies candidates and checks (P2)

The goal: a user asks "what changes should I make to maximise points over the next 3-5
weeks?" and gets advice a good FPL player would give. Neither half can do that alone.

**What the model is for (its judgment is the point, not a fallback):** reading news in
context ("trained fully", "likely rotated before Europe"); planning past the projection
horizon (fixture swings, rolling a free transfer, chip timing: wildcard, free hit, bench
boost, triple captain); squad structure (double-ups, a bench that never plays, unused
money); the user's situation (chasing or protecting rank, differentials vs template,
appetite for hits); weighing conflicting signals (projection vs price rise vs fixtures);
and choosing the captain (safe vs differential), with reasons.

**What code is for:** exhaustive search over ~675 players and legal combinations, squad
rules, money, hits, the best-eleven arithmetic, and current facts. The projection is
deliberately simple and only modestly better than a recent average (CLAUDE.md), so it is
a starting point, not the answer. The model's own football knowledge is a season or more
old (left alone, it would suggest players who have left the league), and it only sees the
few players its tools return, so it must not be the source of candidates or numbers.

**The loop: the model proposes, code checks.**

1. `suggest_transfers` gives a **shortlist** of legal, ranked candidates.
2. The model reviews them against news (`get_player_news` for the players involved),
   fixtures beyond the horizon (`get_fixtures`), chips, structure and the user's stated
   preferences. It may prefer another candidate or propose its own (e.g. sell a week early).
3. **Every transfer it recommends is checked with `evaluate_transfers` first**, and the
   answer quotes those numbers (legal, bank after, hit, projected gain). A recommendation
   without a check is a bug.
4. Captain: the model picks from the projections (and later item 8's candidates),
   fixtures, news and ownership, and explains the choice.

**Work, in order:**

- **System prompt: a short strategy section** for team-advice questions (the loop above,
  in a few lines). It's a recipe, not a list of tools, so the model doesn't wander
  through ten lookups. Keep it stable (it's part of the cached prefix).
- **Current squad:** FPL only shows the squad as of the last deadline. If the user
  mentions transfers already made, the model asks for (or uses) the current squad, and
  the transfer tools pass `current_squad_ids` / `current_bank` /
  `free_transfers_available`. Until then, the answer says which squad it's based on.
- **A varied shortlist (data service).** In a live run (November 2026), all of the top 5
  `SuggestTransfers` results brought in the same two players. To choose, the model needs
  genuinely different options: e.g. the best per number of transfers, at least one
  no-hit option, at most N suggestions sharing the same incoming player. Add as a
  request option or the default; keep the best-first order and the agreement test with
  `EvaluateTransfers`.
- **More thinking for strategic questions.** Haiku at effort `low` suits lookups.
  Planning questions may deserve a higher effort or a bigger model: compare on the eval
  set (item 4) before choosing, then consider routing by question type (cost: item 1).
- **Chips:** `GetManagerTeam` already lists the chips left; the projection by gameweek
  (`Projection.gameweeks`, with `matches` 0/2 for blank/double weeks) is what chip timing
  needs. Check the formatters show enough of it once the loop works.

**Measure it, don't assume it** (item 4): whether the model's choices beat simply taking
the top suggestion is an empirical question.

## 4. Eval set and backtest (P2)

10-20 questions run against the live stack: the five manager questions in README,
player questions, a head-to-head question, a follow-up pair (tests memory), a
play-style variation ("I'm happy to take a hit"), an off-topic one. Check: the right
tools and arguments; numbers in the answer appear in tool output; nothing invented;
off-topic refused. Record tokens and cost per question (item 1) so quality and cost are
compared together across changes.

Strategy questions (item 3b): "what changes should I make to maximise points over the
next 3-5 weeks?", the same with "no hits" and "next 3 weeks", "I already transferred X
for Y", "who should I captain?", "should I use my wildcard now?". Extra checks: every
recommended transfer went through `evaluate_transfers`; the horizon and hit limit the
user gave were passed on; the answer gives reasons, not just names.

**Backtest of transfer advice:** take saved squads at past deadlines (the testdata teams,
or a few real teams cached in `manager_teams`), produce advice as it would have been then
(only data up to that deadline), and score the recommended transfers and captain by the
real points that followed. Compare: top `SuggestTransfers` result vs the model's choice
vs no transfer. Same idea as the projection backtest (gameweeks 4-6). This tells us
whether the model's reasoning adds points, and is how a bigger model or higher effort
earns its cost.

## 5. Mini league, one per user (P2)

- **Data service:** new RPC, e.g. `GetMiniLeague(league_id, team_id)`. Reads FPL's
  `/leagues-classic/{id}/standings/` plus the picks of the rivals near the user. Returns
  standings, point gaps, and differentials (players rivals own that the user doesn't, and
  the reverse). Cache like manager teams; cap the rivals loaded (leagues can be huge, FPL
  rate-limits). The comparison arithmetic lives here.
- **Backend:** `users.mini_league_id`, saved once. An agent tool `get_mini_league()` that
  takes no id: the backend fills in the user's league (asks if unset).

## 6. Nudge node (P2)

Built for Qwen2.5-3B, which promised lookups it never made. Re-test with Claude: if it no
longer fires, delete it (simpler graph, no double drafts in the stream). If kept: buffer
each turn's tokens in `/chat/stream` and only send the final one; strip a trailing
"let me ..." sentence as a fallback.

## 7. Real login (P2)

A hosted provider (Google sign-in or email magic link via Supabase Auth / Clerk /
Auth0). The frontend gets a token, the backend verifies it and maps it to a `users` row;
anonymous users can be upgraded. Don't build password handling.

## 8-12. Data service and infrastructure (P3)

- **Captain candidates:** lineup-aware (only players who would start), the top few by
  projection with the vice, as input for the model's pick (item 3b), not a final answer.
- **Season rollover:** player and team ids change each summer; the history tables already
  use lasting `code`s, the rest of the cache needs a clean switch-over.
- **Docker:** Dockerfiles for both services; docker-compose with the app DB (vLLM, if
  used, stays on the host).
- **Resilience tests:** kill the data service mid-query; the agent should say "data
  unavailable".
- **Double gameweek snapshot** for the tests.

## 13-15. Later / optional (P4)

- `Player.news_items` count; an agent `get_team_news` tool.
- PuLP/OR-Tools optimiser if the search ever needs more than 3 transfers.
- Local model track: `Qwen/Qwen3-4B-AWQ` (`VLLM_MAX_MODEL_LEN=3072`, pass
  `extra_body={"chat_template_kwargs": {"enable_thinking": False}}` to `ChatOpenAI`),
  compared with Claude on the eval set.
