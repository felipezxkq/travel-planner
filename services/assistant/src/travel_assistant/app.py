"""HTTP interface of the assistant service.

`POST /assistant/chat` streams server-sent events:
  tool  {id, name, status: started|ok|error, summary?}
  text  {delta}
  done  {input_tokens, output_tokens, tool_calls, tool_errors, rounds}
  error {code, message}
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from travel_assistant import agent, mcp_client
from travel_assistant.agent import Event
from travel_assistant.azure_model import AzureOpenAIModel
from travel_assistant.config import Settings, get_settings
from travel_assistant.model import AnthropicModel, Model

log = logging.getLogger("travel_assistant")


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trip_id: uuid.UUID
    messages: Annotated[list[ChatMessage], Field(min_length=1, max_length=40)]

    @model_validator(mode="after")
    def _last_is_user(self) -> "ChatIn":
        if self.messages[-1].role != "user":
            raise ValueError("the last message must be from the user")
        return self


def _sse(event: Event) -> str:
    return f"event: {event.name}\ndata: {json.dumps(event.data)}\n\n"


def _error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"code": code, "message": message}, status_code=status)


def create_app(settings: Settings | None = None, model_factory: Callable[[], Model] | None = None) -> FastAPI:
    """`model_factory` lets tests and deterministic evaluations supply a scripted model."""
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level)
    state: dict[str, Any] = {}

    def get_model() -> Model | None:
        if model_factory is not None:
            return model_factory()
        if not settings.model_configured:
            return None
        if "model" not in state:
            state["model"] = AzureOpenAIModel(settings) if settings.provider == "azure_openai" else AnthropicModel(settings)
        return state["model"]

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        model = state.get("model")
        if model is not None:
            await model.aclose()

    app = FastAPI(title="Travel planning assistant", version="0.1.0", lifespan=lifespan)

    @app.get("/assistant/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/assistant/status")
    async def status() -> dict[str, Any]:
        configured = model_factory is not None or settings.model_configured
        return {
            "model_configured": configured,
            "model": settings.model_name if configured else None,
            "provider": settings.provider if configured else None,
        }

    @app.post("/assistant/chat")
    async def chat(body: ChatIn, request: Request, authorization: Annotated[str | None, Header()] = None) -> Any:
        scheme, _, token = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return _error(401, "UNAUTHENTICATED", "An assistant token is required.")
        model = get_model()
        if model is None:
            return _error(503, "MODEL_NOT_CONFIGURED", "The assistant has no model credential configured. See the README.")

        history = [{"role": m.role, "content": m.content} for m in body.messages]
        queue: asyncio.Queue[Event | None] = asyncio.Queue()
        connected = asyncio.Event()
        failure: dict[str, JSONResponse] = {}

        async def work() -> None:
            # The MCP session lives entirely inside this task (its task group must be entered and
            # exited by the same task), and cancelling the task tears everything down, including
            # the model stream, so nobody pays for tokens after the browser has gone.
            try:
                async with mcp_client.connect(settings, token.strip()) as tools:
                    connected.set()
                    async for event in agent.run_chat(
                        settings=settings, model=model, tools=tools, trip_id=str(body.trip_id), history=history
                    ):
                        await queue.put(event)
            except mcp_client.McpUnauthorized:
                failure["response"] = _error(401, "UNAUTHENTICATED", "The assistant token is invalid or expired.")
            except mcp_client.McpUnavailable:
                failure["response"] = _error(502, "TOOLS_UNAVAILABLE", "The application's tools could not be reached.")
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("chat failed")
                await queue.put(Event("error", {"code": "ASSISTANT_ERROR", "message": "The assistant failed unexpectedly."}))
            finally:
                connected.set()
                await queue.put(None)

        task = asyncio.create_task(work())
        await connected.wait()
        if "response" in failure:
            await task
            return failure["response"]

        async def stream() -> AsyncIterator[str]:
            try:
                while True:
                    event = await queue.get()
                    if event is None:
                        return
                    yield _sse(event)
            finally:
                if not task.done():
                    task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task

        return StreamingResponse(
            stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        )

    return app
