"""Trip, participant and itinerary commands.

Concurrency model (PRD US-06). Every change to a trip runs in one transaction that first locks
the trip row, so changes to the same trip are applied one after another. The trip carries a
change sequence (`seq`), and each part (details, participant list, item order, each item) records
the sequence at which it last changed. A command states the sequence its author was looking at
(`base_seq`); if the part it touches changed after that, the command is refused with an
EDIT_CONFLICT that lists what changed and who changed it. Nothing is ever overwritten silently,
and unrelated edits (for example two people adding different options) do not conflict.
"""

import uuid
from dataclasses import dataclass
from datetime import date

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from travel_core import views
from travel_core.authz import Action, authorize
from travel_core.clock import utcnow
from travel_core.errors import Conflict, EditConflict, NotFound, ValidationFailed
from travel_core.models import BOOKING_ACTIVE, BookingIntent, ItineraryItem, Trip, TripChange, TripMember, User
from travel_core.money import format_money
from travel_core.provider.types import Offer
from travel_core.runtime import Runtime
from travel_core.schemas import (
    ItemOut,
    QuoteOut,
    TermChange,
    TripCreate,
    TripSummary,
    TripUpdate,
    TripView,
)

# --- Building blocks -------------------------------------------------------------------------


async def lock_trip(session: AsyncSession, trip_id: uuid.UUID) -> Trip:
    """Lock the trip row for the rest of the transaction; serializes all changes to one trip."""
    trip = await session.scalar(select(Trip).where(Trip.id == trip_id).with_for_update())
    if trip is None:
        raise NotFound("Trip not found.")
    return trip


async def changes_since(session: AsyncSession, trip_id: uuid.UUID, base_seq: int) -> list[dict[str, object]]:
    rows = (
        await session.execute(
            select(TripChange, User.display_name)
            .join(User, User.id == TripChange.actor_id)
            .where(TripChange.trip_id == trip_id, TripChange.seq > base_seq)
            .order_by(TripChange.seq)
            .limit(20)
        )
    ).all()
    return [
        {
            "seq": change.seq,
            "by": name,
            "kind": change.kind,
            "summary": change.summary,
            "at": change.created_at.isoformat(),
        }
        for change, name in rows
    ]


async def require_fresh(session: AsyncSession, trip: Trip, *, base_seq: int, part_seq: int, what: str) -> None:
    """Refuse a command whose author had not seen the latest change to the part it touches."""
    if base_seq > trip.seq:
        raise ValidationFailed("base_seq is ahead of the trip; reload the trip and try again.")
    if base_seq < part_seq:
        changes = await changes_since(session, trip.id, base_seq)
        raise EditConflict(
            f"Your change was not saved: {what} changed after you loaded the trip. "
            "Review the latest version and apply your change again.",
            details={"your_base_seq": base_seq, "current_seq": trip.seq, "changes": changes},
        )


def next_seq(trip: Trip) -> int:
    trip.seq += 1
    trip.updated_at = utcnow()
    return trip.seq


def log_change(
    session: AsyncSession, trip: Trip, actor_id: uuid.UUID, kind: str, summary: str, entity_id: uuid.UUID | None = None
) -> None:
    session.add(
        TripChange(trip_id=trip.id, seq=trip.seq, actor_id=actor_id, kind=kind, entity_id=entity_id, summary=summary)
    )


async def active_item(session: AsyncSession, trip_id: uuid.UUID, item_id: uuid.UUID) -> ItineraryItem:
    item = await session.get(ItineraryItem, item_id)
    if item is None or item.trip_id != trip_id:
        raise NotFound("Itinerary item not found.")
    return item


async def live_booking(session: AsyncSession, item_id: uuid.UUID) -> BookingIntent | None:
    return await session.scalar(
        select(BookingIntent).where(BookingIntent.item_id == item_id, BookingIntent.status.in_(BOOKING_ACTIVE))
    )


async def latest_booking(session: AsyncSession, item_id: uuid.UUID) -> BookingIntent | None:
    return await session.scalar(
        select(BookingIntent).where(BookingIntent.item_id == item_id).order_by(BookingIntent.created_at.desc()).limit(1)
    )


# --- Trips -----------------------------------------------------------------------------------


