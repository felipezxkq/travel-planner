"""Booking protocol (PRD US-07 and US-08).

Life of a booking intent:

1. Review. The editor refreshes the item (`trips.refresh_item`), which stores the provider's
   current terms on the itinerary item and reports what changed.
2. Confirm. `request_booking` is the explicit user action. In ONE transaction it checks that the
   terms the user confirmed are still the stored terms, and saves the intent together with the
   identifiers and the exact request body that will be sent to the provider. Nothing has been
   sent yet; the API answers 202.
3. Submit. A worker claims the row (lease + fencing token), commits, and only then calls the
   provider. The result is recorded in a second transaction through a guarded transition.

Because the identifiers and body are persisted before the first call and reused verbatim, every
retry is the same request to the provider: it either returns the existing booking or creates
exactly one (contract: idempotent replay). A crash between "sent" and "recorded" is found by the
next claim and treated as an uncertain attempt.

Uncertainty rule. A timeout, a broken connection, a cancellation or an unreadable response is
`unknown`, never `failed`. Once any attempt was uncertain (`maybe_delivered`), a later answer that
would normally mean "nothing was created" (409 rejection, 429, 503, 401) no longer proves it. An
uncertain intent is closed as "not booked" only when BOTH hold:
  (a) the provider has no booking under our reference (lookup by clientReference gives 404), and
  (b) the accepted quote's `validUntil` passed more than a safety margin ago. The contract says a
      new acceptance at or after `validUntil` must be rejected, so no late or in-flight copy of
      the request can still be accepted after that.
A lookup that finds a booking always wins: it is adopted.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from travel_core import views
from travel_core.authz import Action, authorize
from travel_core.clock import utcnow
from travel_core.errors import Conflict, NotFound
from travel_core.logging_setup import correlation_id
from travel_core.models import (
    BOOKING_CONFIRMED,
    BOOKING_FAILED,
    BOOKING_NEEDS_ATTENTION,
    BOOKING_OPEN,
    BOOKING_PENDING,
    BOOKING_REJECTED,
    BOOKING_SUBMITTING,
    BOOKING_TERMINAL,
    BOOKING_UNKNOWN,
    BookingEvent,
    BookingIntent,
    ItineraryItem,
    User,
)
from travel_core.money import format_money
from travel_core.provider import wire
from travel_core.provider.types import (
    Accepted,
    ProviderBooking,
    ProviderRefused,
    ProviderUnreachable,
    Refused,
    Uncertain,
)
from travel_core.runtime import Runtime
from travel_core.schemas import BookingDetail, BookingIn, BookingOut
from travel_core.trips import active_item, live_booking, lock_trip

log = logging.getLogger(__name__)


def add_event(
    session: AsyncSession,
    intent_id: uuid.UUID,
    kind: str,
    *,
    from_status: str | None = None,
    to_status: str | None = None,
    attempt: int | None = None,
    http_status: int | None = None,
    provider_request_id: str | None = None,
    detail: str | None = None,
) -> None:
    session.add(
        BookingEvent(
            intent_id=intent_id,
            kind=kind,
            from_status=from_status,
            to_status=to_status,
            attempt=attempt,
            http_status=http_status,
            provider_request_id=provider_request_id,
            correlation_id=correlation_id.get(),
            detail=detail,
        )
    )


# --- User actions ----------------------------------------------------------------------------


async def request_booking(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID, data: BookingIn) -> tuple[BookingOut, bool]:
    """Save a booking intent. Returns (booking, created); created is False for a repeated request."""
    try:
        async with rt.sessions() as session, session.begin():
            trip = await lock_trip(session, trip_id)
            await authorize(session, user_id, trip_id, Action.EDIT)
            requester = await session.get(User, user_id)
            assert requester is not None

            if data.request_key:
                existing = await session.scalar(select(BookingIntent).where(BookingIntent.request_key == data.request_key))
                if existing is not None:
                    if existing.trip_id != trip_id or existing.item_id != data.item_id:
                        raise Conflict("This request key was already used for a different booking.", code="KEY_REUSED")
                    item = await session.get(ItineraryItem, existing.item_id)
                    assert item is not None
                    return views.booking_out(existing, item.title, requester), False

            item = await active_item(session, trip_id, data.item_id)
            if item.removed_at is not None:
                raise NotFound("Itinerary item not found.")
            current = await live_booking(session, item.id)
            if current is not None:
                raise Conflict(
                    f"“{item.title}” already has a booking that is {current.status}. It cannot be booked twice.",
                    code="BOOKING_EXISTS",
                    details={"booking_id": str(current.id), "booking_status": current.status},
                )

            # The user must have confirmed exactly the terms the application currently holds.
            now = utcnow()
            shown = f"{format_money(item.price_cents)} USD"
            if item.revision != data.expected_revision or item.price_cents != data.expected_price:
                raise Conflict(
                    f"The terms changed since you reviewed them (current price {shown}). "
                    "Review the current terms and confirm again.",
                    code="TERMS_CHANGED",
                    details={"current_price": format_money(item.price_cents), "current_revision": item.revision},
                )
            if not item.available:
                raise Conflict("This option is not available, so it cannot be booked.", code="OFFER_UNAVAILABLE")
            if item.valid_until <= now:
                raise Conflict(
                    "The quote you reviewed has expired. Review the current terms and confirm again.",
                    code="QUOTE_EXPIRED",
                )

            client_reference = f"tp-{uuid.uuid4().hex}"
            intent = BookingIntent(
                id=uuid.uuid4(),
                trip_id=trip_id,
                item_id=item.id,
                requested_by=user_id,
                request_key=data.request_key,
                client_reference=client_reference,
                idempotency_key=f"tp-{uuid.uuid4().hex}",
                # Stored verbatim and replayed verbatim, so a retry can never differ from the original.
                request_body=wire.create_booking_body(
                    client_reference=client_reference,
                    offer_id=item.offer_id,
                    revision=item.revision,
                    price_cents=item.price_cents,
                ),
                provider_caller=rt.provider.caller_label,
                accepted_offer=_item_snapshot(item),
                accepted_price_cents=item.price_cents,
                accepted_revision=item.revision,
                accepted_valid_until=item.valid_until,
                status=BOOKING_SUBMITTING,
                next_attempt_at=now,
                created_at=now,
                updated_at=now,
            )
            session.add(intent)
            await session.flush()
            add_event(
                session,
                intent.id,
                "requested",
                to_status=BOOKING_SUBMITTING,
                detail=f"{requester.display_name} confirmed {shown} for “{item.title}”.",
            )
            trip.seq += 1  # bookings are part of what a trip view shows
            trip.updated_at = now
            booking = views.booking_out(intent, item.title, requester)
    except IntegrityError as exc:
        # Two confirmations raced; the partial unique index allowed only one.
        raise Conflict("A booking for this option was just requested by someone else.", code="BOOKING_EXISTS") from exc
    await rt.notify_trip(trip_id, "booking")
    return booking, True


def _item_snapshot(item: ItineraryItem) -> dict[str, Any]:
    return {
        "offer_id": item.offer_id,
        "provider_id": item.provider_id,
        "category": item.category,
        "title": item.title,
        "description": item.description,
        "destination": item.destination,
        "origin": item.origin,
        "starts_at": item.starts_at_raw,
        "ends_at": item.ends_at_raw,
        "travelers": item.travelers,
        "price": format_money(item.price_cents),
        "currency": "USD",
        "revision": item.revision,
        "valid_until": item.valid_until.isoformat(),
        "restrictions": list(item.restrictions),
    }


async def get_booking(rt: Runtime, user_id: uuid.UUID, booking_id: uuid.UUID) -> BookingDetail:
    async with rt.sessions() as session:
        intent = await session.get(BookingIntent, booking_id)
        if intent is None:
            raise NotFound("Booking not found.")
        await authorize(session, user_id, intent.trip_id, Action.VIEW)
        return await views.load_booking_detail(session, intent)


async def reconcile_now(rt: Runtime, user_id: uuid.UUID, booking_id: uuid.UUID) -> BookingDetail:
    """Editor action for an unresolved booking: ask the worker to check with the provider right away."""
    async with rt.sessions() as session, session.begin():
        intent = await session.get(BookingIntent, booking_id)
        if intent is None:
            raise NotFound("Booking not found.")
        await authorize(session, user_id, intent.trip_id, Action.EDIT)
        if intent.status in BOOKING_OPEN:
            await session.execute(
                update(BookingIntent)
                .where(BookingIntent.id == booking_id, BookingIntent.status.in_(BOOKING_OPEN))
                .values(next_attempt_at=utcnow())
            )
            add_event(session, booking_id, "check_requested", detail="An editor asked to reconcile now.")
    return await get_booking(rt, user_id, booking_id)


# --- Worker side -----------------------------------------------------------------------------


async def claim_due(rt: Runtime, limit: int) -> list[BookingIntent]:
    """Claim due intents for this worker. Safe with any number of workers (SKIP LOCKED).

    The claim commits before any network call. `inflight` records that an attempt is about to be
    made; if a claim finds it already set, the previous attempt never recorded a result (crash or
    kill mid-call), so that attempt may have reached the provider.
    """
    now = utcnow()
    lease_until = now + timedelta(seconds=rt.settings.lease_seconds)
    claimed: list[BookingIntent] = []
    async with rt.sessions() as session, session.begin():
        due = (
            await session.scalars(
                select(BookingIntent)
                .where(
                    BookingIntent.status.in_(BOOKING_OPEN),
                    BookingIntent.next_attempt_at <= now,
                    (BookingIntent.lease_expires_at.is_(None)) | (BookingIntent.lease_expires_at < now),
                )
                .order_by(BookingIntent.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for intent in due:
            interrupted = intent.inflight and intent.status != BOOKING_PENDING
            intent.lease_token = uuid.uuid4()
            intent.lease_expires_at = lease_until
            intent.attempts += 1
            intent.updated_at = now
            if interrupted:
                intent.maybe_delivered = True
                if intent.status == BOOKING_SUBMITTING:
                    add_event(
                        session,
                        intent.id,
                        "attempt_interrupted",
                        from_status=intent.status,
                        to_status=BOOKING_UNKNOWN,
                        attempt=intent.attempts - 1,
                        detail="A previous attempt ended without recording a result; it may have reached the provider.",
                    )
                    intent.status = BOOKING_UNKNOWN
                    intent.status_code = "ATTEMPT_INTERRUPTED"
                    intent.status_message = "A previous attempt was interrupted before its result was recorded."
            intent.inflight = intent.status != BOOKING_PENDING
            claimed.append(intent)
    return claimed


async def _record(
    rt: Runtime,
    intent: BookingIntent,
    to_status: str,
    *,
    event: str,
    code: str | None = None,
    message: str | None = None,
    http_status: int | None = None,
    provider_request_id: str | None = None,
    booking: ProviderBooking | None = None,
    maybe_delivered: bool | None = None,
    retry_in_s: float | None = None,
) -> bool:
    """Guarded transition: applies only if this worker still holds the lease and the row is not terminal.

    Returns False when the write was refused (another worker took over after our lease expired, or
    the intent is already resolved). In that case nothing is changed: a stale worker can never
    overwrite a newer result.
    """
    now = utcnow()
    values: dict[str, Any] = {
        "status": to_status,
        "status_code": code,
        "status_message": message,
        "inflight": False,
        "updated_at": now,
        "lease_token": None,
        "lease_expires_at": None,
    }
    if to_status in BOOKING_TERMINAL:
        values["resolved_at"] = now
    if booking is not None:
        values["provider_booking_id"] = booking.id
        values["provider_booking"] = booking.raw
    if maybe_delivered is not None:
        values["maybe_delivered"] = maybe_delivered
    if retry_in_s is not None:
        values["next_attempt_at"] = now + timedelta(seconds=retry_in_s)

    async with rt.sessions() as session, session.begin():
        result = await session.execute(
            update(BookingIntent)
            .where(
                BookingIntent.id == intent.id,
                BookingIntent.lease_token == intent.lease_token,
                BookingIntent.status.in_(BOOKING_OPEN),
            )
            .values(**values)
        )
        if result.rowcount != 1:  # type: ignore[attr-defined]
            log.warning("stale booking result discarded", extra={"intent_id": str(intent.id), "to_status": to_status})
            return False
        if event != "still_pending":  # routine polls of a pending booking are not history
            add_event(
                session,
                intent.id,
                event,
                from_status=intent.status,
                to_status=to_status,
                attempt=intent.attempts,
                http_status=http_status,
                provider_request_id=provider_request_id,
                detail=message,
            )
        if to_status != intent.status:
            await session.execute(
                text("UPDATE trips SET seq = seq + 1, updated_at = now() WHERE id = :id"), {"id": intent.trip_id}
            )
    if to_status != intent.status:
        await rt.notify_trip(intent.trip_id, "booking")
    return True


def _backoff(rt: Runtime, attempts: int) -> float:
    return min(rt.settings.booking_backoff_max_s, rt.settings.booking_backoff_base_s * (2 ** max(0, attempts - 1)))


def _finality_reached(rt: Runtime, intent: BookingIntent, now: datetime) -> bool:
    margin = timedelta(seconds=rt.settings.booking_finality_margin_s)
    return now > intent.accepted_valid_until + margin


def _seconds_until_finality(rt: Runtime, intent: BookingIntent, now: datetime) -> float:
    margin = timedelta(seconds=rt.settings.booking_finality_margin_s)
    return max(0.5, (intent.accepted_valid_until + margin - now).total_seconds() + 0.5)


def _mismatch(intent: BookingIntent, booking: ProviderBooking) -> str | None:
    """A booking returned for our request must be the one we asked for."""
    if booking.client_reference != intent.client_reference:
        return "the provider returned a booking with a different client reference"
    if booking.offer.id != intent.request_body["offerId"]:
        return "the provider returned a booking for a different offer"
    if booking.offer.price_cents != intent.accepted_price_cents:
        return "the provider returned a booking at a different price than the one accepted"
    return None


async def _adopt(rt: Runtime, intent: BookingIntent, booking: ProviderBooking, *, source: str, http_status: int) -> None:
    """Record the provider's booking as the outcome of this intent."""
    problem = _mismatch(intent, booking)
    if problem is not None:
        await _record(
            rt,
            intent,
            BOOKING_NEEDS_ATTENTION,
            event="provider_mismatch",
            code="PROVIDER_MISMATCH",
            message=f"Not adopted: {problem}.",
            http_status=http_status,
            maybe_delivered=True,
            retry_in_s=300,
        )
        return
    price = format_money(booking.offer.price_cents)
    if booking.status == "confirmed":
        await _record(
            rt,
            intent,
            BOOKING_CONFIRMED,
            event=source,
            booking=booking,
            http_status=http_status,
            message=f"Provider booking {booking.id} confirmed at {price} USD.",
        )
    elif booking.status == "failed":
        await _record(
            rt,
            intent,
            BOOKING_FAILED,
            event=source,
            booking=booking,
            http_status=http_status,
            code=booking.failure_code or "PROVIDER_FAILED",
            message=booking.failure_message or "The provider reported that the booking failed.",
        )
    else:
        await _record(
            rt,
            intent,
            BOOKING_PENDING,
            event=source,
            booking=booking,
            http_status=http_status,
            message=f"Provider booking {booking.id} accepted; outcome pending at the provider.",
            retry_in_s=rt.settings.booking_pending_poll_s,
        )


