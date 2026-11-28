"""HTTP interface of the core service: REST for operations, SSE for change hints, MCP mounted alongside.

Start with: `uvicorn travel_core.api:create_app --factory`.
"""

import asyncio
import contextlib
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, text
from starlette.exceptions import HTTPException as StarletteHTTPException

from travel_core import bookings, documents, search, trips, views
from travel_core.authz import Action, authorize
from travel_core.config import Settings, get_settings
from travel_core.errors import AppError, ErrorBody, NotFound, Unauthenticated
from travel_core.events import RESYNC, EventHub
from travel_core.identity import SESSION_COOKIE, issue_token, verify_token
from travel_core.logging_setup import configure_logging, correlation_id, new_correlation_id
from travel_core.mcp_server import McpAuthGate, build_mcp, build_mcp_app
from travel_core.models import Trip, User
from travel_core.provider.types import ProviderRefused, ProviderUnreachable
from travel_core.runtime import Runtime
from travel_core.schemas import (
    AddItemIn,
    AssistantTokenOut,
    BookingDetail,
    BookingIn,
    BookingOut,
    DocumentOut,
    ItemSaved,
    MemberIn,
    QuoteOut,
    ReorderIn,
    Saved,
    SearchIn,
    SearchOut,
    SessionIn,
    SessionOut,
    TripCreate,
    TripSummary,
    TripUpdate,
    TripView,
    UserOut,
)

log = logging.getLogger("travel_core.api")

# The schema revision this build expects. Readiness fails until migrations reach it.
EXPECTED_SCHEMA_REVISION = "0001"

ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorBody} for code in (401, 403, 404, 409, 422, 429, 503, 504)
}


def _rt(request: Request) -> Runtime:
    return request.app.state.rt


def _current_user(request: Request) -> uuid.UUID:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise Unauthenticated("Sign in to continue.")
    # Only `app` tokens are accepted here. The assistant's `mcp` token cannot call the REST API.
    return verify_token(_rt(request).settings, token, "app")


Rt = Annotated[Runtime, Depends(_rt)]
UserId = Annotated[uuid.UUID, Depends(_current_user)]


