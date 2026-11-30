"""LangGraph tools = thin gRPC clients for fpl_data_service.

The LLM decides which tool to call from each function's name, type hints and
docstring, so write docstrings for the model, not for humans.

Tools return short text built by format.py rather than raw JSON: a tool result
is re-sent to the model on every later call, so its size is paid for repeatedly.

The `squadscout.v1` imports are generated code: run `make proto` first.
"""

from typing import Literal

import grpc
from langchain_core.tools import tool

from agent import format
from config import settings
from squadscout.v1 import fpl_pb2 as pb  # message classes (SearchPlayersRequest, ...)
from squadscout.v1 import fpl_pb2_grpc as pb_grpc  # the client "stub" class

# A channel is the network connection to the data service. It is created on
# first use and then shared by every tool call.
_channel: grpc.aio.Channel | None = None


def stub() -> pb_grpc.FplDataServiceStub:
    """One shared channel per process; gRPC multiplexes calls over it.

    A stub is a generated object whose methods (stub.SearchPlayers(...)) look
    like local functions but send the request to the data service.
    """
    global _channel
    if _channel is None:
        _channel = grpc.aio.insecure_channel(settings.fpl_grpc_addr)
    return pb_grpc.FplDataServiceStub(_channel)


async def close_channel() -> None:
    global _channel
    if _channel is not None:
        await _channel.close()
        _channel = None


def _error(action: str, err: grpc.aio.AioRpcError) -> str:
    # Returned to the LLM as the tool result so it can apologise or retry,
    # instead of the exception crashing the graph.
    return f"ERROR while {action}: {err.code().name} - {err.details()}"


# @tool turns the function into a LangChain tool: its name, argument types and
# docstring become a JSON schema that is sent to the model with every request.
# When the model asks for a tool call, ToolNode (in graph.py) runs the function
# with the model's arguments and gives the returned string back to the model.
@tool
async def search_players(name: str) -> str:
    """Find Premier League players in Fantasy Premier League by name.

    Use this first whenever the user mentions a player, to get the player's id,
    team, position, price, season stats, form, availability and injury news, and
    what other managers are doing with him. Partial names work (e.g. "saka").
    Returns up to 5 matches.
    """
    try:
        # `await` pauses here until the data service replies (or the timeout
        # hits), letting the server handle other work meanwhile.
        resp = await stub().SearchPlayers(
            pb.SearchPlayersRequest(name=name, limit=5), timeout=settings.grpc_timeout_s
        )
        return format.players(resp)
    except grpc.aio.AioRpcError as err:
        return _error(f"searching players for '{name}'", err)


@tool
async def get_fixtures(team: str, next_n: int = 5) -> str:
    """Get upcoming fixtures for a Premier League team, with difficulty ratings (1 easy - 5 hard)
    and recent record for each opponent.

    Use this for questions about upcoming matches, fixture difficulty, or whether to transfer a
    player in or out.
    Arguments are: the club's name as the user wrote it, or as search_players showed it (e.g.
    "Arsenal", "Man City", "Spurs"), and next_n for how many fixtures (default 5).
    """
    # 0 means "all remaining" (~30 fixtures) in the data service; keep the result small.
    next_n = max(1, min(next_n, 10))
    try:
        resp = await stub().GetFixtures(
            pb.GetFixturesRequest(team_name=team, next_n=next_n), timeout=settings.grpc_timeout_s
        )
        return format.fixtures(resp)
    except grpc.aio.AioRpcError as err:
        return _error(f"fetching fixtures for team {team}", err)


@tool
async def get_head_to_head(team: str, opponent: str) -> str:
    """Returns past Premier League meetings of two clubs (this season and
    up to 5 before it): the overall record, the latest results with scorers,
    and current players with the most goals and assists in these meetings.

    Use it for questions about the history of a fixture, e.g. "How does Arsenal usually
    do against Liverpool?", or whether a player tends to score against a particular opponent.
    Arguments are: club names, e.g. "Arsenal", "Man City", "Spurs";
    the first club's side is the one the results are reported from.
    """
    try:
        resp = await stub().GetHeadToHead(
            pb.GetHeadToHeadRequest(team_name=team, opponent_team_name=opponent),
            timeout=settings.grpc_timeout_s,
        )
        return format.head_to_head(resp)
    except grpc.aio.AioRpcError as err:
        return _error(f"fetching head to head for teams {team} vs {opponent}", err)