async def create_trip(rt: Runtime, user_id: uuid.UUID, data: TripCreate) -> TripSummary:
    async with rt.sessions() as session, session.begin():
        trip = Trip(
            name=data.name,
            destinations=_clean_destinations(data.destinations),
            starts_on=data.starts_on,
            ends_on=data.ends_on,
            travelers=data.travelers,
            budget_cents=data.budget,
            seq=1,
            details_seq=1,
            order_seq=1,
            members_seq=1,
            created_by=user_id,
        )
        session.add(trip)
        await session.flush()
        # The trip and its organizer membership are saved together or not at all.
        session.add(TripMember(trip_id=trip.id, user_id=user_id, role="organizer", added_by=user_id))
        log_change(session, trip, user_id, "trip_created", f"Created the trip “{trip.name}”.")
        summary = views.trip_summary(trip, "organizer")
    return summary


async def list_trips(rt: Runtime, user_id: uuid.UUID) -> list[TripSummary]:
    async with rt.sessions() as session:
        rows = (
            await session.execute(
                select(Trip, TripMember.role)
                .join(TripMember, TripMember.trip_id == Trip.id)
                .where(TripMember.user_id == user_id)
                .order_by(Trip.starts_on, Trip.created_at)
            )
        ).all()
        return [views.trip_summary(trip, role) for trip, role in rows]


async def get_trip(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID) -> TripView:
    async with rt.sessions() as session, session.begin():
        # One snapshot for the whole read, so totals always match the listed items.
        await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        role = await authorize(session, user_id, trip_id, Action.VIEW)
        return await views.load_trip_view(session, trip_id, role)


def _clean_destinations(values: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for value in values:
        key = value.casefold()
        if key not in seen:
            seen.add(key)
            cleaned.append(value)
    return cleaned


async def update_trip(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, data: TripUpdate) -> int:
    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, user_id, trip_id, Action.EDIT)
        await require_fresh(session, trip, base_seq=data.base_seq, part_seq=trip.details_seq, what="the trip details")

        changed: list[str] = []
        starts_on: date = data.starts_on or trip.starts_on
        ends_on: date = data.ends_on or trip.ends_on
        if ends_on < starts_on:
            raise ValidationFailed(
                "The trip cannot end before it starts.",
                details={"fields": [{"field": "ends_on", "problem": "must not be before starts_on"}]},
            )
        if data.name is not None and data.name != trip.name:
            trip.name = data.name
            changed.append("name")
        if data.destinations is not None:
            destinations = _clean_destinations(data.destinations)
            if destinations != list(trip.destinations):
                trip.destinations = destinations
                changed.append("destinations")
        if starts_on != trip.starts_on or ends_on != trip.ends_on:
            trip.starts_on, trip.ends_on = starts_on, ends_on
            changed.append("dates")
        if data.travelers is not None and data.travelers != trip.travelers:
            trip.travelers = data.travelers
            changed.append("travelers")
        if data.budget is not None and data.budget != trip.budget_cents:
            trip.budget_cents = data.budget
            changed.append(f"budget to {format_money(data.budget)} USD")
        if not changed:
            return trip.seq
        trip.details_seq = next_seq(trip)
        log_change(session, trip, user_id, "trip_updated", "Changed " + ", ".join(changed) + ".")
        seq = trip.seq
    await rt.notify_trip(trip_id, "trip")
    return seq


# --- Participants ----------------------------------------------------------------------------


async def set_member(
    rt: Runtime, actor_id: uuid.UUID, trip_id: uuid.UUID, target_user_id: uuid.UUID, role: str, base_seq: int
) -> int:
    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, actor_id, trip_id, Action.MANAGE)
        await require_fresh(session, trip, base_seq=base_seq, part_seq=trip.members_seq, what="the participant list")
        target = await session.get(User, target_user_id)
        if target is None:
            raise NotFound("User not found.")
        member = await session.get(TripMember, (trip_id, target_user_id))
        if member is not None and member.role == "organizer" and role != "organizer":
            await _ensure_other_organizer(session, trip_id, target_user_id)
        if member is None:
            session.add(TripMember(trip_id=trip_id, user_id=target_user_id, role=role, added_by=actor_id))
            summary = f"Added {target.display_name} as {role}."
        elif member.role == role:
            return trip.seq
        else:
            summary = f"Changed {target.display_name} from {member.role} to {role}."
            member.role = role
        trip.members_seq = next_seq(trip)
        log_change(session, trip, actor_id, "member_set", summary, target_user_id)
        seq = trip.seq
    await rt.notify_trip(trip_id, "members")
    return seq