def _error(
    request: Request,
    status: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body = ErrorBody(code=code, message=message, details=details, request_id=correlation_id.get() or "unknown")
    return JSONResponse(body.model_dump(mode="json", exclude_none=True), status_code=status, headers=headers)


def create_app(runtime: Runtime | None = None, settings: Settings | None = None) -> FastAPI:
    settings = settings or (runtime.settings if runtime else get_settings())
    configure_logging(settings.log_level)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        rt = runtime or Runtime.build(settings)
        hub = EventHub(rt)
        app.state.rt = rt
        app.state.hub = hub
        documents.get_storage(rt).prepare()
        mcp_server = build_mcp(rt)
        app.state.mcp_server = mcp_server
        # Unmatched paths fall through to the MCP app, which serves exactly MCP_PATH.
        app.mount("/", McpAuthGate(build_mcp_app(rt, mcp_server), rt))
        hub.start()
        # A mounted sub-application does not run its own lifespan, so the MCP session manager is started here.
        async with mcp_server.session_manager.run():
            log.info("api started")
            yield
        await hub.stop()
        if runtime is None:
            await rt.aclose()
        log.info("api stopped")

    app = FastAPI(
        title="Travel planning platform API",
        version="0.1.0",
        description="Application API. Money is USD, encoded as strings with exactly two decimals.",
        lifespan=lifespan,
        responses=ERROR_RESPONSES,
    )

    # --- Cross-cutting -------------------------------------------------------------------

    @app.middleware("http")
    async def request_context(request: Request, call_next: Any) -> Response:
        request_id = new_correlation_id("req")
        started = time.perf_counter()
        response: Response = await call_next(request)
        response.headers["X-Request-Id"] = request_id
        if not request.url.path.endswith(("/healthz", "/readyz")):
            log.info(
                "request",
                extra={
                    "method": request.method,
                    "path": request.url.path,
                    "status": response.status_code,
                    "ms": round((time.perf_counter() - started) * 1000, 1),
                },
            )
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        return _error(request, exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = []
        for err in exc.errors():
            location = [str(part) for part in err["loc"] if part not in ("body", "query", "path")]
            fields.append({"field": ".".join(location) or "request", "problem": err["msg"].removeprefix("Value error, ")})
        summary = "; ".join(f"{f['field']}: {f['problem']}" for f in fields[:5])
        return _error(
            request,
            422,
            "VALIDATION_ERROR",
            f"Nothing was saved. Fix these and try again: {summary}",
            {"fields": fields},
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return _error(request, exc.status_code, code, str(exc.detail))

    @app.exception_handler(ProviderRefused)
    async def provider_refused(request: Request, exc: ProviderRefused) -> JSONResponse:
        refused = exc.refused
        details = {"provider_request_id": refused.request_id, "provider_code": refused.code}
        if refused.http_status == 404:
            return _error(
                request, 404, "OFFER_NOT_FOUND", "The provider no longer has this offer. Nothing was changed.", details
            )
        if refused.http_status == 429:
            wait = refused.retry_after_s or 1
            return _error(
                request,
                429,
                "PROVIDER_RATE_LIMITED",
                f"The provider is rate limiting requests. Nothing was changed; try again in {wait} s.",
                details,
                headers={"Retry-After": str(wait)},
            )
        return _error(
            request,
            503,
            "PROVIDER_UNAVAILABLE",
            "The provider could not answer. Nothing was changed; try again.",
            details,
        )

    @app.exception_handler(ProviderUnreachable)
    async def provider_unreachable(request: Request, exc: ProviderUnreachable) -> JSONResponse:
        return _error(
            request,
            504,
            "PROVIDER_TIMEOUT",
            f"The provider did not answer in time ({exc.reason}). Nothing was changed; try again.",
        )

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return _error(
            request, 500, "INTERNAL_ERROR", "Something went wrong on our side. Quote the request id when reporting it."
        )

    # --- Health --------------------------------------------------------------------------

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "alive"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request) -> JSONResponse:
        """Ready means: database reachable, schema at the expected revision, change listener connected."""
        rt, hub = _rt(request), request.app.state.hub
        checks: dict[str, str] = {}
        try:
            async with rt.engine.connect() as conn:
                revision = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar()
            checks["database"] = "ok"
            checks["schema"] = (
                "ok" if revision == EXPECTED_SCHEMA_REVISION else f"expected {EXPECTED_SCHEMA_REVISION}, found {revision}"
            )
        except Exception as exc:
            checks["database"] = f"unavailable: {type(exc).__name__}"
        checks["change_listener"] = "ok" if hub.connected.is_set() else "connecting"
        ready = all(value == "ok" for value in checks.values())
        return JSONResponse(
            {"status": "ready" if ready else "not ready", "checks": checks}, status_code=200 if ready else 503
        )

    # --- Identity (test identities; no passwords by design, see README) --------------------

    @app.get("/api/users", response_model=list[UserOut], tags=["identity"])
    async def list_users(rt: Rt) -> list[UserOut]:
        async with rt.sessions() as session:
            users = (await session.scalars(select(User).order_by(User.handle))).all()
            return [views.user_out(u) for u in users]

    @app.post("/api/session", response_model=SessionOut, tags=["identity"])
    async def sign_in(data: SessionIn, rt: Rt, response: Response) -> SessionOut:
        async with rt.sessions() as session:
            user = await session.scalar(select(User).where(User.handle == data.handle))
        if user is None:
            raise NotFound("No test identity has that handle.")
        response.set_cookie(
            SESSION_COOKIE,
            issue_token(rt.settings, user.id, "app"),
            max_age=rt.settings.session_ttl_s,
            httponly=True,
            samesite="strict",
            secure=rt.settings.cookie_secure,
            path="/",
        )
        return SessionOut(user=views.user_out(user))

    @app.get("/api/session", response_model=SessionOut, tags=["identity"])
    async def who_am_i(rt: Rt, user_id: UserId) -> SessionOut:
        async with rt.sessions() as session:
            user = await session.get(User, user_id)
        if user is None:
            raise Unauthenticated("Sign in to continue.")
        return SessionOut(user=views.user_out(user))

    @app.delete("/api/session", status_code=204, tags=["identity"])
    async def sign_out(response: Response) -> None:
        response.delete_cookie(SESSION_COOKIE, path="/")

    @app.post("/api/assistant-token", response_model=AssistantTokenOut, tags=["identity"])
    async def assistant_token(rt: Rt, user_id: UserId) -> AssistantTokenOut:
        """A short-lived, read-only credential for the assistant. It is valid only at the MCP endpoint."""
        return AssistantTokenOut(
            token=issue_token(rt.settings, user_id, "mcp"), expires_in=rt.settings.assistant_token_ttl_s
        )

    # --- Trips ---------------------------------------------------------------------------

    @app.get("/api/trips", response_model=list[TripSummary], tags=["trips"])
    async def list_trips(rt: Rt, user_id: UserId) -> list[TripSummary]:
        return await trips.list_trips(rt, user_id)

    @app.post("/api/trips", response_model=TripSummary, status_code=201, tags=["trips"])
    async def create_trip(data: TripCreate, rt: Rt, user_id: UserId) -> TripSummary:
        return await trips.create_trip(rt, user_id, data)

    @app.get("/api/trips/{trip_id}", response_model=TripView, tags=["trips"])
    async def get_trip(trip_id: uuid.UUID, rt: Rt, user_id: UserId) -> TripView:
        return await trips.get_trip(rt, user_id, trip_id)

    @app.patch("/api/trips/{trip_id}", response_model=Saved, tags=["trips"])
    async def update_trip(trip_id: uuid.UUID, data: TripUpdate, rt: Rt, user_id: UserId) -> Saved:
        return Saved(seq=await trips.update_trip(rt, user_id, trip_id, data))

    @app.put("/api/trips/{trip_id}/members/{member_id}", response_model=Saved, tags=["participants"])
    async def set_member(trip_id: uuid.UUID, member_id: uuid.UUID, data: MemberIn, rt: Rt, user_id: UserId) -> Saved:
        return Saved(seq=await trips.set_member(rt, user_id, trip_id, member_id, data.role, data.base_seq))

    @app.delete("/api/trips/{trip_id}/members/{member_id}", response_model=Saved, tags=["participants"])
    async def remove_member(
        trip_id: uuid.UUID, member_id: uuid.UUID, rt: Rt, user_id: UserId, base_seq: Annotated[int, Query()]
    ) -> Saved:
        return Saved(seq=await trips.remove_member(rt, user_id, trip_id, member_id, base_seq))

    # --- Search and itinerary ------------------------------------------------------------

    @app.post("/api/trips/{trip_id}/search", response_model=SearchOut, tags=["search"])
    async def search_offers(trip_id: uuid.UUID, data: SearchIn, rt: Rt, user_id: UserId) -> SearchOut:
        return await search.search(rt, user_id, trip_id, data)

    @app.post("/api/trips/{trip_id}/items", response_model=ItemSaved, status_code=201, tags=["itinerary"])
    async def add_item(trip_id: uuid.UUID, data: AddItemIn, rt: Rt, user_id: UserId) -> ItemSaved:
        result = await trips.add_item(rt, user_id, trip_id, data.offer_id)
        return ItemSaved(seq=result.seq, item=result.item)

    @app.delete("/api/trips/{trip_id}/items/{item_id}", response_model=Saved, tags=["itinerary"])
    async def remove_item(
        trip_id: uuid.UUID, item_id: uuid.UUID, rt: Rt, user_id: UserId, base_seq: Annotated[int, Query()]
    ) -> Saved:
        return Saved(seq=await trips.remove_item(rt, user_id, trip_id, item_id, base_seq))

    @app.put("/api/trips/{trip_id}/items/order", response_model=Saved, tags=["itinerary"])
    async def reorder_items(trip_id: uuid.UUID, data: ReorderIn, rt: Rt, user_id: UserId) -> Saved:
        return Saved(seq=await trips.reorder_items(rt, user_id, trip_id, data.item_ids, data.base_seq))

    @app.post("/api/trips/{trip_id}/items/{item_id}/refresh", response_model=QuoteOut, tags=["itinerary"])
    async def refresh_item(trip_id: uuid.UUID, item_id: uuid.UUID, rt: Rt, user_id: UserId) -> QuoteOut:
        """Review step before booking: re-read current terms from the provider."""
        return await trips.refresh_item(rt, user_id, trip_id, item_id)

    # --- Bookings ------------------------------------------------------------------------

    @app.post(
        "/api/trips/{trip_id}/bookings",
        response_model=BookingOut,
        status_code=202,
        tags=["bookings"],
        responses={
            200: {"model": BookingOut, "description": "Repeated request: the booking already requested with this key."}
        },
    )
    async def request_booking(
        trip_id: uuid.UUID, data: BookingIn, rt: Rt, user_id: UserId, response: Response
    ) -> BookingOut:
        """Explicit confirmation of reviewed terms. 202: saved and queued; the outcome arrives later."""
        booking, created = await bookings.request_booking(rt, user_id, trip_id, data)
        if not created:
            response.status_code = 200
        return booking

    @app.get("/api/bookings/{booking_id}", response_model=BookingDetail, tags=["bookings"])
    async def get_booking(booking_id: uuid.UUID, rt: Rt, user_id: UserId) -> BookingDetail:
        return await bookings.get_booking(rt, user_id, booking_id)

    @app.post("/api/bookings/{booking_id}/reconcile", response_model=BookingDetail, tags=["bookings"])
    async def reconcile_booking(booking_id: uuid.UUID, rt: Rt, user_id: UserId) -> BookingDetail:
        return await bookings.reconcile_now(rt, user_id, booking_id)

    # --- Documents -----------------------------------------------------------------------

    @app.post(
        "/api/trips/{trip_id}/documents",
        response_model=DocumentOut,
        status_code=202,
        tags=["documents"],
        responses={200: {"model": DocumentOut, "description": "An identical document already exists; it is returned."}},
    )
    async def request_document(trip_id: uuid.UUID, rt: Rt, user_id: UserId, response: Response) -> DocumentOut:
        document, created = await documents.request_document(rt, user_id, trip_id)
        if not created:
            response.status_code = 200
        return document

    @app.get("/api/documents/{document_id}", response_model=DocumentOut, tags=["documents"])
    async def get_document(document_id: uuid.UUID, rt: Rt, user_id: UserId) -> DocumentOut:
        return await documents.get_document(rt, user_id, document_id)

    @app.post("/api/documents/{document_id}/retry", response_model=DocumentOut, tags=["documents"])
    async def retry_document(document_id: uuid.UUID, rt: Rt, user_id: UserId) -> DocumentOut:
        return await documents.retry_document(rt, user_id, document_id)

    @app.get("/api/documents/{document_id}/download", tags=["documents"], response_class=Response)
    async def download_document(document_id: uuid.UUID, rt: Rt, user_id: UserId) -> Response:
        document, data = await documents.download_document(rt, user_id, document_id)
        filename = f"trip-summary-v{document.trip_seq}-{document.snapshot_at:%Y%m%dT%H%M%SZ}.html"
        return Response(
            content=data,
            media_type="text/html; charset=utf-8",
            headers={
                # Always a download, never rendered in the application's origin.
                "Content-Disposition": f'attachment; filename="{filename}"',
                "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
                "ETag": f'"{document.sha256}"',
            },
        )

    # --- Change hints (SSE) --------------------------------------------------------------

    @app.get("/api/trips/{trip_id}/events", tags=["realtime"], response_class=StreamingResponse)
    async def trip_events(trip_id: uuid.UUID, request: Request, rt: Rt, user_id: UserId) -> StreamingResponse:
        """Server-sent hints that the trip changed. Clients refetch `GET /api/trips/{id}`; hints carry no data.

        Events: `hello` {seq} once at start; `change` {kind}; `ping` {} as a heartbeat; `revoked` {} when
        access to the trip ends, after which the stream closes.
        """
        hub: EventHub = request.app.state.hub

        async def allowed() -> bool:
            try:
                async with rt.sessions() as session:
                    await authorize(session, user_id, trip_id, Action.VIEW)
                return True
            except AppError:
                return False

        async with rt.sessions() as session:
            await authorize(session, user_id, trip_id, Action.VIEW)
            seq = await session.scalar(select(Trip.seq).where(Trip.id == trip_id))

        async def stream() -> AsyncIterator[str]:
            # Subscribe before the first byte: anything that changes from here on produces a hint,
            # and the client fetches its snapshot only after receiving `hello`.
            queue = hub.subscribe(trip_id)
            try:
                yield f"event: hello\ndata: {json.dumps({'seq': seq})}\n\n"
                while True:
                    try:
                        kind = await asyncio.wait_for(queue.get(), timeout=rt.settings.sse_heartbeat_s)
                    except TimeoutError:
                        kind = None
                    # Permissions are re-checked for the life of the subscription, not only at connect.
                    if (kind is None or kind in ("members", RESYNC)) and not await allowed():
                        yield "event: revoked\ndata: {}\n\n"
                        return
                    if kind is None:
                        # A named event (not an SSE comment) so browsers can see it and detect a dead stream.
                        yield "event: ping\ndata: {}\n\n"
                    else:
                        yield f"event: change\ndata: {json.dumps({'kind': kind})}\n\n"
            finally:
                hub.unsubscribe(trip_id, queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
        )

    return app