@tool
async def get_player_form(player_id: int, last_n: int = 5) -> str:
    """For a player's last n gameweeks, most recent first, returns: opponent, score,
    minutes, points, goals, assists, bonus, xG/xA. Plus totals over those gameweeks.

    Use it for questions about recent matches, game-by-game performance, the last N gameweeks,
    or whether he's improving or dropping off. Not for general "how is he playing" questions,
    which search_players already answers.

    Arguments are: player_id from search_players results, and last_n for how many gameweeks
    (default 5, at most 10).
    """
    try:
        resp = await stub().GetPlayerRecentForm(
            pb.GetPlayerRecentFormRequest(player_id=player_id, last_n=last_n),
            timeout=settings.grpc_timeout_s,
        )
        return format.player_form(resp)
    except grpc.aio.AioRpcError as err:
        return _error(f"fetching recent form for player {player_id}", err)


@tool
async def get_player_news(player_id: int) -> str:
    """Recent press stories about a player (last 3 days, newest first): source, age,
    what each story is about (injury, return, team news, ...) and a short snippet.

    Use it when the user asks for the latest news, injury updates, press conference
    comments or rumours about a player. FPL's own status and news line are already in
    search_players results. player_id comes from search_players results.
    """
    try:
        resp = await stub().GetPlayerNews(
            pb.GetPlayerNewsRequest(player_id=player_id), timeout=settings.grpc_timeout_s
        )
        return format.player_news(resp)
    except grpc.aio.AioRpcError as err:
        return _error(f"fetching news for player {player_id}", err)


# The model passes plain words; these turn them into the proto's enum values.
# Literal[...] in a tool's signature becomes an "enum" in the schema the model sees,
# and LangChain checks the arguments before the function runs: any other word is
# rejected, and ToolNode (handle_tool_errors=True) sends the model the allowed words.
# So the dict lookups below can't fail.
POSITIONS = {
    "any": pb.POSITION_UNSPECIFIED,
    "goalkeeper": pb.POSITION_GOALKEEPER,
    "defender": pb.POSITION_DEFENDER,
    "midfielder": pb.POSITION_MIDFIELDER,
    "forward": pb.POSITION_FORWARD,
}
SORTS = {
    "expected_points": pb.PLAYER_SORT_EXPECTED_POINTS,
    "form": pb.PLAYER_SORT_FORM,
    "total_points": pb.PLAYER_SORT_TOTAL_POINTS,
    "points_per_game": pb.PLAYER_SORT_POINTS_PER_GAME,
}
Position = Literal["any", "goalkeeper", "defender", "midfielder", "forward"]
Sort = Literal["expected_points", "form", "total_points", "points_per_game"]


@tool
async def find_players(
    position: Position = "any", max_price: float = 0, sort_by: Sort = "expected_points"
) -> str:
    """The best 5 available players for a position and budget, each with price, form,
    points, ownership, our projected points (next gameweek and next 5) and next fixtures.

    Use it for "who should I buy" or "best X under £Y" questions, or to find a
    replacement. max_price is in £m (e.g. 6.5; 0 = no limit). sort_by: expected_points
    (FPL's projection for the next gameweek, the default), form, total_points or
    points_per_game. Injured and suspended players are left out.
    """
    try:
        resp = await stub().FindPlayers(
            pb.FindPlayersRequest(
                position=POSITIONS[position], max_price=max(max_price, 0), sort_by=SORTS[sort_by]
            ),
            timeout=settings.grpc_timeout_s,
        )
        return format.find_players(resp)
    except grpc.aio.AioRpcError as err:
        return _error("finding players", err)


DIRECTIONS = {"in": pb.TRANSFER_DIRECTION_IN, "out": pb.TRANSFER_DIRECTION_OUT}


@tool
async def get_transfer_trends(direction: Literal["in", "out"] = "in") -> str:
    """The 5 players FPL managers are transferring in (or out) the most this gameweek,
    with the net share of all managers, the expected price change, form, projected
    points and next fixtures.

    Use it for questions about who everyone is buying or selling, bandwagons, or
    likely price rises and falls.
    """
    try:
        resp = await stub().GetTransferTrends(
            pb.GetTransferTrendsRequest(direction=DIRECTIONS[direction]),
            timeout=settings.grpc_timeout_s,
        )
        return format.transfer_trends(resp)
    except grpc.aio.AioRpcError as err:
        return _error("fetching transfer trends", err)


# TOOLS is the list the model is told about (graph.py: bind_tools and ToolNode).
# Only expose tools the model can actually use well: arguments it can know (club
# names; player ids from search_players results), never internal numbers it would
# have to guess. (A per-gameweek stats tool was removed for that reason: the model
# can't know gameweek numbers; get_player_form covers recent gameweeks instead.)
# The tool list must not change during a conversation: it is the first part of
# every request, so changing or reordering it throws away Claude's prompt cache.
TOOLS = [
    search_players,
    get_fixtures,
    get_head_to_head,
    get_player_form,
    get_player_news,
    find_players,
    get_transfer_trends,
]