async def process_intent(rt: Runtime, intent: BookingIntent) -> None:
    """Advance one claimed intent by one step."""
    if intent.provider_caller != rt.provider.caller_label:
        # The contract scopes idempotency keys and references to the authenticated caller. Sending
        # this intent with a different credential would lose deduplication, so we refuse to.
        await _record(
            rt,
            intent,
            BOOKING_NEEDS_ATTENTION,
            event="credential_changed",
            code="PROVIDER_CREDENTIAL_CHANGED",
            message="The provider credential changed since this booking was requested; "
            "it is not retried with a different caller.",
            maybe_delivered=intent.maybe_delivered or None,
            retry_in_s=300,
        )
        return
    if intent.status == BOOKING_PENDING:
        await _poll_pending(rt, intent)
    else:
        await _submit(rt, intent)


async def _poll_pending(rt: Runtime, intent: BookingIntent) -> None:
    assert intent.provider_booking_id is not None
    try:
        booking = await rt.provider.get_booking(intent.provider_booking_id)
    except (ProviderRefused, ProviderUnreachable) as exc:
        await _record(
            rt,
            intent,
            BOOKING_PENDING,
            event="poll_failed",
            message=f"Could not read the booking: {exc}",
            retry_in_s=_backoff(rt, min(intent.attempts, 5)),
        )
        return
    if booking is None or booking.status == "pending":
        await _record(
            rt,
            intent,
            BOOKING_PENDING,
            event="still_pending",
            message="The provider has not decided yet." if booking else "The provider could not find the booking yet.",
            retry_in_s=rt.settings.booking_pending_poll_s,
        )
        return
    await _adopt(rt, intent, booking, source="provider_outcome", http_status=200)