async def remove_member(
    rt: Runtime, actor_id: uuid.UUID, trip_id: uuid.UUID, target_user_id: uuid.UUID, base_seq: int
) -> int:
    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, actor_id, trip_id, Action.MANAGE)
        await require_fresh(session, trip, base_seq=base_seq, part_seq=trip.members_seq, what="the participant list")
        member = await session.get(TripMember, (trip_id, target_user_id))
        if member is None:
            raise NotFound("That user is not a participant of this trip.")
        if member.role == "organizer":
            await _ensure_other_organizer(session, trip_id, target_user_id)
        target = await session.get(User, target_user_id)
        await session.delete(member)
        trip.members_seq = next_seq(trip)
        log_change(
            session, trip, actor_id, "member_removed", f"Removed {target.display_name if target else 'a participant'}."
        )
        seq = trip.seq
    await rt.notify_trip(trip_id, "members")
    return seq


async def _ensure_other_organizer(session: AsyncSession, trip_id: uuid.UUID, user_id: uuid.UUID) -> None:
    others = await session.scalar(
        select(func.count())
        .select_from(TripMember)
        .where(TripMember.trip_id == trip_id, TripMember.role == "organizer", TripMember.user_id != user_id)
    )
    if not others:
        raise Conflict("A trip must keep at least one organizer.", code="LAST_ORGANIZER")


# --- Itinerary -------------------------------------------------------------------------------


def _apply_offer(item: ItineraryItem, offer: Offer) -> None:
    item.offer_id = offer.id
    item.provider_id = offer.provider_id
    item.category = offer.category
    item.title = offer.title
    item.description = offer.description
    item.destination = offer.destination
    item.origin = offer.origin
    item.starts_at = offer.starts_at
    item.ends_at = offer.ends_at
    item.starts_at_raw = offer.starts_at_raw
    item.ends_at_raw = offer.ends_at_raw
    item.travelers = offer.travelers
    item.price_cents = offer.price_cents
    item.revision = offer.revision
    item.available = offer.available
    item.valid_until = offer.valid_until
    item.restrictions = list(offer.restrictions)
    item.fetched_at = utcnow()


@dataclass(frozen=True)
class ItemResult:
    seq: int
    item: ItemOut


async def add_item(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, offer_id: str) -> ItemResult:
    """Add a provider offer to the itinerary.

    The client sends only the offer id. Terms and price are fetched from the provider by the
    server, so a client can neither invent a price nor add stale cached terms.
    """
    async with rt.sessions() as session:
        await authorize(session, user_id, trip_id, Action.EDIT)
    # No transaction is open while we talk to the provider.
    offer = await rt.provider.get_offer(offer_id)

    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, user_id, trip_id, Action.EDIT)  # re-checked under the lock
        duplicate = await session.scalar(
            select(ItineraryItem.id).where(
                ItineraryItem.trip_id == trip_id,
                ItineraryItem.offer_id == offer.id,
                ItineraryItem.removed_at.is_(None),
            )
        )
        if duplicate is not None:
            raise Conflict("This option is already in the itinerary.", code="ALREADY_IN_ITINERARY")
        position = await session.scalar(
            select(func.coalesce(func.max(ItineraryItem.position), 0) + 1).where(
                ItineraryItem.trip_id == trip_id, ItineraryItem.removed_at.is_(None)
            )
        )
        seq = next_seq(trip)
        trip.order_seq = seq
        item = ItineraryItem(id=uuid.uuid4(), trip_id=trip_id, position=position or 1, changed_seq=seq, added_by=user_id)
        _apply_offer(item, offer)
        session.add(item)
        log_change(
            session,
            trip,
            user_id,
            "item_added",
            f"Added “{offer.title}” ({format_money(offer.price_cents)} USD).",
            item.id,
        )
        result = ItemResult(seq=seq, item=views.item_out(item, None, utcnow()))
    await rt.notify_trip(trip_id, "itinerary")
    return result


async def remove_item(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, item_id: uuid.UUID, base_seq: int) -> int:
    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, user_id, trip_id, Action.EDIT)
        item = await active_item(session, trip_id, item_id)
        if item.removed_at is not None:
            changes = await changes_since(session, trip_id, base_seq)
            raise EditConflict(
                "Your change was not saved: this option was already removed by someone else.",
                details={"your_base_seq": base_seq, "current_seq": trip.seq, "changes": changes},
            )
        await require_fresh(session, trip, base_seq=base_seq, part_seq=item.changed_seq, what=f"“{item.title}”")
        booking = await live_booking(session, item_id)
        if booking is not None:
            # Cancellation is out of scope, so an option with a live or confirmed booking stays in
            # the plan; otherwise the itinerary and budget would stop matching reality.
            raise Conflict(
                f"“{item.title}” has a booking that is {booking.status}; it cannot be removed. "
                "Cancellation is not supported, and unresolved bookings must be resolved first.",
                code="ITEM_HAS_BOOKING",
                details={"booking_id": str(booking.id), "booking_status": booking.status},
            )
        seq = next_seq(trip)
        trip.order_seq = seq
        item.removed_at = utcnow()
        item.removed_by = user_id
        item.changed_seq = seq
        log_change(session, trip, user_id, "item_removed", f"Removed “{item.title}”.", item.id)
    await rt.notify_trip(trip_id, "itinerary")
    return seq


