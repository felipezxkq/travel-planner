"""Database schema (SQLAlchemy 2 declarative).

Status columns are text with CHECK constraints rather than native enums so that adding a value is
an ordinary, reviewable migration.
"""

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

ROLES = ("organizer", "editor", "viewer")
CATEGORIES = ("transport", "accommodation", "activity")

# Booking intent statuses (local view; "unknown" is this application's uncertainty, not a provider outcome).
BOOKING_SUBMITTING = "submitting"  # intent saved, not yet acknowledged by the provider
BOOKING_PENDING = "pending"  # provider accepted it; outcome pending at the provider
BOOKING_CONFIRMED = "confirmed"
BOOKING_FAILED = "failed"  # provider accepted the request and the booking then failed
BOOKING_REJECTED = "rejected"  # the request was refused; no booking exists
BOOKING_UNKNOWN = "unknown"  # an attempt may have been delivered; outcome not yet reconciled
BOOKING_NEEDS_ATTENTION = "needs_attention"  # unresolved and blocked on an operator (for example bad credentials)
BOOKING_STATUSES = (
    BOOKING_SUBMITTING,
    BOOKING_PENDING,
    BOOKING_CONFIRMED,
    BOOKING_FAILED,
    BOOKING_REJECTED,
    BOOKING_UNKNOWN,
    BOOKING_NEEDS_ATTENTION,
)
BOOKING_TERMINAL = (BOOKING_CONFIRMED, BOOKING_FAILED, BOOKING_REJECTED)
BOOKING_OPEN = (BOOKING_SUBMITTING, BOOKING_PENDING, BOOKING_UNKNOWN, BOOKING_NEEDS_ATTENTION)
# An item with one of these cannot be removed or booked again.
BOOKING_ACTIVE = (*BOOKING_OPEN, BOOKING_CONFIRMED)

