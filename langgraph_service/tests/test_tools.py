"""The agent's tools (agent/tools.py): what each sends to the data service, and what
it returns when that fails. The data service is faked, so no servers are needed."""

import grpc
import pytest
from langchain_core.messages import AIMessage
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode

from agent import tools
from squadscout.v1 import fpl_pb2 as pb


class FakeStub:
    """Stands in for the gRPC client: records each request and returns an empty
    response of the right type, or raises `error`."""

    def __init__(self, error: grpc.aio.AioRpcError | None = None):
        self.error = error
        self.requests: list = []

    def __getattr__(self, rpc: str):
        async def call(request, timeout):
            self.requests.append(request)
            if self.error:
                raise self.error
            return getattr(pb, f"{rpc}Response")()

        return call


class FakeRpcError(grpc.aio.AioRpcError):
    def __init__(self, details: str):
        super().__init__(grpc.StatusCode.NOT_FOUND, None, None, details=details)


@pytest.fixture
def fake(monkeypatch) -> FakeStub:
    stub = FakeStub()
    monkeypatch.setattr(tools, "stub", lambda: stub)
    return stub


def test_every_tool_is_offered_to_the_model():
    names = [t.name for t in tools.TOOLS]

    assert names == [
        "search_players",
        "get_fixtures",
        "get_head_to_head",
        "get_player_form",
        "get_player_news",
        "find_players",
        "get_transfer_trends",
    ]


async def test_find_players_turns_words_into_enums(fake):
    await tools.find_players.ainvoke(
        {"position": "midfielder", "max_price": 7.5, "sort_by": "form"}
    )

    (request,) = fake.requests
    assert request.position == pb.POSITION_MIDFIELDER
    assert request.max_price == 7.5
    assert request.sort_by == pb.PLAYER_SORT_FORM


async def test_find_players_defaults_mean_any_position_and_no_price_limit(fake):
    text = await tools.find_players.ainvoke({})

    (request,) = fake.requests
    assert (request.position, request.max_price) == (pb.POSITION_UNSPECIFIED, 0)
    assert request.sort_by == pb.PLAYER_SORT_EXPECTED_POINTS
    assert text == "No players match."  # the fake's empty response, through the formatter


def test_the_model_can_only_send_known_words():
    # Literal[...] becomes an enum in the JSON schema sent to the model.
    schema = tools.find_players.args_schema.model_json_schema()["properties"]

    assert schema["position"]["enum"] == ["any", "goalkeeper", "defender", "midfielder", "forward"]
    assert tools.get_transfer_trends.args_schema.model_json_schema()["properties"]["direction"][
        "enum"
    ] == ["in", "out"]


async def test_an_unknown_word_reaches_the_model_as_a_hint_not_a_crash(fake):
    # As in graph.py: ToolNode runs the tool calls of the model's last message. It
    # needs a graph around it, so this is a one-node graph.
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode(tools.TOOLS, handle_tool_errors=True))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    call = {"name": "find_players", "args": {"position": "winger"}, "id": "c1"}

    result = await graph.compile().ainvoke({"messages": [AIMessage("", tool_calls=[call])]})

    message = result["messages"][-1]
    assert message.status == "error"
    assert "'any', 'goalkeeper', 'defender', 'midfielder' or 'forward'" in message.content
    assert fake.requests == []  # the data service is never called


async def test_transfer_trends_direction(fake):
    await tools.get_transfer_trends.ainvoke({"direction": "out"})

    assert fake.requests[0].direction == pb.TRANSFER_DIRECTION_OUT


async def test_player_news_asks_for_that_player(fake):
    await tools.get_player_news.ainvoke({"player_id": 12})

    assert fake.requests[0].player_id == 12


@pytest.mark.parametrize(
    "tool, args",
    [
        (tools.get_player_news, {"player_id": 99999}),
        (tools.get_player_form, {"player_id": 99999}),
        (tools.find_players, {}),
        (tools.get_transfer_trends, {}),
    ],
)
async def test_a_failed_call_is_returned_as_an_error_string(monkeypatch, tool, args):
    monkeypatch.setattr(tools, "stub", lambda: FakeStub(FakeRpcError("no player with id 99999")))

    text = await tool.ainvoke(args)

    assert text.startswith("ERROR while ")
    assert "NOT_FOUND - no player with id 99999" in text
