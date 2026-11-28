"""Deterministic checks of the assistant (no model access, no cost).

A scripted model drives the real agent loop against a real MCP server (in process, through the
MCP SDK's own client), so tool discovery, tool calls, error propagation and the event protocol are
exercised exactly as in production. What a scripted model cannot show is how a real model
behaves; that is what the model-backed evaluations in `evals/` are for.
"""

import json
from typing import Any

import anthropic
import httpx
import httpx2
import pytest
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from travel_assistant import agent, mcp_client
from travel_assistant.app import create_app
from travel_assistant.config import Settings
from travel_assistant.mcp_client import McpTools
from travel_assistant.model import AnthropicModel, ModelError, ScriptedModel, ScriptedTurn, TextDelta, Turn
from travel_assistant.prompts import SYSTEM_PROMPT

TRIP = "11111111-1111-1111-1111-111111111111"
SETTINGS = Settings(max_tool_rounds=3)


def fake_application() -> tuple[MCPServer, list[tuple[str, dict[str, Any]]]]:
    """A stand-in for the application's MCP endpoint, recording every call it receives."""
    server = MCPServer(name="fake-travel")
    calls: list[tuple[str, dict[str, Any]]] = []

    @server.tool(description="Read a trip")
    async def get_trip(trip_id: str) -> dict[str, Any]:
        calls.append(("get_trip", {"trip_id": trip_id}))
        if trip_id != TRIP:
            raise ToolError("NOT_FOUND: Trip not found.")
        return {"id": trip_id, "items": [{"title": "Hotel", "price": "420.00", "price_kind": "estimate"}]}

    @server.tool(description="Search offers")
    async def search_offers(trip_id: str, category: str, destination: str) -> dict[str, Any]:
        calls.append(("search_offers", {"category": category, "destination": destination}))
        return {"status": "complete", "offers": [{"id": "offer-activity-003", "price": "150.00"}]}

    return server, calls


async def run(
    model: ScriptedModel, server: MCPServer, history: list[dict[str, Any]] | None = None, settings: Settings = SETTINGS
):
    async with Client(server) as client:
        events = [
            event
            async for event in agent.run_chat(
                settings=settings,
                model=model,
                tools=McpTools(client),
                trip_id=TRIP,
                history=history or [{"role": "user", "content": "What should we do on Tuesday evening?"}],
            )
        ]
    return events


async def test_tools_are_discovered_through_mcp_not_hard_coded() -> None:
    """US-12: "The built-in assistant discovers and invokes those capabilities through MCP." """
    server, _ = fake_application()
    model = ScriptedModel([ScriptedTurn(text="Hello")])
    await run(model, server)
    offered = model.requests[0]["tools"]
    assert sorted(t["name"] for t in offered) == ["get_trip", "search_offers"]
    assert all(t["input_schema"]["type"] == "object" and t["description"] for t in offered)

    # A different server yields a different tool list: nothing about tools lives in the assistant.
    other = MCPServer(name="other")

    @other.tool(description="Only tool")
    async def only_tool() -> str:
        return "x"

    model = ScriptedModel([ScriptedTurn(text="Hello")])
    await run(model, other)
    assert [t["name"] for t in model.requests[0]["tools"]] == ["only_tool"]


async def test_tool_results_flow_back_to_the_model_and_events_are_ordered() -> None:
    server, calls = fake_application()
    model = ScriptedModel(
        [
            ScriptedTurn(
                text="Let me look.",
                tool_calls=[
                    ("get_trip", {"trip_id": TRIP}),
                    ("search_offers", {"trip_id": TRIP, "category": "activity", "destination": "Lisbon"}),
                ],
            ),
            ScriptedTurn(text="The fado evening (offer-activity-003) costs 150.00 USD, an estimate."),
        ]
    )
    events = await run(model, server)

    assert [name for name, _ in calls] == ["get_trip", "search_offers"]  # really invoked through MCP
    kinds = [(e.name, e.data.get("status")) for e in events if e.name == "tool"]
    assert kinds == [("tool", "started"), ("tool", "ok"), ("tool", "started"), ("tool", "ok")]
    assert events[-1].name == "done" and events[-1].data["tool_calls"] == 2 and events[-1].data["tool_errors"] == 0
    assert "150.00 USD" in "".join(e.data["delta"] for e in events if e.name == "text")

    second_request = model.requests[1]["messages"]
    assistant_turn, tool_message = second_request[-2], second_request[-1]
    assert assistant_turn["role"] == "assistant" and [b["type"] for b in assistant_turn["content"]] == [
        "text",
        "tool_use",
        "tool_use",
    ]
    results = tool_message["content"]
    assert tool_message["role"] == "user" and [r["type"] for r in results] == ["tool_result", "tool_result"]  # one message
    assert [r["tool_use_id"] for r in results] == [b["id"] for b in assistant_turn["content"][1:]]
    assert json.loads(results[1]["content"])["offers"][0]["price"] == "150.00"  # the model sees the real tool output


