"""Read-only MCP layer (PRD US-11 and US-12).

The MCP endpoint is a third interface of this service, next to REST and SSE, over the same
application functions and the same `authorize` decision.

Read-only by construction, not by prompt:
- only the tools below are registered, none of which writes; `tests/test_mcp.py` pins the exact
  list, so adding a tool is a deliberate, reviewed change;
- identity comes from the verified bearer token of each request (audience `mcp`), never from tool
  arguments, so knowing a trip id grants nothing;
- the `mcp` token is rejected by every REST endpoint, so the assistant holds no credential that
  could change anything even if it tried.

Tool errors are returned as short, sanitized `CODE: message` strings: enough for the assistant to
explain what failed, without internal details.
"""

import json
import logging
import uuid
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError
from starlette.applications import Starlette
from starlette.types import ASGIApp, Receive, Scope, Send

from travel_core import search as search_service
from travel_core import trips as trip_service
from travel_core.authz import Action, authorize
from travel_core.clock import utcnow
from travel_core.errors import AppError, Unauthenticated
from travel_core.identity import verify_token
from travel_core.logging_setup import correlation_id
from travel_core.provider.types import ProviderRefused, ProviderUnreachable
from travel_core.runtime import Runtime
from travel_core.schemas import SearchIn

log = logging.getLogger(__name__)

MCP_PATH = "/mcp"
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
# Search reads from an external system, hence openWorldHint.
READ_ONLY_EXTERNAL = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True)

INSTRUCTIONS = (
    "Read-only access to the signed-in user's trips in the travel planning application. "
    "You can list trips, read a trip (itinerary, findings, bookings), read its budget, search provider offers "
    "and re-check one offer. You cannot change an itinerary or request a booking; users do that in the application. "
    "All prices are USD. Search results and unbooked itinerary prices are estimates, not guaranteed and not bookings."
)


def _bearer(headers: Any) -> str:
    value = (headers or {}).get("authorization", "")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise Unauthenticated("A bearer token is required.")
    return token.strip()


def _safe(exc: Exception) -> ToolError:
    """Map failures to sanitized tool errors (never stack traces, SQL or provider internals)."""
    if isinstance(exc, AppError):
        return ToolError(f"{exc.code}: {exc.message}")
    if isinstance(exc, ProviderRefused):
        return ToolError(f"{exc.refused.code}: The travel provider refused the request ({exc.refused.message}).")
    if isinstance(exc, ProviderUnreachable):
        return ToolError("PROVIDER_UNAVAILABLE: The travel provider did not answer. No information was retrieved.")
    if isinstance(exc, ValidationError | ValueError):
        return ToolError(f"INVALID_ARGUMENTS: {exc}")
    log.exception("unexpected MCP tool failure")
    return ToolError("INTERNAL_ERROR: The tool failed unexpectedly. No information was retrieved.")


def _trip_id(value: str) -> uuid.UUID:
    try:
        return uuid.UUID(value)
    except ValueError as exc:
        raise ValueError("trip_id must be a UUID taken from list_trips") from exc


