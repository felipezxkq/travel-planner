"""The assistant's agent loop.

Tools are not hard-coded: they are discovered from the application's MCP endpoint on every
conversation turn (`tools/list`) and invoked through MCP (`tools/call`) with the acting user's
token. Whatever the model asks for, it can only reach what that endpoint exposes to that user.
"""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, Protocol

from travel_assistant.config import Settings
from travel_assistant.model import Message, Model, ModelError, TextDelta, ToolCall, ToolSpec, Turn
from travel_assistant.prompts import SYSTEM_PROMPT, trip_context

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiscoveredTool:
    name: str
    description: str
    input_schema: dict[str, Any]


@dataclass(frozen=True)
class ToolOutcome:
    text: str
    is_error: bool


class ToolClient(Protocol):
    """What the agent needs from MCP. The real implementation is `mcp_client.McpTools`."""

    async def list_tools(self) -> list[DiscoveredTool]: ...

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutcome: ...


@dataclass(frozen=True)
class Event:
    """One server-sent event of the chat stream."""

    name: str  # "tool" | "text" | "done" | "error"
    data: dict[str, Any]


def to_model_tools(tools: list[DiscoveredTool]) -> list[ToolSpec]:
    return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools]


def _summarize(outcome: ToolOutcome) -> str:
    if outcome.is_error:
        return outcome.text[:300]
    try:
        payload = json.loads(outcome.text)
    except ValueError:
        return "returned data"
    if isinstance(payload, dict) and "status" in payload and "offers" in payload:
        return f"search {payload['status']}: {len(payload['offers'])} option(s)"
    if isinstance(payload, list):
        return f"returned {len(payload)} item(s)"
    return "returned data"


async def run_chat(
    *, settings: Settings, model: Model, tools: ToolClient, trip_id: str, history: list[Message]
) -> AsyncIterator[Event]:
    """Run one user turn to completion, yielding events for the client as they happen."""
    discovered = await tools.list_tools()
    known = {tool.name for tool in discovered}
    model_tools = to_model_tools(discovered)
    system = [
        {"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": trip_context(trip_id)},
    ]
    messages: list[Message] = [*history]
    usage = {"input_tokens": 0, "output_tokens": 0, "tool_calls": 0, "tool_errors": 0, "rounds": 0}

    for _ in range(settings.max_tool_rounds + 1):
        usage["rounds"] += 1
        turn: Turn | None = None
        try:
            async for item in model.stream_turn(system=system, messages=messages, tools=model_tools):
                if isinstance(item, TextDelta):
                    yield Event("text", {"delta": item.text})
                else:
                    turn = item
        except ModelError as exc:
            yield Event("error", {"code": exc.code, "message": exc.message})
            return
        assert turn is not None
        usage["input_tokens"] += turn.input_tokens
        usage["output_tokens"] += turn.output_tokens

        if turn.stop_reason == "refusal":
            yield Event("error", {"code": "MODEL_REFUSED", "message": "The model declined to answer this request."})
            return
        if turn.stop_reason == "pause_turn":
            messages.append({"role": "assistant", "content": turn.content})
            continue
        if not turn.tool_calls:
            if turn.stop_reason == "max_tokens":
                yield Event("text", {"delta": "\n\n[The answer was cut off because it reached the length limit.]"})
            yield Event("done", usage)
            return
        if turn.stop_reason == "max_tokens":
            # A tool call cut off by the length limit may carry partial arguments; never run it.
            yield Event("error", {"code": "MODEL_TRUNCATED", "message": "The model's request was cut off. Try again."})
            return

        results: list[dict[str, Any]] = []
        for call in turn.tool_calls:
            yield Event("tool", {"id": call.id, "name": call.name, "status": "started"})
            outcome = await _run_tool(tools, known, call, settings)
            usage["tool_calls"] += 1
            usage["tool_errors"] += int(outcome.is_error)
            yield Event(
                "tool",
                {
                    "id": call.id,
                    "name": call.name,
                    "status": "error" if outcome.is_error else "ok",
                    "summary": _summarize(outcome),
                },
            )
            results.append(
                {"type": "tool_result", "tool_use_id": call.id, "content": outcome.text, "is_error": outcome.is_error}
            )
        # The assistant turn goes back unchanged, and every result of the turn in ONE user message.
        messages.append({"role": "assistant", "content": turn.content})
        messages.append({"role": "user", "content": results})

    yield Event(
        "error",
        {"code": "TOOL_LIMIT", "message": "The assistant stopped after too many tool calls without reaching an answer."},
    )


async def _run_tool(tools: ToolClient, known: set[str], call: ToolCall, settings: Settings) -> ToolOutcome:
    if call.error is not None:
        return ToolOutcome(f"INVALID_ARGUMENTS: {call.error}", True)
    if call.name not in known:
        # The model can only call what the MCP endpoint listed for this user.
        return ToolOutcome(f"UNKNOWN_TOOL: no tool named {call.name!r} is available.", True)
    try:
        outcome = await tools.call_tool(call.name, call.arguments)
    except Exception:
        log.exception("tool call failed", extra={"tool": call.name})
        return ToolOutcome("TOOL_UNAVAILABLE: the tool could not be reached. No information was retrieved.", True)
    if len(outcome.text) > settings.max_tool_result_chars:
        return ToolOutcome(
            "RESULT_TOO_LARGE: the result was too large to read. Narrow the request (for example add max_price or text).",
            True,
        )
    return outcome