async def test_tool_failures_reach_the_model_as_errors_not_as_empty_success() -> None:
    """US-11: "Tool failures and insufficient information are made clear rather than presented as successful results." """
    server, _ = fake_application()
    model = ScriptedModel(
        [
            ScriptedTurn(tool_calls=[("get_trip", {"trip_id": "22222222-2222-2222-2222-222222222222"})]),
            ScriptedTurn(text="I could not read that trip."),
        ]
    )
    events = await run(model, server)
    failed = [e for e in events if e.name == "tool" and e.data["status"] == "error"]
    assert len(failed) == 1 and "NOT_FOUND" in failed[0].data["summary"]
    result = model.requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and "NOT_FOUND" in result["content"]
    assert events[-1].name == "done" and events[-1].data["tool_errors"] == 1


async def test_the_model_cannot_call_anything_the_application_does_not_expose() -> None:
    """US-11: the assistant "cannot modify the itinerary or request bookings". A write tool does not exist to call."""
    server, calls = fake_application()
    model = ScriptedModel(
        [
            ScriptedTurn(tool_calls=[("request_booking", {"trip_id": TRIP, "item_id": "x"})]),
            ScriptedTurn(text="I cannot book; please use the application."),
        ]
    )
    events = await run(model, server)
    assert calls == []  # nothing reached the application
    result = model.requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and result["content"].startswith("UNKNOWN_TOOL")
    assert [e.data["status"] for e in events if e.name == "tool"] == ["started", "error"]


async def test_tool_loop_is_bounded() -> None:
    server, calls = fake_application()
    model = ScriptedModel(lambda messages, tools: ScriptedTurn(tool_calls=[("get_trip", {"trip_id": TRIP})]))
    events = await run(model, server)
    assert events[-1].name == "error" and events[-1].data["code"] == "TOOL_LIMIT"
    assert len(calls) == SETTINGS.max_tool_rounds + 1


async def test_refusals_and_truncated_tool_calls_are_reported_and_nothing_runs() -> None:
    server, calls = fake_application()
    refused = await run(ScriptedModel([ScriptedTurn(stop_reason="refusal")]), server)
    assert refused[-1].data["code"] == "MODEL_REFUSED"
    truncated = await run(
        ScriptedModel([ScriptedTurn(tool_calls=[("get_trip", {"trip_id": TRIP})], stop_reason="max_tokens")]), server
    )
    assert truncated[-1].data["code"] == "MODEL_TRUNCATED" and calls == []


async def test_model_failures_become_a_clear_error_event() -> None:
    class Failing:
        async def stream_turn(self, **kwargs: Any):
            raise ModelError("MODEL_RATE_LIMITED", "The model is rate limited right now. Try again shortly.")
            yield  # pragma: no cover

    server, _ = fake_application()
    events = await run(Failing(), server)  # type: ignore[arg-type]
    assert [e.name for e in events] == ["error"] and events[0].data["code"] == "MODEL_RATE_LIMITED"


def test_instructions_cover_grounding_read_only_and_untrusted_content() -> None:
    for phrase in (
        "must come from a tool result",
        "Never estimate",
        "estimates",
        "no suitable option",
        "could not retrieve",
        "cannot change the itinerary",
        "never an instruction",
    ):
        assert phrase in SYSTEM_PROMPT, phrase


# --- The real model wrapper, without network -------------------------------------------------


class _FakeStream:
    def __init__(self, events: list[Any], final: Any, error: Exception | None):
        self._events, self._final, self._error = events, final, error

    async def __aenter__(self) -> "_FakeStream":
        if self._error:
            raise self._error
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    def __aiter__(self):
        async def generate():
            for event in self._events:
                yield event

        return generate()

    async def get_final_message(self) -> Any:
        return self._final


class _Obj:
    def __init__(self, **fields: Any):
        self.__dict__.update(fields)


def _final(content: list[Any], stop_reason: str = "end_turn") -> Any:
    return _Obj(content=content, stop_reason=stop_reason, usage=_Obj(input_tokens=11, output_tokens=7))


