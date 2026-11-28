"""The control API: test and demo hooks that are NOT part of the provider contract.

Served on its own port, without authentication. The application under test never calls it.
Handlers are plain ``def`` functions, so FastAPI runs each one in the worker threadpool and
the blocking SQLite work never runs on the event loop.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.responses import Response

from provider_mock.errors import ApiError, install_error_handlers, json_response
from provider_mock.models import (
    BookingOutcomeBody,
    BookingView,
    ClearedView,
    FaultBody,
    FaultsQueuedView,
    FaultView,
    HealthView,
    Offer,
    OfferPatchBody,
    OutcomeView,
    ResolveBody,
    StateView,
    SupplierModeBody,
    SupplierView,
)
from provider_mock.store import (
    BookingNotFoundError,
    InvalidTransitionError,
    OfferNotFoundError,
    Store,
    UnknownSupplierError,
)


def _missing(what: str) -> ApiError:
    return ApiError(404, "NOT_FOUND", f"No such {what}.")


def create_control_app(store: Store) -> FastAPI:
    """Build the ASGI app that serves ``/control`` (never mounted on the public port)."""
    app = FastAPI(
        title="Travel Provider Mock (control API, not part of the contract)",
        docs_url="/control/docs",
        redoc_url=None,
        openapi_url="/control/openapi.json",
    )
    install_error_handlers(app, contract=False)

    def state_response() -> Response:
        return json_response(StateView.from_snapshot(store.snapshot()))

    @app.post("/control/reset", response_model=StateView)
    def reset() -> Response:
        store.reset()
        return state_response()

    @app.get("/control/state", response_model=StateView)
    def state() -> Response:
        return state_response()

    @app.put("/control/suppliers/{provider_id}", response_model=SupplierView)
    def set_supplier(provider_id: str, body: SupplierModeBody) -> Response:
        try:
            supplier = store.set_supplier_mode(
                provider_id, body.mode, latency_ms=body.latency_ms, retry_after=body.retry_after
            )
        except UnknownSupplierError as exc:
            raise _missing("supplier") from exc
        return json_response(SupplierView.from_record(supplier))

    @app.patch("/control/offers/{offer_id}", response_model=Offer)
    def patch_offer(offer_id: str, body: OfferPatchBody) -> Response:
        try:
            offer = store.patch_offer(
                offer_id,
                price_cents=body.price_cents(),
                available=body.available,
                valid_for_seconds=body.valid_for_seconds,
            )
        except OfferNotFoundError as exc:
            raise _missing("offer") from exc
        return json_response(Offer.from_record(offer))

    @app.post("/control/faults", response_model=FaultsQueuedView, status_code=201)
    def add_fault(body: FaultBody) -> Response:
        store.add_fault(
            body.operation,
            body.kind,
            count=body.count,
            delay_ms=body.delay_ms,
            retry_after=body.retry_after,
        )
        queued = tuple(FaultView.from_record(fault) for fault in store.list_faults())
        return json_response(FaultsQueuedView(faults=queued), 201)

    @app.delete("/control/faults", response_model=ClearedView)
    def clear_faults() -> Response:
        return json_response(ClearedView(cleared=store.clear_faults()))

    @app.put("/control/booking-outcome", response_model=OutcomeView)
    def set_booking_outcome(body: BookingOutcomeBody) -> Response:
        return json_response(OutcomeView.from_policy(store.set_outcome(body.to_policy())))

    @app.post("/control/bookings/{booking_id}/resolve", response_model=BookingView)
    def resolve_booking(booking_id: str, body: ResolveBody) -> Response:
        try:
            booking = store.resolve_booking(
                booking_id,
                body.status,
                failure_code=body.failure_code,
                failure_message=body.failure_message,
            )
        except BookingNotFoundError as exc:
            raise _missing("booking") from exc
        except InvalidTransitionError as exc:
            raise ApiError(
                409,
                "INVALID_TRANSITION",
                f"Booking is already {exc.current}; only a pending booking can be resolved.",
            ) from exc
        return json_response(BookingView.from_record(booking))

    @app.get("/healthz", response_model=HealthView)
    def healthz() -> Response:
        store.ping()
        return json_response(HealthView())

    return app