async def _submit(rt: Runtime, intent: BookingIntent) -> None:
    # No try/except around this call on purpose. If it is cancelled (shutdown) or raises something
    # unexpected after the request may have been sent, nothing is recorded: `inflight` stays set
    # and the next claim treats this attempt as possibly delivered. Uncertainty is never turned
    # into a failure by an exception handler.
    outcome = await rt.provider.create_booking(idempotency_key=intent.idempotency_key, body=intent.request_body)

    uncertain_before = intent.maybe_delivered
    now = utcnow()

    if isinstance(outcome, Accepted):
        await _adopt(
            rt,
            intent,
            outcome.booking,
            source="replayed" if outcome.replay else "accepted",
            http_status=200 if outcome.replay else 201,
        )
        return

    if isinstance(outcome, Uncertain):
        await _record(
            rt,
            intent,
            BOOKING_UNKNOWN,
            event="no_clear_answer",
            code="NO_CLEAR_ANSWER",
            message=f"The provider gave no clear answer ({outcome.reason}). The request may have been accepted.",
            http_status=outcome.http_status,
            maybe_delivered=True,
            retry_in_s=_backoff(rt, intent.attempts),
        )
        return

    assert isinstance(outcome, Refused)
    refused = outcome
    common: dict[str, Any] = {"http_status": refused.http_status, "provider_request_id": refused.request_id}

    if refused.code in ("REFERENCE_CONFLICT", "IDEMPOTENCY_CONFLICT"):
        # Contract: "A pre-existing accepted booking may already exist ...; use the matching
        # reference to inspect it." A booking under our reference is ours; adopt it.
        await _resolve_by_reference(rt, intent, refused, now)
        return

    if refused.code == "UNAUTHORIZED":
        await _record(
            rt,
            intent,
            BOOKING_NEEDS_ATTENTION,
            event="provider_unauthorized",
            code="PROVIDER_UNAUTHORIZED",
            message="The provider rejected our credential. This is a configuration problem, not a booking outcome.",
            retry_in_s=60,
            **common,
        )
        log.error("provider credential rejected", extra={"intent_id": str(intent.id)})
        return

    if refused.code in ("RATE_LIMITED", "PROVIDER_UNAVAILABLE"):
        # Contract: these responses do not create a booking, so this attempt is definitive.
        if uncertain_before:
            if _finality_reached(rt, intent, now):
                await _resolve_by_reference(rt, intent, refused, now)
            else:
                await _record(
                    rt,
                    intent,
                    BOOKING_UNKNOWN,
                    event="provider_busy",
                    code="NO_CLEAR_ANSWER",
                    message="The provider is unavailable; an earlier attempt is still unresolved.",
                    retry_in_s=_retry_delay(rt, intent, refused),
                    **common,
                )
        elif now >= intent.accepted_valid_until:
            await _record(
                rt,
                intent,
                BOOKING_REJECTED,
                event="quote_expired",
                code="QUOTE_EXPIRED",
                message="The provider stayed unavailable until the reviewed quote expired; every attempt was "
                "answered with 'nothing created'.",
                **common,
            )
        else:
            await _record(
                rt,
                intent,
                BOOKING_SUBMITTING,
                event="provider_busy",
                code=refused.code,
                message=f"The provider answered {refused.http_status}; nothing was created. Retrying.",
                retry_in_s=_retry_delay(rt, intent, refused),
                **common,
            )
        return

    # OFFER_CHANGED, OFFER_UNAVAILABLE, NOT_FOUND, BAD_REQUEST: this request was rejected.
    if not uncertain_before:
        code = "REQUEST_INVALID" if refused.code == "BAD_REQUEST" else refused.code
        await _record(rt, intent, BOOKING_REJECTED, event="rejected", code=code, message=refused.message, **common)
        return
    # An earlier attempt was uncertain, so this rejection alone does not prove no booking exists.
    await _resolve_by_reference(rt, intent, refused, now)


