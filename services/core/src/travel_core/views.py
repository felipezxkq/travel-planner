"""Read models: assemble what the API returns from stored rows. Pure presentation, no writes."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from travel_core import planning
from travel_core.clock import utcnow
from travel_core.errors import NotFound
from travel_core.models import (
    BOOKING_ACTIVE,
    BookingEvent,
    BookingIntent,
    Document,
    ItineraryItem,
    Trip,
    TripMember,
    User,
)
from travel_core.money import format_money
from travel_core.schemas import (
    BookingBrief,
    BookingDetail,
    BookingEventOut,
    BookingOut,
    BudgetLineOut,
    BudgetOut,
    DocumentOut,
    FindingOut,
    ItemOut,
    MemberOut,
    TripSummary,
    TripView,
    UserOut,
)


def user_out(user: User) -> UserOut:
    return UserOut(id=user.id, handle=user.handle, display_name=user.display_name)


def trip_summary(trip: Trip, role: str) -> TripSummary:
    return TripSummary(
        id=trip.id,
        name=trip.name,
        destinations=list(trip.destinations),
        starts_on=trip.starts_on,
        ends_on=trip.ends_on,
        travelers=trip.travelers,
        budget=trip.budget_cents,
        role=role,  # type: ignore[arg-type]
        seq=trip.seq,
    )


def trip_facts(trip: Trip) -> planning.TripFacts:
    return planning.TripFacts(
        destinations=tuple(trip.destinations),
        starts_on=trip.starts_on,
        ends_on=trip.ends_on,
        travelers=trip.travelers,
        budget_cents=trip.budget_cents,
    )


def item_facts(item: ItineraryItem, booking: BookingIntent | None) -> planning.ItemFacts:
    return planning.ItemFacts(
        id=str(item.id),
        category=item.category,
        title=item.title,
        destination=item.destination,
        origin=item.origin,
        starts_at=item.starts_at,
        ends_at=item.ends_at,
        starts_at_raw=item.starts_at_raw,
        ends_at_raw=item.ends_at_raw,
        travelers=item.travelers,
        price_cents=item.price_cents,
        available=item.available,
        valid_until=item.valid_until,
        booking_status=booking.status if booking else None,
        booking_price_cents=booking.accepted_price_cents if booking else None,
    )


def item_out(item: ItineraryItem, booking: BookingIntent | None, now: datetime) -> ItemOut:
    live = booking is not None and booking.status in BOOKING_ACTIVE
    if live and booking is not None:
        price_kind = "confirmed" if booking.status == "confirmed" else "pending"
        price = booking.accepted_price_cents
    else:
        price_kind, price = "estimate", item.price_cents
    return ItemOut(
        id=item.id,
        position=item.position,
        offer_id=item.offer_id,
        provider_id=item.provider_id,
        category=item.category,  # type: ignore[arg-type]
        title=item.title,
        description=item.description,
        destination=item.destination,
        origin=item.origin,
        starts_at=item.starts_at_raw,
        ends_at=item.ends_at_raw,
        travelers=item.travelers,
        price=price,
        price_kind=price_kind,  # type: ignore[arg-type]
        revision=item.revision,
        available=item.available,
        valid_until=item.valid_until,
        price_expired=(not live) and item.valid_until <= now,
        restrictions=list(item.restrictions),
        fetched_at=item.fetched_at,
        changed_seq=item.changed_seq,
        booking=BookingBrief(id=booking.id, status=booking.status, accepted_price=booking.accepted_price_cents)
        if booking
        else None,
    )


_REJECTED_TEXT: dict[str, tuple[str, str, list[str]]] = {
    "OFFER_CHANGED": (
        "Not booked: the price or terms changed",
        "The provider's price, terms or quote validity changed before it accepted the request, so it refused it. "
        "No booking exists and nothing was charged.",
        ["Review the current terms and confirm again to request a new booking."],
    ),
    "OFFER_UNAVAILABLE": (
        "Not booked: no longer available",
        "The provider refused the request because the option is no longer available. No booking exists.",
        ["Choose a different option.", "Refresh this option later in case it becomes available again."],
    ),
    "NOT_FOUND": (
        "Not booked: the option no longer exists",
        "The provider no longer knows this offer. No booking exists.",
        ["Search again and choose a different option."],
    ),
    "QUOTE_EXPIRED": (
        "Not booked: the quote expired before the provider accepted it",
        "The provider was unavailable or rate limited until the reviewed quote expired. It confirmed each time "
        "that nothing was created, so no booking exists.",
        ["Review the current terms and confirm again."],
    ),
    "EXPIRED_UNACCEPTED": (
        "Not booked: no booking was found after the quote expired",
        "An earlier attempt got no clear answer. The quote has since expired and the provider has no booking for "
        "this request, so it can no longer be accepted. No booking exists.",
        ["Review the current terms and confirm again."],
    ),
}


def describe_booking(intent: BookingIntent) -> tuple[str, str, str, list[str]]:
    """Returns (outcome, headline, explanation, next steps) for a booking intent (PRD US-08)."""
    price = f"{format_money(intent.accepted_price_cents)} USD"
    match intent.status:
        case "submitting":
            return (
                "pending",
                "Pending: sending your request to the provider",
                f"Your confirmation of {price} is saved and is being sent. Nothing is booked yet.",
                [
                    "Wait: this updates automatically.",
                    "You can leave this page; the request continues in the background.",
                ],
            )
        case "pending":
            return (
                "pending",
                "Pending: the provider accepted the request and is processing it",
                f"The provider holds this request at {price} but has not confirmed or failed it yet.",
                ["Wait for the provider's outcome; this updates automatically."],
            )
        case "confirmed":
            return (
                "confirmed",
                "Confirmed",
                f"Booked at {price}. This price is fixed and does not change if the provider's price changes later.",
                [],
            )
        case "failed":
            reason = intent.status_message or "no reason given"
            return (
                "failed",
                "Failed: the provider could not complete the booking",
                f"The provider accepted the request but the booking then failed ({reason}). No booking exists.",
                ["Review the current terms and request a new booking.", "Or choose a different option."],
            )
        case "rejected":
            headline, explanation, steps = _REJECTED_TEXT.get(
                intent.status_code or "",
                (
                    "Not booked: the provider refused the request",
                    f"The provider refused the request ({intent.status_message or intent.status_code}). No booking exists.",
                    ["Review the current terms and try again.", "Or choose a different option."],
                ),
            )
            return ("failed", headline, explanation, steps)
        case "unknown":
            return (
                "unknown",
                "Unknown: the provider gave no clear answer",
                "The request may or may not have been accepted. This is not a failure. The application keeps checking "
                "with the provider using the same request identity, so it cannot create a duplicate booking.",
                [
                    "Wait: reconciliation runs automatically.",
                    "Use “Check now” to reconcile immediately.",
                    "Do not book this option another way until this is resolved.",
                ],
            )
        case _:
            return (
                "unknown",
                "Unknown: waiting for an operator",
                "The outcome is unresolved and cannot be reconciled automatically "
                f"({intent.status_message or 'see the booking history'}). It is treated as possibly booked.",
                [
                    "Contact the operator with this booking's reference.",
                    "Do not book this option another way meanwhile.",
                ],
            )


def booking_out(intent: BookingIntent, item_title: str, requested_by: User) -> BookingOut:
    outcome, headline, explanation, steps = describe_booking(intent)
    return BookingOut(
        id=intent.id,
        trip_id=intent.trip_id,
        item_id=intent.item_id,
        item_title=item_title,
        status=intent.status,  # type: ignore[arg-type]
        outcome=outcome,  # type: ignore[arg-type]
        headline=headline,
        explanation=explanation,
        next_steps=steps,
        status_code=intent.status_code,
        status_message=intent.status_message,
        accepted_price=intent.accepted_price_cents,
        accepted_revision=intent.accepted_revision,
        accepted_valid_until=intent.accepted_valid_until,
        accepted_offer=intent.accepted_offer,
        client_reference=intent.client_reference,
        provider_booking_id=intent.provider_booking_id,
        requested_by=user_out(requested_by),
        attempts=intent.attempts,
        created_at=intent.created_at,
        updated_at=intent.updated_at,
        resolved_at=intent.resolved_at,
    )


_DOC_HEADLINE = {
    "queued": "Waiting to be generated",
    "running": "Being generated",
    "ready": "Ready to download",
    "failed": "Generation failed; it can be retried",
    "missing": "The stored file is missing or damaged; regenerate it",
}


def document_out(doc: Document, requested_by: User, trip_seq: int) -> DocumentOut:
    return DocumentOut(
        id=doc.id,
        trip_id=doc.trip_id,
        status=doc.status,  # type: ignore[arg-type]
        headline=_DOC_HEADLINE[doc.status],
        trip_seq=doc.trip_seq,
        snapshot_at=doc.snapshot_at,
        sha256=doc.sha256,
        size_bytes=doc.size_bytes,
        error=doc.error,
        attempts=doc.attempts,
        requested_by=user_out(requested_by),
        created_at=doc.created_at,
        ready_at=doc.ready_at,
        is_current=doc.trip_seq == trip_seq,
    )


def latest_booking_per_item(intents: list[BookingIntent]) -> dict[uuid.UUID, BookingIntent]:
    """The most recent intent for each item (older ones are history)."""
    latest: dict[uuid.UUID, BookingIntent] = {}
    for intent in sorted(intents, key=lambda i: i.created_at):
        latest[intent.item_id] = intent
    return latest


async def load_trip_view(session: AsyncSession, trip_id: uuid.UUID, role: str) -> TripView:
    """One consistent picture of the trip. Call inside a single transaction."""
    trip = await session.get(Trip, trip_id)
    if trip is None:
        raise NotFound("Trip not found.")
    now = utcnow()

    users = {u.id: u for u in (await session.scalars(select(User))).all()}
    members = (
        await session.scalars(select(TripMember).where(TripMember.trip_id == trip_id).order_by(TripMember.created_at))
    ).all()
    items = (
        await session.scalars(
            select(ItineraryItem)
            .where(ItineraryItem.trip_id == trip_id, ItineraryItem.removed_at.is_(None))
            .order_by(ItineraryItem.position, ItineraryItem.created_at)
        )
    ).all()
    all_items = {
        i.id: i for i in (await session.scalars(select(ItineraryItem).where(ItineraryItem.trip_id == trip_id))).all()
    }
    intents = list(
        (
            await session.scalars(
                select(BookingIntent).where(BookingIntent.trip_id == trip_id).order_by(BookingIntent.created_at.desc())
            )
        ).all()
    )
    documents = (
        await session.scalars(
            select(Document).where(Document.trip_id == trip_id).order_by(Document.created_at.desc()).limit(50)
        )
    ).all()

    latest = latest_booking_per_item(intents)
    facts = [item_facts(i, latest.get(i.id)) for i in items]
    findings = planning.analyze_itinerary(trip_facts(trip), facts, now)
    budget = planning.compute_budget(trip_facts(trip), facts, now)

    summary = trip_summary(trip, role)
    return TripView(
        **summary.model_dump(),
        members=[MemberOut(user=user_out(users[m.user_id]), role=m.role) for m in members],  # type: ignore[arg-type]
        items=[item_out(i, latest.get(i.id), now) for i in items],
        findings=[
            FindingOut(code=f.code, severity=f.severity, message=f.message, item_ids=[uuid.UUID(x) for x in f.item_ids])  # type: ignore[arg-type]
            for f in findings
        ],
        costs=BudgetOut(
            lines=[
                BudgetLineOut(
                    item_id=uuid.UUID(line.item_id),
                    title=line.title,
                    category=line.category,  # type: ignore[arg-type]
                    amount=line.amount_cents,
                    kind=line.kind,  # type: ignore[arg-type]
                    note=line.note,
                )
                for line in budget.lines
            ],
            confirmed=budget.confirmed_cents,
            pending=budget.pending_cents,
            estimated=budget.estimated_cents,
            total=budget.total_cents,
            budget=budget.budget_cents,
            remaining=budget.remaining_cents,
            over_budget=budget.over_budget,
        ),
        bookings=[booking_out(b, all_items[b.item_id].title, users[b.requested_by]) for b in intents],
        documents=[document_out(d, users[d.requested_by], trip.seq) for d in documents],
        rules=list(planning.SIMPLIFIED_RULES),
        as_of=now,
    )


async def load_booking_detail(session: AsyncSession, intent: BookingIntent) -> BookingDetail:
    item = await session.get(ItineraryItem, intent.item_id)
    user = await session.get(User, intent.requested_by)
    assert item is not None and user is not None
    events = (
        await session.scalars(select(BookingEvent).where(BookingEvent.intent_id == intent.id).order_by(BookingEvent.id))
    ).all()
    base = booking_out(intent, item.title, user)
    return BookingDetail(
        **base.model_dump(),
        events=[
            BookingEventOut(
                at=e.at,
                kind=e.kind,
                from_status=e.from_status,
                to_status=e.to_status,
                attempt=e.attempt,
                http_status=e.http_status,
                provider_request_id=e.provider_request_id,
                correlation_id=e.correlation_id,
                detail=e.detail,
            )
            for e in events
        ],
    )
