"""The public provider API: the five operations of docs/assignment/openAPI.json under /v1.

Handlers are ``async`` and never touch SQLite directly: every store call runs in the worker
threadpool with its own connection, and every simulated delay is an ``asyncio.sleep``, so a
stalled request never freezes the others.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from typing import Final

from fastapi import APIRouter, FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, ValidationError

from provider_mock.auth import authenticate
from provider_mock.errors import (
    ApiError,
    bad_request,
    conflict,
    error_response,
    install_error_handlers,
    json_response,
    not_found,
    rate_limited,
    request_id_of,
    unauthorized,
    unavailable,
)
from provider_mock.models import (
    Booking,
    CreateBookingBody,
    HealthView,
    Offer,
    SearchBody,
    SearchResponse,
    SupplierWarning,
    WarningCode,
    validation_details,
)
from provider_mock.records import FaultRecord, Operation, SupplierMode, SupplierRecord
from provider_mock.store import (
    BookingRejectedError,
    OfferNotFoundError,
    Store,
    UnknownSupplierError,
)
from provider_mock.timeutil import format_instant

logger = logging.getLogger("provider_mock")

MAX_BODY_BYTES: Final = 1_000_000
GARBAGE_BODY: Final = "<html><body><h1>500</h1>upstream gateway returned nonsense</body></html>"

_WARNING_CODES: Final[dict[SupplierMode, WarningCode]] = {
    "unavailable": "PROVIDER_UNAVAILABLE",
    "timeout": "PROVIDER_TIMEOUT",
    "rate_limited": "RATE_LIMITED",
}
_WARNING_MESSAGES: Final[dict[WarningCode, str]] = {
    "PROVIDER_UNAVAILABLE": "{name} did not complete the search.",
    "PROVIDER_TIMEOUT": "{name} timed out before completing the search.",
    "RATE_LIMITED": "{name} rate limit was reached.",
}

Action = Callable[[str], Awaitable[Response]]


def _reject_constant(name: str) -> object:
    raise ValueError(f"{name} is not valid JSON")


async def read_json_body[T: BaseModel](request: Request, model: type[T]) -> T:
    """Parse and validate a request body; any problem is a 400 with the error envelope."""
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        raise bad_request("Request body is too large.")
    try:
        data: object = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        # Escaped lone surrogates survive json.loads but cannot be stored as UTF-8 text.
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise bad_request("Request body is not valid JSON.") from exc
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise bad_request("Invalid request parameters or body.", validation_details(exc)) from exc


def _warning(supplier: SupplierRecord) -> SupplierWarning:
    code = _WARNING_CODES[supplier.mode]
    return SupplierWarning(
        provider_id=supplier.provider_id,
        code=code,
        message=_WARNING_MESSAGES[code].format(name=supplier.name),
    )


async def _apply_supplier_mode(supplier: SupplierRecord) -> None:
    """Supplier behaviour for getOffer and createBooking on that supplier's offers."""
    if supplier.mode in ("ok", "timeout") and supplier.latency_ms > 0:
        await asyncio.sleep(supplier.latency_ms / 1000)
    if supplier.mode in ("unavailable", "timeout"):
        raise unavailable({"providerId": supplier.provider_id, "supplierMode": supplier.mode})
    if supplier.mode == "rate_limited":
        raise rate_limited(supplier.retry_after, {"providerId": supplier.provider_id})