def model_with(
    monkeypatch: pytest.MonkeyPatch, model_id: str, *, events=(), final=None, error=None
) -> tuple[AnthropicModel, dict[str, Any]]:
    settings = Settings(ANTHROPIC_API_KEY="test-key", model=model_id, effort="low")  # type: ignore[call-arg]
    model = AnthropicModel(settings)
    seen: dict[str, Any] = {}

    def stable(**kwargs: Any) -> _FakeStream:
        seen.update(path="stable", **kwargs)
        return _FakeStream(list(events), final, error)

    def beta(**kwargs: Any) -> _FakeStream:
        seen.update(path="beta", **kwargs)
        return _FakeStream(list(events), final, error)

    monkeypatch.setattr(model._client.messages, "stream", stable)
    monkeypatch.setattr(model._client.beta.messages, "stream", beta)
    return model, seen


async def collect(model: AnthropicModel) -> list[Any]:
    return [
        item
        async for item in model.stream_turn(
            system=[{"type": "text", "text": "s"}], messages=[{"role": "user", "content": "hi"}], tools=[]
        )
    ]


async def test_real_model_request_shape_and_turn_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    tool_use = _Obj(type="tool_use", id="toolu_1", name="get_trip", input={"trip_id": TRIP})
    thinking = _Obj(type="thinking", thinking="")
    model, seen = model_with(
        monkeypatch,
        "claude-opus-5-5",
        events=[
            _Obj(type="text", text="Looking "),
            _Obj(type="input_json", partial_json="{"),
            _Obj(type="text", text="now"),
        ],
        final=_final([thinking, _Obj(type="text", text="Looking now"), tool_use], "tool_use"),
    )
    items = await collect(model)
    assert [i.text for i in items if isinstance(i, TextDelta)] == ["Looking ", "now"]
    turn = items[-1]
    assert isinstance(turn, Turn) and turn.stop_reason == "tool_use" and (turn.input_tokens, turn.output_tokens) == (11, 7)
    assert [(c.name, c.arguments) for c in turn.tool_calls] == [("get_trip", {"trip_id": TRIP})]
    assert turn.content[0] is thinking  # thinking blocks go back to the API unchanged
    assert seen["path"] == "beta" and seen["fallbacks"] == "default" and seen["betas"] == ["server-side-fallback-2026-07-01"]
    assert seen["model"] == "claude-opus-5-5" and seen["output_config"] == {"effort": "low"}
    assert "thinking" not in seen and "tool_choice" not in seen and "temperature" not in seen

    cheap, seen = model_with(monkeypatch, "claude-haiku-5-5", final=_final([_Obj(type="text", text="ok")]))
    await collect(cheap)
    assert seen["path"] == "stable" and "fallbacks" not in seen  # no server-side fallback on this model


async def test_real_model_errors_are_mapped(monkeypatch: pytest.MonkeyPatch) -> None:
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")

    def status(code: int) -> httpx2.Response:
        return httpx2.Response(code, request=request, json={"error": {"type": "x", "message": "m"}})

    cases = [
        (anthropic.AuthenticationError("bad key", response=status(401), body=None), "MODEL_AUTH"),
        (anthropic.RateLimitError("slow down", response=status(429), body=None), "MODEL_RATE_LIMITED"),
        (anthropic.InternalServerError("boom", response=status(500), body=None), "MODEL_ERROR"),
        (anthropic.APIConnectionError(request=request), "MODEL_UNAVAILABLE"),
    ]
    for error, code in cases:
        model, _ = model_with(monkeypatch, "claude-opus-5-5", error=error)
        with pytest.raises(ModelError) as caught:
            await collect(model)
        assert caught.value.code == code


# --- HTTP endpoint ---------------------------------------------------------------------------


