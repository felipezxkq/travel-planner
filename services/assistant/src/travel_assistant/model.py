"""The language model behind a small interface, so the agent loop can be tested deterministically.

`AnthropicModel` (Claude, official SDK) and `azure_model.AzureOpenAIModel` (a chat deployment in
Azure AI Foundry) are the real implementations, both streaming. The agent loop keeps the
conversation in one neutral shape; each implementation translates it to its own wire format.
`ScriptedModel` replays prepared turns: it exercises tool discovery, tool calls, error paths and
the wire protocol without any model access or cost.
"""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic

from travel_assistant.config import Settings

Message = dict[str, Any]
ToolSpec = dict[str, Any]


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    # Set when the model produced arguments that could not be read; the call is then not executed.
    error: str | None = None


@dataclass(frozen=True)
class Turn:
    """One completed model turn."""

    content: Any  # what to append as the assistant message, unchanged (includes thinking and tool_use blocks)
    tool_calls: tuple[ToolCall, ...]
    stop_reason: str
    input_tokens: int = 0
    output_tokens: int = 0


class ModelError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Model(Protocol):
    def stream_turn(
        self, *, system: list[dict[str, Any]], messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[TextDelta | Turn]: ...


class AnthropicModel:
    def __init__(self, settings: Settings):
        assert settings.anthropic_api_key is not None
        self._settings = settings
        self._client = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key.get_secret_value(), timeout=settings.model_timeout_s
        )

    async def aclose(self) -> None:
        await self._client.close()

    async def stream_turn(
        self, *, system: list[dict[str, Any]], messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[TextDelta | Turn]:
        settings = self._settings
        request: dict[str, Any] = {
            "model": settings.model,
            "max_tokens": settings.max_tokens,
            "system": system,
            "messages": messages,
            "tools": tools,
            # Thinking is adaptive by default on current models; effort is the depth control.
            "output_config": {"effort": settings.effort},
        }
        if settings.use_refusal_fallback:
            # If a safety classifier declines, the API re-runs the request on a fallback model.
            manager = self._client.beta.messages.stream(
                **request, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
            )
        else:
            manager = self._client.messages.stream(**request)
        try:
            async with manager as stream:
                async for event in stream:
                    if event.type == "text":
                        yield TextDelta(event.text)
                final = await stream.get_final_message()
        except anthropic.AuthenticationError as exc:
            raise ModelError("MODEL_AUTH", "The model API key was rejected.") from exc
        except anthropic.PermissionDeniedError as exc:
            raise ModelError("MODEL_AUTH", "The model API key lacks permission for this model.") from exc
        except anthropic.RateLimitError as exc:
            raise ModelError("MODEL_RATE_LIMITED", "The model is rate limited right now. Try again shortly.") from exc
        except anthropic.APIStatusError as exc:
            raise ModelError("MODEL_ERROR", f"The model API returned an error ({exc.status_code}).") from exc
        except anthropic.APIConnectionError as exc:
            raise ModelError("MODEL_UNAVAILABLE", "The model API could not be reached.") from exc

        calls = tuple(
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input) if isinstance(block.input, dict) else {})
            for block in final.content
            if block.type == "tool_use"
        )
        yield Turn(
            content=final.content,
            tool_calls=calls,
            stop_reason=final.stop_reason or "end_turn",
            input_tokens=final.usage.input_tokens,
            output_tokens=final.usage.output_tokens,
        )


@dataclass
class ScriptedTurn:
    text: str = ""
    tool_calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    stop_reason: str | None = None


class ScriptedModel:
    """Deterministic stand-in for the model.

    `script` is either a list of turns, or a function that receives the request (system, messages,
    tools) and returns the next turn, which lets a test react to tool results.
    """

    def __init__(self, script: list[ScriptedTurn] | Callable[[list[Message], list[ToolSpec]], ScriptedTurn]):
        self._script = script
        self._index = 0
        self.requests: list[dict[str, Any]] = []

    async def stream_turn(
        self, *, system: list[dict[str, Any]], messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[TextDelta | Turn]:
        self.requests.append({"system": system, "messages": [*messages], "tools": tools})
        if callable(self._script):
            turn = self._script(messages, tools)
        else:
            turn = self._script[min(self._index, len(self._script) - 1)]
        self._index += 1
        for word in turn.text.split(" ") if turn.text else []:
            yield TextDelta(word + " ")
        calls = tuple(
            ToolCall(id=f"toolu_{self._index}_{n}", name=name, arguments=arguments)
            for n, (name, arguments) in enumerate(turn.tool_calls)
        )
        content: list[dict[str, Any]] = []
        if turn.text:
            content.append({"type": "text", "text": turn.text})
        content.extend({"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in calls)
        yield Turn(
            content=content,
            tool_calls=calls,
            stop_reason=turn.stop_reason or ("tool_use" if calls else "end_turn"),
        )