async def reorder_items(
    rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, item_ids: list[uuid.UUID], base_seq: int
) -> int:
    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, user_id, trip_id, Action.EDIT)
        await require_fresh(session, trip, base_seq=base_seq, part_seq=trip.order_seq, what="the itinerary order")
        current = (
            await session.scalars(
                select(ItineraryItem.id).where(ItineraryItem.trip_id == trip_id, ItineraryItem.removed_at.is_(None))
            )
        ).all()
        if len(set(item_ids)) != len(item_ids) or set(item_ids) != set(current):
            raise ValidationFailed(
                "The new order must list every itinerary option exactly once.",
                details={"expected_count": len(current), "received_count": len(item_ids)},
            )
        seq = next_seq(trip)
        trip.order_seq = seq
        for position, item_id in enumerate(item_ids, start=1):
            await session.execute(update(ItineraryItem).where(ItineraryItem.id == item_id).values(position=position))
        log_change(session, trip, user_id, "items_reordered", "Rearranged the itinerary.")
    await rt.notify_trip(trip_id, "itinerary")
    return seq


_TERM_LABELS = {
    "price": "Price",
    "available": "Availability",
    "starts_at": "Start",
    "ends_at": "End",
    "travelers": "Travelers",
}


def _terms(item: ItineraryItem) -> dict[str, str]:
    return {
        "price": f"{format_money(item.price_cents)} USD",
        "available": "available" if item.available else "unavailable",
        "starts_at": item.starts_at_raw,
        "ends_at": item.ends_at_raw,
        "travelers": str(item.travelers),
    }


async def refresh_item(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, item_id: uuid.UUID) -> QuoteOut:
    """Fetch current terms from the provider and store them on the itinerary item (PRD US-07).

    This is the "review" step before booking. `changed` compares price, availability, schedule and
    party size: a quote that was merely re-issued with a new revision and deadline is not a
    change the user must re-confirm.
    """
    async with rt.sessions() as session:
        await authorize(session, user_id, trip_id, Action.EDIT)
        item = await active_item(session, trip_id, item_id)
        if item.removed_at is not None:
            raise NotFound("Itinerary item not found.")
        offer_id = item.offer_id
    offer = await rt.provider.get_offer(offer_id)

    async with rt.sessions() as session, session.begin():
        trip = await lock_trip(session, trip_id)
        await authorize(session, user_id, trip_id, Action.EDIT)
        item = await active_item(session, trip_id, item_id)
        if item.removed_at is not None:
            raise EditConflict("This option was removed while you were reviewing it.", details={"current_seq": trip.seq})
        booking = await live_booking(session, item_id)
        if booking is not None:
            raise Conflict(
                f"“{item.title}” already has a booking that is {booking.status}.",
                code="ITEM_HAS_BOOKING",
                details={"booking_id": str(booking.id), "booking_status": booking.status},
            )
        before = _terms(item)
        previous_revision = item.revision
        _apply_offer(item, offer)
        after = _terms(item)
        changes = [
            TermChange(field=_TERM_LABELS[key], before=before[key], after=after[key])
            for key in before
            if before[key] != after[key]
        ]
        if changes or previous_revision != item.revision:
            seq = next_seq(trip)
            item.changed_seq = seq
            if changes:
                described = "; ".join(f"{c.field}: {c.before} → {c.after}" for c in changes)
                log_change(session, trip, user_id, "item_refreshed", f"Updated “{item.title}” ({described}).", item.id)
        now = utcnow()
        bookable, reason = True, None
        if not item.available:
            bookable, reason = False, "The provider reports this option as unavailable."
        elif item.valid_until <= now:
            bookable, reason = False, "The provider's quote is already expired; refresh again."
        result = QuoteOut(
            item=views.item_out(item, await latest_booking(session, item_id), now),
            seq=trip.seq,
            changed=bool(changes),
            changes=changes,
            bookable=bookable,
            reason=reason,
            checked_at=now,
        )
    if changes or previous_revision != offer.revision:
        await rt.notify_trip(trip_id, "itinerary")
    return result