DOC_QUEUED = "queued"
DOC_RUNNING = "running"
DOC_READY = "ready"
DOC_FAILED = "failed"
DOC_MISSING = "missing"  # was ready, but the stored file is absent or does not match its reference
DOC_STATUSES = (DOC_QUEUED, DOC_RUNNING, DOC_READY, DOC_FAILED, DOC_MISSING)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class User(Base):
    __tablename__ = "users"

    id: Mapped[uuid.UUID] = _uuid_pk()
    handle: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class Trip(Base):
    __tablename__ = "trips"
    __table_args__ = (
        CheckConstraint("ends_on >= starts_on", name="ck_trips_dates"),
        CheckConstraint("travelers BETWEEN 1 AND 20", name="ck_trips_travelers"),
        CheckConstraint("budget_cents >= 0", name="ck_trips_budget"),
        CheckConstraint("cardinality(destinations) >= 1", name="ck_trips_destinations"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    destinations: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date] = mapped_column(Date, nullable=False)
    travelers: Mapped[int] = mapped_column(Integer, nullable=False)
    budget_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Change sequence for the whole trip, and the sequence at which each part last changed.
    # A command based on an older sequence than the part it touches is an edit conflict.
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    details_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    order_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    members_seq: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class TripMember(Base):
    __tablename__ = "trip_members"
    __table_args__ = (CheckConstraint(_in("role", ROLES), name="ck_trip_members_role"),)

    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    added_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class ItineraryItem(Base):
    """A selected option: a snapshot of provider offer terms as of `fetched_at` (an estimate, not a booking)."""

    __tablename__ = "itinerary_items"
    __table_args__ = (
        CheckConstraint(_in("category", CATEGORIES), name="ck_items_category"),
        CheckConstraint("price_cents >= 0", name="ck_items_price"),
        CheckConstraint("ends_at > starts_at", name="ck_items_times"),
        Index("ix_items_trip_active", "trip_id", "position", postgresql_where=text("removed_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    offer_id: Mapped[str] = mapped_column(Text, nullable=False)
    provider_id: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    destination: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str | None] = mapped_column(Text)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # timestamptz normalizes to UTC; keep the provider's original strings for destination-local display.
    starts_at_raw: Mapped[str] = mapped_column(Text, nullable=False)
    ends_at_raw: Mapped[str] = mapped_column(Text, nullable=False)
    travelers: Mapped[int] = mapped_column(Integer, nullable=False)
    price_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    revision: Mapped[str] = mapped_column(Text, nullable=False)
    available: Mapped[bool] = mapped_column(Boolean, nullable=False)
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    restrictions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    changed_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    added_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    created_at: Mapped[datetime] = _created_at()
    # Soft removal: history (and any past booking) keeps a row to point at.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class TripChange(Base):
    """Append-only log of saved edits; used to explain edit conflicts and for audit."""

    __tablename__ = "trip_changes"
    __table_args__ = (Index("ix_trip_changes_trip_seq", "trip_id", "seq"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id"), nullable=False)
    seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = _created_at()


class BookingIntent(Base):
    """One user-confirmed intent to book one itinerary item. The row is also the unit of background work."""

    __tablename__ = "booking_intents"
    __table_args__ = (
        CheckConstraint(_in("status", BOOKING_STATUSES), name="ck_booking_status"),
        UniqueConstraint("client_reference", name="uq_booking_client_reference"),
        UniqueConstraint("idempotency_key", name="uq_booking_idempotency_key"),
        UniqueConstraint("request_key", name="uq_booking_request_key"),
        # At most one live or confirmed booking per item: blocks double booking at the database level.
        Index(
            "uq_booking_active_per_item",
            "item_id",
            unique=True,
            postgresql_where=text(_in("status", BOOKING_ACTIVE)),
        ),
        Index(
            "ix_booking_due",
            "next_attempt_at",
            postgresql_where=text(_in("status", BOOKING_OPEN)),
        ),
        Index("ix_booking_trip", "trip_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id"), nullable=False)
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("itinerary_items.id"), nullable=False)
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    # Client-supplied key so a repeated click or retried request returns the same intent.
    request_key: Mapped[str | None] = mapped_column(Text)
    # Sent to the provider. Generated once, persisted before the first call, reused on every retry.
    client_reference: Mapped[str] = mapped_column(Text, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    request_body: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    provider_caller: Mapped[str] = mapped_column(Text, nullable=False)
    # Terms the user reviewed and accepted (immutable).
    accepted_offer: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    accepted_price_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    accepted_revision: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    status: Mapped[str] = mapped_column(Text, nullable=False, default=BOOKING_SUBMITTING)
    status_code: Mapped[str | None] = mapped_column(Text)
    status_message: Mapped[str | None] = mapped_column(Text)
    provider_booking_id: Mapped[str | None] = mapped_column(Text)
    provider_booking: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    # True once any attempt ended without a definitive answer; from then on a "not created"
    # response to a later attempt no longer proves that no booking exists.
    maybe_delivered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Set when an attempt is claimed, cleared when its result is recorded. Found set on a new
    # claim, it means a previous attempt was interrupted mid-flight.
    inflight: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookingEvent(Base):
    """Append-only history of what happened to a booking intent, for users and for diagnosis."""

    __tablename__ = "booking_events"
    __table_args__ = (Index("ix_booking_events_intent", "intent_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    intent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("booking_intents.id"), nullable=False)
    at: Mapped[datetime] = _created_at()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    from_status: Mapped[str | None] = mapped_column(Text)
    to_status: Mapped[str | None] = mapped_column(Text)
    attempt: Mapped[int | None] = mapped_column(Integer)
    http_status: Mapped[int | None] = mapped_column(Integer)
    provider_request_id: Mapped[str | None] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(Text)
    detail: Mapped[str | None] = mapped_column(Text)


class Document(Base):
    """A trip document: an immutable snapshot plus the state of the job that renders it to a file."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(_in("status", DOC_STATUSES), name="ck_documents_status"),
        # Repeated requests for identical trip content reuse the same document.
        Index(
            "uq_documents_live_content",
            "trip_id",
            "content_key",
            unique=True,
            postgresql_where=text(_in("status", (DOC_QUEUED, DOC_RUNNING, DOC_READY))),
        ),
        Index(
            "ix_documents_due",
            "next_attempt_at",
            postgresql_where=text(_in("status", (DOC_QUEUED, DOC_RUNNING))),
        ),
        Index("ix_documents_trip", "trip_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    trip_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("trips.id"), nullable=False)
    requested_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"), nullable=False)
    trip_seq: Mapped[int] = mapped_column(BigInteger, nullable=False)
    snapshot_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    content_key: Mapped[str] = mapped_column(Text, nullable=False)

    status: Mapped[str] = mapped_column(Text, nullable=False, default=DOC_QUEUED)
    error: Mapped[str | None] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(Text)
    sha256: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)

    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
