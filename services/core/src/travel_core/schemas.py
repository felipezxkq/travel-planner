"""Request and response models of the application API (the frontend/backend contract).

Money fields use `Cents`: integer cents in Python, the two-decimal string on the wire.
"""

import uuid
from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from travel_core.money import Cents, MoneyIn, SignedCents

Role = Literal["organizer", "editor", "viewer"]
Category = Literal["transport", "accommodation", "activity"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Identity --------------------------------------------------------------------------------


class UserOut(BaseModel):
    id: uuid.UUID
    handle: str
    display_name: str


class SessionIn(_In):
    handle: ShortText


class SessionOut(BaseModel):
    user: UserOut


class AssistantTokenOut(BaseModel):
    token: str
    expires_in: int
    audience: Literal["mcp"] = "mcp"


# --- Trips -----------------------------------------------------------------------------------


class TripCreate(_In):
    name: ShortText
    destinations: Annotated[list[ShortText], Field(min_length=1, max_length=10)]
    starts_on: date
    ends_on: date
    travelers: Annotated[int, Field(ge=1, le=20)]
    budget: MoneyIn

    @model_validator(mode="after")
    def _dates(self) -> "TripCreate":
        if self.ends_on < self.starts_on:
            raise ValueError("ends_on must not be before starts_on")
        return self


class TripUpdate(_In):
    """Partial update of trip details. `base_seq` is the trip sequence the editor was looking at."""

    base_seq: int
    name: ShortText | None = None
    destinations: Annotated[list[ShortText], Field(min_length=1, max_length=10)] | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    travelers: Annotated[int, Field(ge=1, le=20)] | None = None
    budget: MoneyIn | None = None


class MemberIn(_In):
    role: Role
    base_seq: int


class MemberOut(BaseModel):
    user: UserOut
    role: Role


class TripSummary(BaseModel):
    id: uuid.UUID
    name: str
    destinations: list[str]
    starts_on: date
    ends_on: date
    travelers: int
    budget: Cents
    currency: Literal["USD"] = "USD"
    role: Role
    seq: int


class BookingBrief(BaseModel):
    id: uuid.UUID
    status: str
    accepted_price: Cents


class ItemOut(BaseModel):
    id: uuid.UUID
    position: int
    offer_id: str
    provider_id: str
    category: Category
    title: str
    description: str
    destination: str
    origin: str | None
    starts_at: str = Field(description="Start instant with the provider's destination-local offset")
    ends_at: str
    travelers: int
    price: Cents
    currency: Literal["USD"] = "USD"
    price_kind: Literal["estimate", "pending", "confirmed"] = Field(
        description="estimate = last quote, not guaranteed; pending = booking requested; confirmed = booked price"
    )
    revision: str
    available: bool
    valid_until: datetime
    price_expired: bool
    restrictions: list[str]
    fetched_at: datetime = Field(description="When these terms were last retrieved from the provider")
    changed_seq: int
    booking: BookingBrief | None


class FindingOut(BaseModel):
    code: str
    severity: Literal["info", "warning", "problem"]
    message: str
    item_ids: list[uuid.UUID]


class BudgetLineOut(BaseModel):
    item_id: uuid.UUID
    title: str
    category: Category
    amount: Cents
    kind: Literal["confirmed", "pending", "estimate"]
    note: str


class BudgetOut(BaseModel):
    currency: Literal["USD"] = "USD"
    lines: list[BudgetLineOut]
    confirmed: Cents
    pending: Cents
    estimated: Cents
    total: Cents
    budget: Cents
    remaining: SignedCents
    over_budget: bool


class BookingOut(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    item_id: uuid.UUID
    item_title: str
    status: Literal["submitting", "pending", "confirmed", "failed", "rejected", "unknown", "needs_attention"]
    outcome: Literal["pending", "confirmed", "failed", "unknown"] = Field(
        description="PRD view: pending | confirmed | failed (request refused or booking failed) | unknown"
    )
    headline: str
    explanation: str
    next_steps: list[str]
    status_code: str | None
    status_message: str | None
    accepted_price: Cents
    currency: Literal["USD"] = "USD"
    accepted_revision: str
    accepted_valid_until: datetime
    accepted_offer: dict[str, object]
    client_reference: str
    provider_booking_id: str | None
    requested_by: UserOut
    attempts: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None


class BookingEventOut(BaseModel):
    at: datetime
    kind: str
    from_status: str | None
    to_status: str | None
    attempt: int | None
    http_status: int | None
    provider_request_id: str | None
    correlation_id: str | None
    detail: str | None


class BookingDetail(BookingOut):
    events: list[BookingEventOut]


class DocumentOut(BaseModel):
    id: uuid.UUID
    trip_id: uuid.UUID
    status: Literal["queued", "running", "ready", "failed", "missing"]
    headline: str
    trip_seq: int = Field(description="Trip change sequence the document represents")
    snapshot_at: datetime = Field(description="Point in time the document represents")
    sha256: str | None
    size_bytes: int | None
    error: str | None
    attempts: int
    requested_by: UserOut
    created_at: datetime
    ready_at: datetime | None
    is_current: bool = Field(description="False when the trip changed after this document's snapshot")


class TripView(TripSummary):
    """Everything a participant needs to render the trip. This is what clients refetch after a change hint."""

    members: list[MemberOut]
    items: list[ItemOut]
    findings: list[FindingOut]
    costs: BudgetOut
    bookings: list[BookingOut]
    documents: list[DocumentOut]
    rules: list[str]
    as_of: datetime


class Saved(BaseModel):
    """Acknowledgement that a change was saved, with the new trip sequence."""

    saved: Literal[True] = True
    seq: int


# --- Itinerary -------------------------------------------------------------------------------


class AddItemIn(_In):
    offer_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]


class ItemSaved(Saved):
    item: ItemOut


class ReorderIn(_In):
    base_seq: int
    item_ids: Annotated[list[uuid.UUID], Field(min_length=1)]


class TermChange(BaseModel):
    field: str
    before: str
    after: str


class QuoteOut(BaseModel):
    """Current provider terms for an itinerary item, compared with what the itinerary held before."""

    item: ItemOut
    seq: int
    changed: bool = Field(description="True when price, availability, schedule or party size changed")
    changes: list[TermChange]
    bookable: bool
    reason: str | None
    checked_at: datetime


# --- Search ----------------------------------------------------------------------------------


class SearchIn(_In):
    category: Category
    destination: ShortText
    origin: ShortText | None = None
    starts_on: date | None = None
    ends_on: date | None = None
    travelers: Annotated[int, Field(ge=1, le=20)] | None = None
    provider_id: Annotated[str, StringConstraints(min_length=1, max_length=128)] | None = None
    max_price: MoneyIn | None = None
    text: Annotated[str, StringConstraints(max_length=200)] | None = None
    fresh: bool = Field(default=False, description="Ask the provider again instead of reusing a recent result")

    @model_validator(mode="after")
    def _check(self) -> "SearchIn":
        if self.category == "transport" and not self.origin:
            raise ValueError("origin is required when searching transport")
        if self.starts_on and self.ends_on and self.ends_on < self.starts_on:
            raise ValueError("ends_on must not be before starts_on")
        return self


class OfferOut(BaseModel):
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
    price: Cents
    currency: Literal["USD"] = "USD"
    price_kind: Literal["estimate"] = "estimate"
    revision: str
    available: bool
    valid_until: datetime
    price_expired: bool
    restrictions: list[str]
    fits_budget: bool | None = Field(description="Whether adding it keeps the trip within budget; null if unknown")
    in_itinerary: bool


class SupplierWarningOut(BaseModel):
    provider_id: str
    code: str
    message: str


class SearchOut(BaseModel):
    status: Literal["complete", "partial", "empty", "failed"]
    message: str
    offers: list[OfferOut]
    warnings: list[SupplierWarningOut]
    searched_at: datetime | None = Field(description="Provider search time")
    from_cache: bool
    age_seconds: int | None = Field(description="How old these results are")
    retry_after_seconds: int | None = None
    failure_code: str | None = None
    total_before_filters: int = 0


# --- Bookings and documents ------------------------------------------------------------------


class BookingIn(_In):
    """Explicit confirmation of the terms the user reviewed."""

    item_id: uuid.UUID
    expected_revision: Annotated[str, StringConstraints(min_length=1)]
    expected_price: MoneyIn
    request_key: Annotated[str, StringConstraints(min_length=8, max_length=128)] | None = None
