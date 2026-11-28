"""Model client for a chat deployment in Azure AI Foundry (OpenAI-compatible v1 endpoint).

The agent loop keeps the conversation in one neutral shape (user text, opaque assistant turns,
tool results). This module translates that shape to and from Chat Completions:

  system blocks            -> one `system` message
  tool results of a turn   -> one `tool` message per call (an error is prefixed with "ERROR: ")
  assistant turn           -> the assistant message exactly as the model produced it, including
                              its `tool_calls`, so call ids always match
"""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Protocol

import openai

from travel_assistant.config import Settings
from travel_assistant.model import Message, ModelError, TextDelta, ToolCall, ToolSpec, Turn

_STOP = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}

# The audience of Entra ID tokens accepted by Azure AI Foundry / Azure OpenAI resources.
ENTRA_SCOPE = "https://cognitiveservices.azure.com/.default"


class _Token(Protocol):
    @property
    def token(self) -> str: ...


class TokenCredential(Protocol):
    """The part of an azure-identity async credential this client uses."""

    async def get_token(self, *scopes: str) -> _Token: ...

    async def close(self) -> None: ...


def to_chat_messages(system: list[dict[str, Any]], messages: list[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": "\n\n".join(block["text"] for block in system)}]
    for message in messages:
        content = message["content"]
        if message["role"] == "assistant":
            if isinstance(content, dict) and content.get("role") == "assistant":
                out.append(content)  # produced by this client: pass back unchanged
            elif isinstance(content, str):
                out.append({"role": "assistant", "content": content})
            else:
                raise ValueError("assistant turn was not produced by this model client")
        elif isinstance(content, str):
            out.append({"role": "user", "content": content})
        else:
            for block in content:
                text = block["content"]
                out.append(
                    {
                        "role": "tool",
                        "tool_call_id": block["tool_use_id"],
                        "content": f"ERROR: {text}" if block.get("is_error") else text,
                    }
                )
    return out


def to_chat_tools(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]},
        }
        for t in tools
    ]


class AzureOpenAIModel:
    def __init__(self, settings: Settings, credential: TokenCredential | None = None):
        """`credential` is for tests; with managed identity the platform's credential is used."""
        assert settings.azure_endpoint
        self._settings = settings
        self._credential: TokenCredential | None = None
        api_key: str | Callable[[], Awaitable[str]]
        if settings.azure_auth == "managed_identity":
            if credential is None:
                # Imported here so key-based setups never load the identity library.
                from azure.identity.aio import ManagedIdentityCredential

                credential = ManagedIdentityCredential()
            self._credential = credential
            # Asked before every request. The credential caches the token and renews it before it
            # expires, so a long-running process never sends a stale one.
            api_key = self._entra_token
        else:
            assert settings.azure_api_key is not None
            # An API key or an Entra ID access token; the v1 endpoint takes either as a bearer credential.
            api_key = settings.azure_api_key.get_secret_value()
        self._client = openai.AsyncOpenAI(
            api_key=api_key,
            base_url=settings.azure_endpoint.rstrip("/") + "/openai/v1/",
            timeout=settings.model_timeout_s,
            max_retries=3,
        )

    async def _entra_token(self) -> str:
        assert self._credential is not None
        try:
            return (await self._credential.get_token(ENTRA_SCOPE)).token
        except Exception as exc:
            raise ModelError("MODEL_AUTH", "No access token could be obtained for the model resource.") from exc

    async def aclose(self) -> None:
        await self._client.close()
        if self._credential is not None:
            await self._credential.close()

    async def stream_turn(
        self, *, system: list[dict[str, Any]], messages: list[Message], tools: list[ToolSpec]
    ) -> AsyncIterator[TextDelta | Turn]:
        settings = self._settings
        request: dict[str, Any] = {
            "model": settings.azure_deployment,  # the deployment name, not the model name
            "messages": to_chat_messages(system, messages),
            "max_completion_tokens": settings.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = to_chat_tools(tools)
        if settings.azure_reasoning_effort:
            request["reasoning_effort"] = settings.azure_reasoning_effort

        text: list[str] = []
        partial: dict[int, dict[str, str]] = {}
        finish, input_tokens, output_tokens = "stop", 0, 0
        try:
            stream = await self._client.chat.completions.create(**request)
            async for chunk in stream:
                if chunk.usage is not None:
                    input_tokens, output_tokens = chunk.usage.prompt_tokens, chunk.usage.completion_tokens
                for choice in chunk.choices:
                    delta = choice.delta
                    if delta.content:
                        text.append(delta.content)
                        yield TextDelta(delta.content)
                    for fragment in delta.tool_calls or []:
                        slot = partial.setdefault(fragment.index, {"id": "", "name": "", "arguments": ""})
                        if fragment.id:
                            slot["id"] = fragment.id
                        if fragment.function and fragment.function.name:
                            slot["name"] = fragment.function.name
                        if fragment.function and fragment.function.arguments:
                            slot["arguments"] += fragment.function.arguments
                    if choice.finish_reason:
                        finish = choice.finish_reason
        except openai.AuthenticationError as exc:
            raise ModelError("MODEL_AUTH", "The model credential was rejected.") from exc
        except openai.PermissionDeniedError as exc:
            raise ModelError(
                "MODEL_AUTH", "The model credential lacks permission, or the resource is not reachable."
            ) from exc
        except openai.RateLimitError as exc:
            raise ModelError("MODEL_RATE_LIMITED", "The model is rate limited right now. Try again shortly.") from exc
        except openai.APIStatusError as exc:
            raise ModelError("MODEL_ERROR", f"The model API returned an error ({exc.status_code}).") from exc
        except openai.APIConnectionError as exc:
            raise ModelError("MODEL_UNAVAILABLE", "The model API could not be reached.") from exc

        calls: list[ToolCall] = []
        wire_calls: list[dict[str, Any]] = []
        for index in sorted(partial):
            slot = partial[index]
            raw = slot["arguments"] or "{}"
            arguments: dict[str, Any] = {}
            error: str | None = None
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    arguments = parsed
                else:
                    error = "tool arguments must be a JSON object"
            except ValueError:
                error = "tool arguments were not valid JSON"
            calls.append(ToolCall(id=slot["id"], name=slot["name"], arguments=arguments, error=error))
            wire_calls.append({"id": slot["id"], "type": "function", "function": {"name": slot["name"], "arguments": raw}})

        assistant: dict[str, Any] = {"role": "assistant", "content": "".join(text) or None}
        if wire_calls:
            assistant["tool_calls"] = wire_calls
        yield Turn(
            content=assistant,
            tool_calls=tuple(calls),
            stop_reason="tool_use" if calls and finish != "length" else _STOP.get(finish, "end_turn"),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
        )
