"""Pydantic models: the contract's wire shapes and the control API bodies.

Request models mirror the JSON Schemas in ``docs/assignment/openAPI.json`` by hand (the
service does not read that file at runtime); the test suite checks every response against
the unmodified contract and fuzzes the requests with Schemathesis.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from datetime import date
from typing import Annotated, Any, Final, Literal, Self, cast

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    ValidationError,
    model_serializer,
    model_validator,
)
from pydantic.alias_generators import to_camel

from provider_mock.money import CURRENCY, amount_to_cents, cents_to_amount, is_amount
from provider_mock.records import (
    DEFAULT_FAILURE_CODE,
    DEFAULT_FAILURE_MESSAGE,
    BookingRecord,
    BookingRequest,
    BookingStatus,
    Category,
    FaultKind,
    FaultRecord,
    OfferRecord,
    Operation,
    OutcomePolicy,
    StateSnapshot,
    SupplierMode,
    SupplierRecord,
    TerminalStatus,
)
from provider_mock.timeutil import format_instant

ErrorCode = Literal[
    "BAD_REQUEST",
    "UNAUTHORIZED",
    "NOT_FOUND",
    "OFFER_CHANGED",
    "OFFER_UNAVAILABLE",
    "IDEMPOTENCY_CONFLICT",
    "REFERENCE_CONFLICT",
    "RATE_LIMITED",
    "PROVIDER_UNAVAILABLE",
]
WarningCode = Literal["PROVIDER_UNAVAILABLE", "PROVIDER_TIMEOUT", "RATE_LIMITED"]

_DATE_RE: Final = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
# Control-only bound so a patched price always fits SQLite's 64-bit integers.
_MAX_CONTROL_PRICE_CENTS: Final = 10**14


# --------------------------------------------------------------------------- contract wire


class _Wire(BaseModel):
    """camelCase on the wire, snake_case in Python; absent optional fields are omitted."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        extra="forbid",
        frozen=True,
    )

    @model_serializer(mode="wrap")
    def _omit_absent(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        # The contract never uses null: optional properties (origin, failure, details) are
        # left out instead, also when a contract object is embedded in a control response.
        serialized: dict[str, Any] = handler(self)
        return {key: value for key, value in serialized.items() if value is not None}


class Money(_Wire):
    amount: str
    currency: Literal["USD"] = CURRENCY

    @classmethod
    def from_cents(cls, cents: int) -> Money:
        return cls(amount=cents_to_amount(cents))


class Offer(_Wire):
    id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None = None
    starts_at: str
    ends_at: str
    travelers: int
    price: Money
    revision: str
    available: bool
    valid_until: str
    restrictions: tuple[str, ...] = ()

    @classmethod
    def from_record(cls, record: OfferRecord) -> Offer:
        return cls(
            id=record.id,
            provider_id=record.provider_id,
            category=record.category,
            title=record.title,
            description=record.description,
            destination=record.destination,
            origin=record.origin,
            starts_at=record.starts_at,
            ends_at=record.ends_at,
            travelers=record.travelers,
            price=Money.from_cents(record.price_cents),
            revision=record.revision,
            available=record.available,
            valid_until=format_instant(record.valid_until_ms),
            restrictions=record.restrictions,
        )


class SupplierWarning(_Wire):
    provider_id: str
    code: WarningCode
    message: str


class SearchResponse(_Wire):
    offers: tuple[Offer, ...]
    partial: bool
    warnings: tuple[SupplierWarning, ...]
    searched_at: str


class BookingFailure(_Wire):
    code: str
    message: str


class Booking(_Wire):
    id: str
    client_reference: str
    offer: Offer
    status: BookingStatus
    created_at: str
    updated_at: str
    failure: BookingFailure | None = None

    @classmethod
    def from_record(cls, record: BookingRecord) -> Booking:
        failure: BookingFailure | None = None
        if record.status == "failed":
            failure = BookingFailure(
                code=record.failure_code or DEFAULT_FAILURE_CODE,
                message=record.failure_message or DEFAULT_FAILURE_MESSAGE,
            )
        return cls(
            id=record.id,
            client_reference=record.client_reference,
            offer=Offer.model_validate_json(record.offer_snapshot_json),
            status=record.status,
            created_at=format_instant(record.created_at_ms),
            updated_at=format_instant(record.updated_at_ms),
            failure=failure,
        )


class ErrorBody(_Wire):
    code: ErrorCode
    message: str
    request_id: str
    details: dict[str, Any] | None = None


# ------------------------------------------------------------------- contract request bodies


def _integral_float_to_int(value: object) -> object:
    """JSON Schema ``integer`` accepts 2.0; strict Pydantic ints would not."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _parse_date(value: object) -> date:
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        raise ValueError("must be a calendar date formatted YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("must be a real calendar date formatted YYYY-MM-DD") from exc


def _check_amount(value: str) -> str:
    if not is_amount(value):
        raise ValueError("must be a decimal string with exactly two fractional digits")
    return value


class _RequestBody(BaseModel):
    """Strict, closed objects; ``null`` is never a valid value in the contract's requests."""

    model_config = ConfigDict(alias_generator=to_camel, extra="forbid", strict=True, frozen=True)

    @model_validator(mode="before")
    @classmethod
    def _reject_nulls(cls, data: object) -> object:
        if isinstance(data, Mapping):
            for key, value in cast("Mapping[object, object]", data).items():
                if value is None:
                    raise ValueError(f"{key}: null is not allowed")
        return cast("object", data)


class MoneyBody(_RequestBody):
    amount: Annotated[str, AfterValidator(_check_amount)]
    currency: Literal["USD"]


class SearchBody(_RequestBody):
    category: Category
    destination: str = Field(min_length=1, max_length=200)
    origin: str | None = Field(default=None, min_length=1, max_length=200)
    starts_on: Annotated[date, BeforeValidator(_parse_date)]
    ends_on: Annotated[date, BeforeValidator(_parse_date)]
    travelers: Annotated[int, BeforeValidator(_integral_float_to_int)] = Field(ge=1, le=20)
    provider_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _check_semantics(self) -> Self:
        if self.category == "transport" and self.origin is None:
            raise ValueError("origin is required for transport searches")
        if self.starts_on > self.ends_on:
            raise ValueError("startsOn must be on or before endsOn")
        return self


class CreateBookingBody(_RequestBody):
    client_reference: str = Field(min_length=1, max_length=128)
    offer_id: str = Field(min_length=1, max_length=128)
    expected_offer_revision: str = Field(min_length=1)
    expected_price: MoneyBody

    def to_request(self) -> BookingRequest:
        """The semantic request: a canonical JSON form that ignores property order."""
        canonical = json.dumps(
            {
                "clientReference": self.client_reference,
                "offerId": self.offer_id,
                "expectedOfferRevision": self.expected_offer_revision,
                "expectedPrice": {
                    "amount": self.expected_price.amount,
                    "currency": self.expected_price.currency,
                },
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        return BookingRequest(
            client_reference=self.client_reference,
            offer_id=self.offer_id,
            expected_revision=self.expected_offer_revision,
            expected_price_cents=amount_to_cents(self.expected_price.amount),
            canonical_json=canonical,
        )


def validation_details(exc: ValidationError) -> dict[str, Any]:
    """Machine-readable context for a 400, without echoing the submitted values."""
    errors = exc.errors(include_url=False, include_input=False, include_context=False)
    return {
        "errors": [
            {"path": ".".join(str(part) for part in error["loc"]), "message": error["msg"]}
            for error in errors
        ]
    }


# ------------------------------------------------------------------------------ control API


class _ControlBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class SupplierModeBody(_ControlBody):
    mode: SupplierMode
    latency_ms: int = Field(default=0, ge=0, le=600_000)
    retry_after: int = Field(default=1, ge=1, le=86_400)


class OfferPatchBody(_ControlBody):
    price: Annotated[str, AfterValidator(_check_amount)] | None = None
    available: bool | None = None
    valid_for_seconds: int | None = Field(default=None, ge=-315_360_000, le=315_360_000)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.price is None and self.available is None and self.valid_for_seconds is None:
            raise ValueError("provide at least one of price, available, valid_for_seconds")
        if self.price is not None and amount_to_cents(self.price) > _MAX_CONTROL_PRICE_CENTS:
            raise ValueError("price is too large")
        return self

    def price_cents(self) -> int | None:
        return None if self.price is None else amount_to_cents(self.price)


class FaultBody(_ControlBody):
    operation: Operation
    kind: FaultKind
    count: int = Field(default=1, ge=1, le=1000)
    delay_ms: int = Field(default=0, ge=0, le=600_000)
    retry_after: int = Field(default=1, ge=1, le=86_400)


class BookingOutcomeBody(_ControlBody):
    mode: BookingStatus
    resolve_to: TerminalStatus | None = None
    resolve_after_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    failure_code: str = Field(default=DEFAULT_FAILURE_CODE, min_length=1)
    failure_message: str = Field(default=DEFAULT_FAILURE_MESSAGE, min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.mode == "pending" and self.resolve_after_ms is not None and not self.resolve_to:
            raise ValueError("resolve_after_ms needs resolve_to")
        return self

    def to_policy(self) -> OutcomePolicy:
        pending = self.mode == "pending"
        return OutcomePolicy(
            mode=self.mode,
            resolve_to=self.resolve_to if pending else None,
            resolve_after_ms=self.resolve_after_ms if pending else None,
            failure_code=self.failure_code,
            failure_message=self.failure_message,
        )


class ResolveBody(_ControlBody):
    status: TerminalStatus
    failure_code: str = Field(default=DEFAULT_FAILURE_CODE, min_length=1)
    failure_message: str = Field(default=DEFAULT_FAILURE_MESSAGE, min_length=1)


class _ControlView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SupplierView(_ControlView):
    provider_id: str
    name: str
    categories: tuple[str, ...]
    mode: SupplierMode
    latency_ms: int
    retry_after: int

    @classmethod
    def from_record(cls, record: SupplierRecord) -> SupplierView:
        return cls(
            provider_id=record.provider_id,
            name=record.name,
            categories=record.categories,
            mode=record.mode,
            latency_ms=record.latency_ms,
            retry_after=record.retry_after,
        )


class FaultView(_ControlView):
    id: int
    operation: Operation
    kind: FaultKind
    remaining: int
    delay_ms: int
    retry_after: int

    @classmethod
    def from_record(cls, record: FaultRecord) -> FaultView:
        return cls(
            id=record.id,
            operation=record.operation,
            kind=record.kind,
            remaining=record.remaining,
            delay_ms=record.delay_ms,
            retry_after=record.retry_after,
        )


class OutcomeView(_ControlView):
    mode: BookingStatus
    resolve_to: TerminalStatus | None
    resolve_after_ms: int | None
    failure_code: str
    failure_message: str

    @classmethod
    def from_policy(cls, policy: OutcomePolicy) -> OutcomeView:
        return cls(
            mode=policy.mode,
            resolve_to=policy.resolve_to,
            resolve_after_ms=policy.resolve_after_ms,
            failure_code=policy.failure_code,
            failure_message=policy.failure_message,
        )


class BookingView(_ControlView):
    """A booking as the control API shows it: owner and request metadata plus the contract body."""

    caller: str
    idempotency_key: str
    request: dict[str, Any]
    resolve_at: str | None
    resolve_to: TerminalStatus | None
    booking: Booking

    @classmethod
    def from_record(cls, record: BookingRecord) -> BookingView:
        pending = record.status == "pending"
        return cls(
            caller=record.caller,
            idempotency_key=record.idempotency_key,
            request=json.loads(record.request_json),
            resolve_at=(
                format_instant(record.resolve_at_ms)
                if pending and record.resolve_at_ms is not None
                else None
            ),
            resolve_to=record.resolve_to if pending else None,
            booking=Booking.from_record(record),
        )


class CountsView(_ControlView):
    offers: int
    bookings: int
    idempotency_records: int
    faults: int


class StateView(_ControlView):
    now: str
    suppliers: tuple[SupplierView, ...]
    faults: tuple[FaultView, ...]
    booking_outcome: OutcomeView
    counts: CountsView
    bookings: tuple[BookingView, ...]

    @classmethod
    def from_snapshot(cls, snapshot: StateSnapshot) -> StateView:
        return cls(
            now=format_instant(snapshot.now_ms),
            suppliers=tuple(SupplierView.from_record(s) for s in snapshot.suppliers),
            faults=tuple(FaultView.from_record(f) for f in snapshot.faults),
            booking_outcome=OutcomeView.from_policy(snapshot.outcome),
            counts=CountsView(
                offers=snapshot.offer_count,
                bookings=len(snapshot.bookings),
                idempotency_records=snapshot.idempotency_count,
                faults=sum(fault.remaining for fault in snapshot.faults),
            ),
            bookings=tuple(BookingView.from_record(b) for b in snapshot.bookings),
        )


class FaultsQueuedView(_ControlView):
    faults: tuple[FaultView, ...]


class ClearedView(_ControlView):
    cleared: int


class HealthView(_ControlView):
    status: Literal["ok"] = "ok"


class ControlErrorBody(_ControlView):
    """Error shape of the control API (not part of the contract)."""

    code: str
    message: str
    request_id: str
    details: dict[str, Any] | None = None