def build_mcp(rt: Runtime) -> MCPServer:
    server = MCPServer(name="travel-planner", instructions=INSTRUCTIONS)

    def acting_user(ctx: Context) -> uuid.UUID:
        # Read from this request's own headers on every call; nothing is cached between requests.
        return verify_token(rt.settings, _bearer(ctx.headers), "mcp")

    @server.tool(annotations=READ_ONLY, description="List the trips the signed-in user participates in, with their role.")
    async def list_trips(ctx: Context) -> list[dict[str, Any]]:
        try:
            trips = await trip_service.list_trips(rt, acting_user(ctx))
            return [t.model_dump(mode="json") for t in trips]
        except Exception as exc:
            raise _safe(exc) from exc

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "Read one trip the user can access: details, participants, itinerary items with schedule and price, "
            "findings (expired prices, overlaps, missing information) and booking statuses. "
            "price_kind tells whether a price is an estimate, a requested booking, or a confirmed booking."
        ),
    )
    async def get_trip(trip_id: str, ctx: Context) -> dict[str, Any]:
        try:
            view = await trip_service.get_trip(rt, acting_user(ctx), _trip_id(trip_id))
            data = view.model_dump(mode="json", exclude={"documents", "costs"})
            for booking in data["bookings"]:
                booking.pop("accepted_offer", None)
            return data
        except Exception as exc:
            raise _safe(exc) from exc

    @server.tool(
        annotations=READ_ONLY,
        description=(
            "Read the trip's itemized costs in USD: confirmed booking prices, requested or unresolved bookings, "
            "and estimates, with the total, the budget and what remains."
        ),
    )
    async def get_budget(trip_id: str, ctx: Context) -> dict[str, Any]:
        try:
            view = await trip_service.get_trip(rt, acting_user(ctx), _trip_id(trip_id))
            return view.costs.model_dump(mode="json")
        except Exception as exc:
            raise _safe(exc) from exc

    @server.tool(
        annotations=READ_ONLY_EXTERNAL,
        description=(
            "Search the travel provider for options for a trip. Dates and party size default to the trip's. "
            "status is one of complete, partial (some suppliers failed; results are incomplete), empty, or failed. "
            "Prices are estimates. Results are sorted: available first, then cheapest."
        ),
    )
    async def search_offers(
        trip_id: str,
        category: Literal["transport", "accommodation", "activity"],
        destination: Annotated[str, Field(description="Place to search, for example a trip destination")],
        ctx: Context,
        origin: Annotated[str | None, Field(description="Required for transport")] = None,
        starts_on: Annotated[str | None, Field(description="ISO date; defaults to the trip start")] = None,
        ends_on: Annotated[str | None, Field(description="ISO date; defaults to the trip end")] = None,
        travelers: Annotated[int | None, Field(description="Defaults to the trip's party size")] = None,
        max_price: Annotated[str | None, Field(description="Upper price bound as a string such as '300.00'")] = None,
        text: Annotated[str | None, Field(description="Words that must appear in the option")] = None,
        fresh: Annotated[
            bool, Field(description="True to ask the provider again instead of reusing a recent result")
        ] = False,
    ) -> dict[str, Any]:
        try:
            query = SearchIn.model_validate(
                {
                    "category": category,
                    "destination": destination,
                    "origin": origin,
                    "starts_on": starts_on,
                    "ends_on": ends_on,
                    "travelers": travelers,
                    "max_price": max_price,
                    "text": text,
                    "fresh": fresh,
                }
            )
            result = await search_service.search(rt, acting_user(ctx), _trip_id(trip_id), query, lane="assistant")
            return result.model_dump(mode="json")
        except Exception as exc:
            raise _safe(exc) from exc

    @server.tool(
        annotations=READ_ONLY_EXTERNAL,
        description=(
            "Re-check one provider offer's current price, availability and quote validity. "
            "Requires a trip the user can access. The result is still an estimate, not a booking."
        ),
    )
    async def get_offer(trip_id: str, offer_id: str, ctx: Context) -> dict[str, Any]:
        try:
            user_id = acting_user(ctx)
            async with rt.sessions() as session:
                await authorize(session, user_id, _trip_id(trip_id), Action.VIEW)
            offer = await rt.provider.get_offer(offer_id, lane="assistant")
            out = search_service.offer_out(offer, utcnow(), remaining_cents=None, in_itinerary=False)
            return out.model_dump(mode="json", exclude={"fits_budget", "in_itinerary"})
        except Exception as exc:
            raise _safe(exc) from exc

    return server


class McpAuthGate:
    """Front door of the mounted MCP application.

    Requests to the MCP path need a valid `mcp` token before the protocol layer sees them. Any
    other path that reaches this mount matched no API route, and gets the API's usual 404 body.
    """

    def __init__(self, app: ASGIApp, rt: Runtime):
        self._app = app
        self._rt = rt

    @staticmethod
    async def _json(
        send: Send, status: int, code: str, message: str, extra: list[tuple[bytes, bytes]] | None = None
    ) -> None:
        body = json.dumps({"code": code, "message": message, "request_id": correlation_id.get() or "unknown"}).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), *(extra or [])]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        if not scope.get("path", "").startswith(MCP_PATH):
            await self._json(send, 404, "NOT_FOUND", "No such resource.")
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        try:
            verify_token(self._rt.settings, _bearer(headers), "mcp")
        except Unauthenticated:
            await self._json(
                send, 401, "UNAUTHENTICATED", "A valid assistant token is required.", [(b"www-authenticate", b"Bearer")]
            )
            return
        await self._app(scope, receive, send)


def build_mcp_app(rt: Runtime, server: MCPServer) -> Starlette:
    hosts = [h.strip() for h in rt.settings.mcp_allowed_hosts.split(",") if h.strip()]
    return server.streamable_http_app(
        streamable_http_path=MCP_PATH,
        stateless_http=True,
        json_response=True,
        # Explicit on purpose: the SDK only enables this protection by default for localhost binds.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts, allowed_origins=[]
        ),
    )