def _retry_delay(rt: Runtime, intent: BookingIntent, refused: Refused) -> float:
    delay = _backoff(rt, intent.attempts)
    if refused.retry_after_s is not None:
        delay = max(delay, float(refused.retry_after_s))
    return delay


async def _resolve_by_reference(rt: Runtime, intent: BookingIntent, refused: Refused, now: datetime) -> None:
    """Reconcile using GET /bookings/by-reference (the contract's reconciliation operation)."""
    try:
        booking = await rt.provider.get_booking_by_reference(intent.client_reference)
    except (ProviderRefused, ProviderUnreachable) as exc:
        await _record(
            rt,
            intent,
            BOOKING_UNKNOWN,
            event="lookup_failed",
            code="NO_CLEAR_ANSWER",
            message=f"Could not look the booking up by reference: {exc}",
            maybe_delivered=True,
            retry_in_s=_backoff(rt, intent.attempts),
            http_status=refused.http_status,
            provider_request_id=refused.request_id,
        )
        return
    if booking is not None:
        await _adopt(rt, intent, booking, source="reconciled", http_status=200)
        return
    if refused.code in ("REFERENCE_CONFLICT", "IDEMPOTENCY_CONFLICT"):
        # The provider says our key or reference is taken, yet shows no booking. That should not
        # happen; it is surfaced instead of guessed at.
        await _record(
            rt,
            intent,
            BOOKING_NEEDS_ATTENTION,
            event="inconsistent_provider_state",
            code=refused.code,
            message=f"The provider answered {refused.code} but has no booking under our reference.",
            maybe_delivered=True,
            retry_in_s=300,
            http_status=refused.http_status,
            provider_request_id=refused.request_id,
        )
        return
    if _finality_reached(rt, intent, now):
        await _record(
            rt,
            intent,
            BOOKING_REJECTED,
            event="reconciled_not_created",
            code="EXPIRED_UNACCEPTED",
            message="No booking exists under our reference and the accepted quote has expired, so it can no longer "
            "be accepted.",
            http_status=refused.http_status,
            provider_request_id=refused.request_id,
        )
        return
    # 404 now is not proof (contract: "an in-flight create may still complete later"). Keep it
    # unknown until the quote's validity has safely passed, then look again.
    await _record(
        rt,
        intent,
        BOOKING_UNKNOWN,
        event="not_found_yet",
        code="NO_CLEAR_ANSWER",
        message="No booking is visible under our reference yet; an earlier attempt could still complete. "
        "Checking again after the quote's validity ends.",
        maybe_delivered=True,
        retry_in_s=min(_seconds_until_finality(rt, intent, now), rt.settings.booking_backoff_max_s),
        http_status=refused.http_status,
        provider_request_id=refused.request_id,
    )


async def run_due(rt: Runtime, limit: int | None = None) -> int:
    """Claim and process due intents once. Returns how many were processed."""
    intents = await claim_due(rt, limit or rt.settings.worker_batch_size)
    for intent in intents:
        await process_intent(rt, intent)
    return len(intents)
