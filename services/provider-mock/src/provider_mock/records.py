"""Plain records exchanged between the store and the HTTP layers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Category = Literal["transport", "accommodation", "activity"]
SupplierMode = Literal["ok", "unavailable", "timeout", "rate_limited"]
BookingStatus = Literal["pending", "confirmed", "failed"]
TerminalStatus = Literal["confirmed", "failed"]
Operation = Literal[
    "searchOffers", "getOffer", "createBooking", "getBookingByReference", "getBooking"
]
FaultKind = Literal["error_503", "error_429", "delay", "stall_after_commit", "garbage_after_commit"]
RejectionCode = Literal[
    "OFFER_CHANGED", "OFFER_UNAVAILABLE", "IDEMPOTENCY_CONFLICT", "REFERENCE_CONFLICT"
]

DEFAULT_FAILURE_CODE = "SUPPLIER_REJECTED"
DEFAULT_FAILURE_MESSAGE = "The supplier declined the simulated booking."


@dataclass(frozen=True, slots=True)
class SupplierRecord:
    provider_id: str
    name: str
    categories: tuple[str, ...]
    mode: SupplierMode
    latency_ms: int
    retry_after: int


@dataclass(frozen=True, slots=True)
class OfferRecord:
    id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None
    starts_at: str
    ends_at: str
    travelers: int
    price_cents: int
    revision_no: int
    available: bool
    valid_until_ms: int
    restrictions: tuple[str, ...]

    @property
    def revision(self) -> str:
        """Opaque quote version, e.g. ``quote-hotel-001-v3`` for ``offer-hotel-001``."""
        return f"quote-{self.id.removeprefix('offer-')}-v{self.revision_no}"


@dataclass(frozen=True, slots=True)
class BookingRecord:
    id: str
    caller: str
    client_reference: str
    idempotency_key: str
    request_json: str
    offer_id: str
    offer_snapshot_json: str
    status: BookingStatus
    failure_code: str | None
    failure_message: str | None
    created_at_ms: int
    updated_at_ms: int
    resolve_at_ms: int | None
    resolve_to: TerminalStatus | None


@dataclass(frozen=True, slots=True)
class BookingRequest:
    """A validated createBooking body plus its canonical (order-independent) JSON form."""

    client_reference: str
    offer_id: str
    expected_revision: str
    expected_price_cents: int
    canonical_json: str


@dataclass(frozen=True, slots=True)
class FaultRecord:
    id: int
    operation: Operation
    kind: FaultKind
    remaining: int
    delay_ms: int
    retry_after: int


@dataclass(frozen=True, slots=True)
class OutcomePolicy:
    mode: BookingStatus = "confirmed"
    resolve_to: TerminalStatus | None = None
    resolve_after_ms: int | None = None
    failure_code: str = DEFAULT_FAILURE_CODE
    failure_message: str = DEFAULT_FAILURE_MESSAGE


@dataclass(frozen=True, slots=True)
class StateSnapshot:
    now_ms: int
    suppliers: tuple[SupplierRecord, ...]
    faults: tuple[FaultRecord, ...]
    outcome: OutcomePolicy
    bookings: tuple[BookingRecord, ...]
    offer_count: int
    idempotency_count: int