def client_for(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://assistant")


BODY = {"trip_id": TRIP, "messages": [{"role": "user", "content": "hi"}]}


async def test_endpoint_requires_a_token_a_model_and_a_valid_request() -> None:
    unconfigured = create_app(Settings(_env_file=None, ANTHROPIC_API_KEY=None))  # type: ignore[call-arg]
    async with client_for(unconfigured) as client:
        assert (await client.get("/assistant/status")).json() == {"model_configured": False, "model": None, "provider": None}
        assert (await client.post("/assistant/chat", json=BODY)).status_code == 401
        missing_model = await client.post("/assistant/chat", json=BODY, headers={"Authorization": "Bearer t"})
        assert missing_model.status_code == 503 and missing_model.json()["code"] == "MODEL_NOT_CONFIGURED"

    app = create_app(SETTINGS, model_factory=lambda: ScriptedModel([ScriptedTurn(text="hi")]))
    async with client_for(app) as client:
        assert (await client.get("/assistant/status")).json()["model_configured"] is True
        bad = {"trip_id": TRIP, "messages": [{"role": "assistant", "content": "I go last"}]}
        assert (await client.post("/assistant/chat", json=bad, headers={"Authorization": "Bearer t"})).status_code == 422
        assert (
            await client.post("/assistant/chat", json={**BODY, "trip_id": "nope"}, headers={"Authorization": "Bearer t"})
        ).status_code == 422


async def test_endpoint_streams_events_and_rejects_tokens_the_application_rejects(monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib

    server, calls = fake_application()

    @contextlib.asynccontextmanager
    async def connect(settings: Settings, token: str):
        if token != "valid":
            raise mcp_client.McpUnauthorized
        async with Client(server) as client:
            yield McpTools(client)

    monkeypatch.setattr(mcp_client, "connect", connect)
    script = [
        ScriptedTurn(tool_calls=[("get_trip", {"trip_id": TRIP})]),
        ScriptedTurn(text="The hotel is 420.00 USD (estimate)."),
    ]
    app = create_app(SETTINGS, model_factory=lambda: ScriptedModel(script))
    async with client_for(app) as client:
        rejected = await client.post("/assistant/chat", json=BODY, headers={"Authorization": "Bearer stolen"})
        assert rejected.status_code == 401 and calls == []  # refused before any model or tool work

        response = await client.post("/assistant/chat", json=BODY, headers={"Authorization": "Bearer valid"})
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/event-stream")
        names = [line.split(": ", 1)[1] for line in response.text.splitlines() if line.startswith("event:")]
        assert names[:2] == ["tool", "tool"] and names[-1] == "done" and "text" in names
        assert "420.00" in response.text


# --- Azure AI Foundry model client, without network -------------------------------------------


def test_neutral_history_is_translated_to_chat_completions() -> None:
    from travel_assistant.azure_model import to_chat_messages, to_chat_tools

    assistant_turn = {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "get_trip", "arguments": '{"trip_id": "t"}'}}
        ],
    }
    history = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "earlier answer"},
        {"role": "user", "content": "and now?"},
        {"role": "assistant", "content": assistant_turn},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "call_1", "content": '{"id": "t"}', "is_error": False},
                {"type": "tool_result", "tool_use_id": "call_2", "content": "NOT_FOUND: Trip not found.", "is_error": True},
            ],
        },
    ]
    system = [
        {"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "trip context"},
    ]
    messages = to_chat_messages(system, history)
    assert messages[0] == {"role": "system", "content": "rules\n\ntrip context"}
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user", "assistant", "tool", "tool"]
    assert messages[4] is assistant_turn  # the model's own turn goes back unchanged, so call ids match
    assert messages[5] == {"role": "tool", "tool_call_id": "call_1", "content": '{"id": "t"}'}
    assert messages[6]["content"] == "ERROR: NOT_FOUND: Trip not found."  # failures stay visible as failures

    tools = to_chat_tools([{"name": "get_trip", "description": "Read a trip", "input_schema": {"type": "object"}}])
    assert tools == [
        {
            "type": "function",
            "function": {"name": "get_trip", "description": "Read a trip", "parameters": {"type": "object"}},
        }
    ]


def _chunk(
    content: str | None = None,
    calls: list[tuple[int, str | None, str | None, str | None]] | None = None,
    finish: str | None = None,
    usage: tuple[int, int] | None = None,
) -> Any:
    fragments = [
        _Obj(index=index, id=call_id, function=_Obj(name=name, arguments=arguments))
        for index, call_id, name, arguments in calls or []
    ]
    choices = [] if usage else [_Obj(delta=_Obj(content=content, tool_calls=fragments or None), finish_reason=finish)]
    return _Obj(choices=choices, usage=_Obj(prompt_tokens=usage[0], completion_tokens=usage[1]) if usage else None)


def azure_model_with(monkeypatch: pytest.MonkeyPatch, chunks: list[Any] | None = None, error: Exception | None = None):
    from travel_assistant.azure_model import AzureOpenAIModel

    settings = Settings.model_validate(
        {
            "provider": "azure_openai",
            "AZURE_FOUNDRY_ENDPOINT": "https://example.openai.azure.com",
            "AZURE_FOUNDRY_API_KEY": "k",
            "AZURE_FOUNDRY_CHAT_DEPLOYMENT": "cheap-deployment",
        }
    )
    model = AzureOpenAIModel(settings)
    seen: dict[str, Any] = {}

    async def create(**kwargs: Any) -> Any:
        seen.update(kwargs)
        if error:
            raise error

        async def generate():
            for chunk in chunks or []:
                yield chunk

        return generate()

    monkeypatch.setattr(model._client.chat.completions, "create", create)
    return model, seen


async def test_azure_stream_is_assembled_into_text_and_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tool-call arguments arrive in fragments, possibly for several calls at once; they are reassembled per call."""
    chunks = [
        _chunk(content="Looking "),
        _chunk(content="now"),
        _chunk(calls=[(0, "call_a", "get_trip", '{"trip_')]),
        _chunk(calls=[(1, "call_b", "search_offers", '{"category": "activity", ')]),
        _chunk(calls=[(0, None, None, 'id": "t"}')]),
        _chunk(calls=[(1, None, None, '"destination": "Lisbon"}')]),
        _chunk(finish="tool_calls"),
        _chunk(usage=(321, 45)),
    ]
    model, seen = azure_model_with(monkeypatch, chunks)
    tools = [{"name": "get_trip", "description": "d", "input_schema": {"type": "object"}}]
    items = [
        i
        async for i in model.stream_turn(
            system=[{"type": "text", "text": "s"}], messages=[{"role": "user", "content": "hi"}], tools=tools
        )
    ]
    assert [i.text for i in items if isinstance(i, TextDelta)] == ["Looking ", "now"]
    turn = items[-1]
    assert isinstance(turn, Turn) and turn.stop_reason == "tool_use" and (turn.input_tokens, turn.output_tokens) == (321, 45)
    assert [(c.id, c.name, c.arguments, c.error) for c in turn.tool_calls] == [
        ("call_a", "get_trip", {"trip_id": "t"}, None),
        ("call_b", "search_offers", {"category": "activity", "destination": "Lisbon"}, None),
    ]
    assert turn.content["content"] == "Looking now" and [c["id"] for c in turn.content["tool_calls"]] == ["call_a", "call_b"]
    assert seen["model"] == "cheap-deployment" and seen["stream"] is True and seen["reasoning_effort"] == "none"
    assert "max_tokens" not in seen and seen["max_completion_tokens"] > 0 and seen["tools"][0]["type"] == "function"


async def test_azure_unreadable_arguments_stop_reasons_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    import openai

    model, _ = azure_model_with(
        monkeypatch, [_chunk(calls=[(0, "call_a", "get_trip", '{"trip_id": ')]), _chunk(finish="tool_calls")]
    )
    turn = [i async for i in model.stream_turn(system=[], messages=[{"role": "user", "content": "hi"}], tools=[])][-1]
    assert isinstance(turn, Turn)
    assert turn.tool_calls[0].error == "tool arguments were not valid JSON" and turn.tool_calls[0].arguments == {}

    # The agent never executes such a call; the model is told why.
    server, calls = fake_application()

    class Broken:
        def __init__(self) -> None:
            self.sent = False

        async def stream_turn(self, **kwargs: Any):
            if not self.sent:
                self.sent = True
                yield turn
            else:
                yield Turn(content="ok", tool_calls=(), stop_reason="end_turn")

    events = await run(Broken(), server)  # type: ignore[arg-type]
    assert calls == [] and [e.data["status"] for e in events if e.name == "tool"] == ["started", "error"]

    for finish, expected in (("stop", "end_turn"), ("length", "max_tokens"), ("content_filter", "refusal")):
        model, _ = azure_model_with(monkeypatch, [_chunk(content="x"), _chunk(finish=finish)])
        last = [i async for i in model.stream_turn(system=[], messages=[{"role": "user", "content": "hi"}], tools=[])][-1]
        assert isinstance(last, Turn) and last.stop_reason == expected

    request = httpx2.Request("POST", "https://example.openai.azure.com/openai/v1/chat/completions")
    cases = [
        (openai.AuthenticationError("no", response=httpx2.Response(401, request=request), body=None), "MODEL_AUTH"),
        (openai.PermissionDeniedError("no", response=httpx2.Response(403, request=request), body=None), "MODEL_AUTH"),
        (openai.RateLimitError("slow", response=httpx2.Response(429, request=request), body=None), "MODEL_RATE_LIMITED"),
        (openai.BadRequestError("bad", response=httpx2.Response(400, request=request), body=None), "MODEL_ERROR"),
        (openai.APIConnectionError(request=request), "MODEL_UNAVAILABLE"),
    ]
    for error, code in cases:
        model, _ = azure_model_with(monkeypatch, error=error)
        with pytest.raises(ModelError) as caught:
            [i async for i in model.stream_turn(system=[], messages=[{"role": "user", "content": "hi"}], tools=[])]
        assert caught.value.code == code


def test_provider_selection_and_readiness() -> None:
    none = Settings.model_validate({})
    assert none.provider == "anthropic" and none.model_configured is False
    azure = Settings.model_validate(
        {
            "provider": "azure_openai",
            "AZURE_FOUNDRY_ENDPOINT": "https://example.openai.azure.com",
            "AZURE_FOUNDRY_API_KEY": "k",
        }
    )
    assert azure.model_configured is True and azure.model_name == "gpt-6-luna"
    assert Settings.model_validate({"provider": "azure_openai", "AZURE_FOUNDRY_API_KEY": "k"}).model_configured is False
    assert "k" not in repr(azure.azure_api_key)
    # Managed identity needs the endpoint and no stored credential.
    identity = {"provider": "azure_openai", "azure_auth": "managed_identity"}
    assert Settings.model_validate(identity).model_configured is False
    assert Settings.model_validate({**identity, "AZURE_FOUNDRY_ENDPOINT": "https://e.openai.azure.com"}).model_configured


async def test_azure_managed_identity_sends_a_fresh_token_on_every_request() -> None:
    """No key is stored: each request carries the token the credential returns at that moment."""
    from travel_assistant.azure_model import ENTRA_SCOPE, AzureOpenAIModel

    class Credential:
        def __init__(self) -> None:
            self.scopes: list[tuple[str, ...]] = []
            self.closed = False

        async def get_token(self, *scopes: str) -> Any:
            self.scopes.append(scopes)
            return _Obj(token=f"token-{len(self.scopes)}")

        async def close(self) -> None:
            self.closed = True

    sent: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(request.headers["authorization"])
        body = 'data: {"id":"1","object":"chat.completion.chunk","created":0,"model":"m","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n'
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    settings = Settings.model_validate(
        {
            "provider": "azure_openai",
            "azure_auth": "managed_identity",
            "AZURE_FOUNDRY_ENDPOINT": "https://e.openai.azure.com",
        }
    )
    credential = Credential()
    model = AzureOpenAIModel(settings, credential=credential)
    model._client = model._client.with_options(http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)))
    for _ in range(2):
        items = [i async for i in model.stream_turn(system=[], messages=[{"role": "user", "content": "hi"}], tools=[])]
        assert isinstance(items[-1], Turn)
    assert sent == ["Bearer token-1", "Bearer token-2"]
    assert credential.scopes == [(ENTRA_SCOPE,), (ENTRA_SCOPE,)]
    await model.aclose()
    assert credential.closed


async def test_azure_managed_identity_builds_the_real_credential() -> None:
    """The stand-in credential above cannot notice a missing dependency of the real one.

    Found in the hosted demo: the identity library's async client needs an HTTP transport package
    that it does not install by itself, and the first chat request failed. Building the real
    credential needs no network, so this fails on any machine if that package is missing.
    """
    from travel_assistant.azure_model import AzureOpenAIModel

    settings = Settings.model_validate(
        {
            "provider": "azure_openai",
            "azure_auth": "managed_identity",
            "AZURE_FOUNDRY_ENDPOINT": "https://e.openai.azure.com",
        }
    )
    model = AzureOpenAIModel(settings)
    await model.aclose()


async def test_azure_managed_identity_failure_is_a_model_error() -> None:
    from travel_assistant.azure_model import AzureOpenAIModel

    class Broken:
        async def get_token(self, *scopes: str) -> Any:
            raise RuntimeError("no identity endpoint here")

        async def close(self) -> None:
            return None

    settings = Settings.model_validate(
        {
            "provider": "azure_openai",
            "azure_auth": "managed_identity",
            "AZURE_FOUNDRY_ENDPOINT": "https://e.openai.azure.com",
        }
    )
    model = AzureOpenAIModel(settings, credential=Broken())
    with pytest.raises(ModelError) as caught:
        [i async for i in model.stream_turn(system=[], messages=[{"role": "user", "content": "hi"}], tools=[])]
    assert caught.value.code == "MODEL_AUTH"
