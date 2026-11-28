"""Wire models mirroring docs/assignment/openAPI.json, validated at runtime.

Hand-written rather than generated so the strictness is explicit; `tests/test_provider_contract.py`
checks them against the unmodified contract (examples must parse, our requests must validate).
`extra="forbid"` matches the contract's `additionalProperties: false`.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from travel_core.money import MONEY_PATTERN, format_money, parse_money
from travel_core.provider.types import Offer, ProviderBooking, SearchQuery, SearchResult, SupplierWarning


def _aware_datetime(value: str) -> str:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("date-time must include a timezone offset")
    return value


DateTimeStr = Annotated[str, AfterValidator(_aware_datetime)]
NonEmpty = Annotated[str, StringConstraints(min_length=1)]
Id = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Category = Literal["transport", "accommodation", "activity"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class WireMoney(_Strict):
    amount: Annotated[str, StringConstraints(pattern=MONEY_PATTERN)]
    currency: Literal["USD"]


class WireOffer(_Strict):
    id: Id
    providerId: Id
    category: Category
    title: NonEmpty
    description: NonEmpty
    destination: NonEmpty
    origin: NonEmpty | None = None
    startsAt: DateTimeStr
    endsAt: DateTimeStr
    travelers: Annotated[int, Field(ge=1, le=20)]
    price: WireMoney
    revision: NonEmpty
    available: bool
    validUntil: DateTimeStr
    restrictions: list[str] | None = None

    def to_domain(self) -> Offer:
        return Offer(
            id=self.id,
            provider_id=self.providerId,
            category=self.category,
            title=self.title,
            description=self.description,
            destination=self.destination,
            origin=self.origin,
            starts_at=datetime.fromisoformat(self.startsAt),
            ends_at=datetime.fromisoformat(self.endsAt),
            starts_at_raw=self.startsAt,
            ends_at_raw=self.endsAt,
            travelers=self.travelers,
            price_cents=parse_money(self.price.amount),
            revision=self.revision,
            available=self.available,
            valid_until=datetime.fromisoformat(self.validUntil),
            restrictions=tuple(self.restrictions or ()),
        )


class WireSupplierWarning(_Strict):
    providerId: NonEmpty
    code: Literal["PROVIDER_UNAVAILABLE", "PROVIDER_TIMEOUT", "RATE_LIMITED"]
    message: NonEmpty


class WireSearchResponse(_Strict):
    offers: list[WireOffer]
    partial: bool
    warnings: list[WireSupplierWarning]
    searchedAt: DateTimeStr

    def to_domain(self) -> SearchResult:
        return SearchResult(
            offers=tuple(o.to_domain() for o in self.offers),
            partial=self.partial,
            warnings=tuple(SupplierWarning(w.providerId, w.code, w.message) for w in self.warnings),
            searched_at=datetime.fromisoformat(self.searchedAt),
        )


class WireBookingFailure(_Strict):
    code: NonEmpty
    message: NonEmpty


class WireBooking(_Strict):
    id: Id
    clientReference: Id
    offer: WireOffer
    status: Literal["pending", "confirmed", "failed"]
    createdAt: DateTimeStr
    updatedAt: DateTimeStr
    failure: WireBookingFailure | None = None

    def to_domain(self, raw: dict[str, Any]) -> ProviderBooking:
        return ProviderBooking(
            id=self.id,
            client_reference=self.clientReference,
            offer=self.offer.to_domain(),
            status=self.status,
            created_at=datetime.fromisoformat(self.createdAt),
            updated_at=datetime.fromisoformat(self.updatedAt),
            failure_code=self.failure.code if self.failure else None,
            failure_message=self.failure.message if self.failure else None,
            raw=raw,
        )


class WireError(BaseModel):
    # Lenient on purpose only for `details` (the contract allows arbitrary context there).
    model_config = ConfigDict(extra="forbid")

    code: Literal[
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
    message: NonEmpty
    requestId: NonEmpty
    details: dict[str, Any] | None = None


def search_request_body(query: SearchQuery) -> dict[str, Any]:
    body: dict[str, Any] = {
        "category": query.category,
        "destination": query.destination,
        "startsOn": query.starts_on,
        "endsOn": query.ends_on,
        "travelers": query.travelers,
    }
    if query.origin is not None:
        body["origin"] = query.origin
    if query.provider_id is not None:
        body["providerId"] = query.provider_id
    return body


def create_booking_body(*, client_reference: str, offer_id: str, revision: str, price_cents: int) -> dict[str, Any]:
    """The exact body for POST /bookings. Built once per intent and persisted, then replayed verbatim."""
    return {
        "clientReference": client_reference,
        "offerId": offer_id,
        "expectedOfferRevision": revision,
        "expectedPrice": {"amount": format_money(price_cents), "currency": "USD"},
    }