def create_public_app(store: Store, tokens: Sequence[str]) -> FastAPI:
    """Build the ASGI app that serves the contract under ``/v1``."""
    app = FastAPI(
        title="Travel Provider Mock (public contract)",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    install_error_handlers(app, contract=True)
    router = APIRouter(prefix="/v1")

    async def run(request: Request, operation: Operation, action: Action) -> Response:
        """Authenticate, apply at most one queued fault around ``action``, and answer."""
        caller = authenticate(request.headers.get("authorization"), tokens)
        if caller is None:
            raise unauthorized()
        fault: FaultRecord | None = await run_in_threadpool(store.pop_fault, operation)
        if fault is not None:
            logger.info(
                "fault applied request_id=%s operation=%s kind=%s",
                request_id_of(request),
                operation,
                fault.kind,
            )
            if fault.kind == "error_503":
                raise unavailable()
            if fault.kind == "error_429":
                raise rate_limited(fault.retry_after)
            if fault.kind == "delay":
                await asyncio.sleep(fault.delay_ms / 1000)
        try:
            response = await action(caller)
        except ApiError as exc:
            if fault is None or fault.kind not in ("stall_after_commit", "garbage_after_commit"):
                raise
            response = error_response(request, exc, contract=True)
        if fault is not None and fault.kind == "stall_after_commit":
            # The operation is already committed; only the answer is late.
            await asyncio.sleep(fault.delay_ms / 1000)
        elif fault is not None and fault.kind == "garbage_after_commit":
            return Response(content=GARBAGE_BODY, status_code=500, media_type="text/html")
        return response

    @router.post("/offers/search")
    async def search_offers(request: Request) -> Response:
        async def action(_caller: str) -> Response:
            body = await read_json_body(request, SearchBody)
            try:
                queried = await run_in_threadpool(
                    store.suppliers_for_search, body.category, body.provider_id
                )
            except UnknownSupplierError as exc:
                raise bad_request(
                    "Unknown providerId.", {"errors": [{"path": "providerId"}]}
                ) from exc
            # Suppliers are queried side by side, so the search waits for the slowest one.
            slowest = max((s.latency_ms for s in queried if s.mode in ("ok", "timeout")), default=0)
            if slowest > 0:
                await asyncio.sleep(slowest / 1000)
            succeeded = [s for s in queried if s.mode == "ok"]
            warnings = tuple(_warning(s) for s in queried if s.mode != "ok")
            if warnings and not succeeded:
                details = {"warnings": [w.model_dump() for w in warnings]}
                if len(queried) == 1 and queried[0].mode == "rate_limited":
                    raise rate_limited(queried[0].retry_after, details)
                raise unavailable(details)
            offers, searched_at = await run_in_threadpool(
                partial(
                    store.search_offers,
                    category=body.category,
                    destination=body.destination,
                    origin=body.origin,
                    starts_on=body.starts_on,
                    ends_on=body.ends_on,
                    travelers=body.travelers,
                    provider_ids=[s.provider_id for s in succeeded],
                )
            )
            return json_response(
                SearchResponse(
                    offers=tuple(Offer.from_record(offer) for offer in offers),
                    partial=bool(warnings),
                    warnings=warnings,
                    searched_at=format_instant(searched_at),
                )
            )

        return await run(request, "searchOffers", action)

    @router.get("/offers/{offer_id}")
    async def get_offer(request: Request, offer_id: str) -> Response:
        async def action(_caller: str) -> Response:
            supplier = await run_in_threadpool(store.supplier_of_offer, offer_id)
            if supplier is not None:
                await _apply_supplier_mode(supplier)
            offer = await run_in_threadpool(store.get_offer, offer_id)
            if offer is None:
                raise not_found()
            return json_response(Offer.from_record(offer))

        return await run(request, "getOffer", action)

    @router.post("/bookings")
    async def create_booking(request: Request) -> Response:
        async def action(caller: str) -> Response:
            keys = request.headers.getlist("idempotency-key")
            if len(keys) != 1 or not 1 <= len(keys[0]) <= 128:
                raise bad_request(
                    "Idempotency-Key header is required (1 to 128 characters).",
                    {"errors": [{"path": "Idempotency-Key"}]},
                )
            body = await read_json_body(request, CreateBookingBody)
            supplier = await run_in_threadpool(store.supplier_of_offer, body.offer_id)
            if supplier is not None:
                await _apply_supplier_mode(supplier)
            try:
                booking, created = await run_in_threadpool(
                    store.create_booking, caller, keys[0], body.to_request()
                )
            except BookingRejectedError as exc:
                raise conflict(exc.code) from exc
            except OfferNotFoundError as exc:
                raise not_found() from exc
            logger.info(
                "booking %s id=%s status=%s",
                "accepted" if created else "replayed",
                booking.id,
                booking.status,
            )
            return json_response(Booking.from_record(booking), 201 if created else 200)

        return await run(request, "createBooking", action)

    # Registered before /bookings/{booking_id}. The ``path`` converter lets a caller look up
    # a clientReference that contains "/" (servers hand the route an already decoded path).
    @router.get("/bookings/by-reference/{client_reference:path}")
    async def get_booking_by_reference(request: Request, client_reference: str) -> Response:
        async def action(caller: str) -> Response:
            booking = await run_in_threadpool(
                store.get_booking_by_reference, caller, client_reference
            )
            if booking is None:
                raise not_found()
            return json_response(Booking.from_record(booking))

        return await run(request, "getBookingByReference", action)

    @router.get("/bookings/{booking_id}")
    async def get_booking(request: Request, booking_id: str) -> Response:
        async def action(caller: str) -> Response:
            booking = await run_in_threadpool(store.get_booking, caller, booking_id)
            if booking is None:
                raise not_found()
            return json_response(Booking.from_record(booking))

        return await run(request, "getBooking", action)

    @app.get("/healthz")
    async def healthz() -> Response:
        await run_in_threadpool(store.ping)
        return json_response(HealthView())

    app.include_router(router)
    return app
