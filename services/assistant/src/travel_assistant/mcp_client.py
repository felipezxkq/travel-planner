"""MCP client side: connect to the application's MCP endpoint as the acting user."""

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx2
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent

from travel_assistant.agent import DiscoveredTool, ToolOutcome
from travel_assistant.config import Settings


class McpUnauthorized(Exception):
    pass


class McpUnavailable(Exception):
    pass


class McpTools:
    def __init__(self, client: Client):
        self._client = client

    async def list_tools(self) -> list[DiscoveredTool]:
        listed = await self._client.list_tools()
        return [
            DiscoveredTool(name=tool.name, description=tool.description or "", input_schema=dict(tool.input_schema))
            for tool in listed.tools
        ]

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolOutcome:
        result = await self._client.call_tool(name, arguments)
        text = "\n".join(block.text for block in result.content if isinstance(block, TextContent))
        structured = result.structured_content
        if not result.is_error and structured is not None:
            # Structured output is the tool's exact return value (an empty list has no text blocks at all).
            value = structured["result"] if isinstance(structured, dict) and set(structured) == {"result"} else structured
            text = json.dumps(value)
        return ToolOutcome(text=text or "(no content)", is_error=bool(result.is_error))


@contextlib.asynccontextmanager
async def connect(settings: Settings, token: str) -> AsyncIterator[McpTools]:
    """Open an MCP session that carries the user's read-only token on every request.

    This service cannot verify or mint tokens (it holds no secret); the application decides
    whether the token is valid. An invalid token is reported before any model call is made, so
    the service cannot be used as an open proxy to the model.
    """
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx2.AsyncClient(headers=headers, timeout=settings.mcp_timeout_s) as http:
        probe_headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
        try:
            probe = await http.post(
                settings.mcp_url, json={"jsonrpc": "2.0", "id": 0, "method": "ping"}, headers=probe_headers
            )
        except httpx2.HTTPError as exc:
            raise McpUnavailable(str(exc)) from exc
        if probe.status_code in (401, 403):
            raise McpUnauthorized
        if probe.status_code >= 500:
            raise McpUnavailable(f"MCP endpoint answered {probe.status_code}")
        async with Client(streamable_http_client(settings.mcp_url, http_client=http)) as client:
            yield McpTools(client)
