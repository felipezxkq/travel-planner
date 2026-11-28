"""Booking protocol against the real provider mock over HTTP (PRD US-07, US-08).

Every scenario ends by asking the provider itself (through the mock's control API, which only
tests use) how many bookings exist for our reference. "Exactly one" or "none" is asserted there,
not inferred from our own records.
"""

import asyncio
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select

from tests.conftest import Login, MockProvider, shared_trip, trip_view
from travel_core import bookings, clock, worker
from travel_core.models import BookingIntent
from travel_core.provider.client import ProviderClient
from travel_core.runtime import Runtime

HOTEL = "offer-hotel-001"  # 420.00 USD, supplier-a
ACTIVITY = "offer-activity-001"  # 120.00 USD, supplier-c


async def add_item(client: httpx.AsyncClient, trip_id: str, offer_id: str) -> dict:
    response = await client.post(f"/api/trips/{trip_id}/items", json={"offer_id": offer_id})
    assert response.status_code == 201, response.text
    return response.json()["item"]


async def review(client: httpx.AsyncClient, trip_id: str, item_id: str) -> dict:
    response = await client.post(f"/api/trips/{trip_id}/items/{item_id}/refresh")
    assert response.status_code == 200, response.text
    return response.json()


async def confirm(client: httpx.AsyncClient, trip_id: str, item: dict, **extra: object) -> httpx.Response:
    body = {"item_id": item["id"], "expected_revision": item["revision"], "expected_price": item["price"], **extra}
    return await client.post(f"/api/trips/{trip_id}/bookings", json=body)


async def request_booking(client: httpx.AsyncClient, trip_id: str, offer_id: str) -> dict:
    """The full user flow: add the option, review current terms, explicitly confirm them."""
    item = await add_item(client, trip_id, offer_id)
    quote = await review(client, trip_id, item["id"])
    response = await confirm(client, trip_id, quote["item"])
    assert response.status_code == 202, response.text
    return response.json()


async def booking(client: httpx.AsyncClient, booking_id: str) -> dict:
    response = await client.get(f"/api/bookings/{booking_id}")
    assert response.status_code == 200, response.text
    return response.json()


def provider_bookings(provider: MockProvider, reference: str) -> list[dict]:
    return [b for b in provider.bookings() if b["clientReference"] == reference]


def advance_clock(seconds: float) -> None:
    """Move the application's clock forward (the provider keeps real time)."""
    target = clock.utcnow() + timedelta(seconds=seconds)
    offset = target - datetime.now(UTC)
    clock.set_clock(lambda: datetime.now(UTC) + offset)


# --- US-07 -----------------------------------------------------------------------------------


async def test_confirmed_booking_keeps_accepted_terms(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-07/US-08 happy path. The API answers 202 before anything is sent; the worker then books exactly once."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    assert created["status"] == "submitting" and created["outcome"] == "pending"
    assert provider_bookings(provider, created["client_reference"]) == []  # nothing sent yet: no success implied

    await worker.run_once(rt)

    done = await booking(c["bob"], created["id"])
    assert done["status"] == "confirmed" and done["outcome"] == "confirmed" and done["next_steps"] == []
    assert done["accepted_price"] == "420.00" and done["accepted_offer"]["price"] == "420.00"
    at_provider = provider_bookings(provider, created["client_reference"])
    assert len(at_provider) == 1 and at_provider[0]["id"] == done["provider_booking_id"]

    view = await trip_view(c["carol"], trip["id"])
    assert view["items"][0]["price_kind"] == "confirmed"
    assert view["costs"]["confirmed"] == "420.00" and view["costs"]["estimated"] == "0.00"


async def test_changed_price_requires_new_confirmation(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-07: "A changed price or option requires the user's confirmation of the new terms." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    item = await add_item(c["bob"], trip_id, HOTEL)
    provider.patch_offer(HOTEL, price="450.00")

    # The review step shows what changed and stores the current terms.
    quote = await review(c["bob"], trip_id, item["id"])
    assert quote["changed"] is True
    assert {"field": "Price", "before": "420.00 USD", "after": "450.00 USD"} in quote["changes"]

    # Confirming the terms the user saw BEFORE the change is refused; nothing is sent to the provider.
    stale = await confirm(c["bob"], trip_id, item)
    assert stale.status_code == 409 and stale.json()["code"] == "TERMS_CHANGED"
    assert provider.bookings() == []

    accepted = await confirm(c["bob"], trip_id, quote["item"])
    assert accepted.status_code == 202
    await worker.run_once(rt)
    done = await booking(c["bob"], accepted.json()["id"])
    assert done["status"] == "confirmed" and done["accepted_price"] == "450.00"


async def test_price_change_between_confirmation_and_provider_is_not_booked(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-07: the provider re-checks atomically. A change after the user confirmed means "not booked", with next steps."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.patch_offer(HOTEL, price="450.00")  # changes after the user confirmed 420.00

    await worker.run_once(rt)

    result = await booking(c["bob"], created["id"])
    assert result["status"] == "rejected" and result["outcome"] == "failed" and result["status_code"] == "OFFER_CHANGED"
    assert "No booking exists" in result["explanation"]
    assert any("confirm again" in step for step in result["next_steps"])
    assert provider.bookings() == []
    # The itinerary shows an estimate again, never a booked price.
    assert (await trip_view(c["bob"], trip["id"]))["items"][0]["price_kind"] == "estimate"


async def test_unavailable_option_cannot_be_presented_as_booked(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-07: "An unavailable option cannot be presented as successfully booked." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    item = await add_item(c["bob"], trip_id, HOTEL)
    provider.patch_offer(HOTEL, available=False)
    quote = await review(c["bob"], trip_id, item["id"])
    assert quote["bookable"] is False and "unavailable" in quote["reason"]
    refused = await confirm(c["bob"], trip_id, quote["item"])
    assert refused.status_code == 409 and refused.json()["code"] == "OFFER_UNAVAILABLE"

    # Race: it becomes unavailable only after the user confirmed.
    provider.patch_offer(HOTEL, available=True)
    quote = await review(c["bob"], trip_id, item["id"])
    created = (await confirm(c["bob"], trip_id, quote["item"])).json()
    provider.patch_offer(HOTEL, available=False)
    await worker.run_once(rt)
    result = await booking(c["bob"], created["id"])
    assert result["status"] == "rejected" and result["status_code"] in ("OFFER_UNAVAILABLE", "OFFER_CHANGED")
    assert provider.bookings() == []


async def test_only_editors_can_request_bookings(login: Login, provider: MockProvider) -> None:
    """US-02: viewers cannot request bookings; nonparticipants cannot even see the trip."""
    trip, c = await shared_trip(login)
    item = await add_item(c["bob"], trip["id"], HOTEL)
    assert (await confirm(c["carol"], trip["id"], item)).status_code == 403
    assert (await confirm(c["dave"], trip["id"], item)).status_code == 404
    assert provider.bookings() == []


# --- US-08: uncertainty and reconciliation ---------------------------------------------------


async def test_lost_response_is_unknown_then_reconciled_without_duplicate(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-08: a lost response is "unknown", never "failed" and never silently "confirmed".

    The provider commits the booking and then stalls past our deadline, so we never see the
    answer. Contract: "Accepted bookings remain available through booking lookup and idempotent
    replay even when the create response is not received." The retry reuses the same
    Idempotency-Key and body and gets the same booking back.
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "stall_after_commit", delay_ms=3000)

    await worker.run_once(rt)

    unknown = await booking(c["bob"], created["id"])
    assert unknown["status"] == "unknown" and unknown["outcome"] == "unknown"
    assert "may or may not have been accepted" in unknown["explanation"]
    assert len(provider_bookings(provider, created["client_reference"])) == 1  # it does exist; we just do not know yet
    view = await trip_view(c["carol"], trip["id"])
    assert view["costs"]["pending"] == "420.00"  # counted as a possible commitment, not as an estimate

    await worker.run_once(rt)

    resolved = await booking(c["bob"], created["id"])
    assert resolved["status"] == "confirmed"
    assert len(provider_bookings(provider, created["client_reference"])) == 1  # the retry did not create a second one
    kinds = [e["kind"] for e in resolved["events"]]
    assert kinds == ["requested", "no_clear_answer", "replayed"]


async def test_unreadable_response_is_unknown_then_reconciled(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """A 500 with a non-contract body after the provider committed is not a rejection."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "garbage_after_commit")
    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "unknown"
    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "confirmed"
    assert len(provider_bookings(provider, created["client_reference"])) == 1


async def test_uncertain_attempt_that_was_never_accepted_closes_only_after_quote_validity(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-08: "Interrupted operations do not ... silently turn uncertainty into success" (nor into failure).

    The first attempt times out while the provider is still working on it. The price then changes,
    so that delayed request is ultimately rejected and no booking ever exists. A retry gets
    409 OFFER_CHANGED and the lookup by reference gets 404, but the contract warns that
    "A 404 means no visible accepted record exists at lookup time; an in-flight create may still
    complete later." So the intent stays unknown. It is closed as "not booked" only after the
    accepted quote's validUntil has passed, because "a new acceptance at or after it must be rejected".
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "delay", delay_ms=1600)  # longer than our 1.0 s deadline

    await worker.run_once(rt)  # times out
    provider.patch_offer(HOTEL, price="450.00")  # the delayed original will now be rejected by the provider
    assert (await booking(c["bob"], created["id"]))["status"] == "unknown"

    await asyncio.sleep(1.0)  # let the delayed original finish at the provider (rejected)
    await worker.run_once(rt)
    still = await booking(c["bob"], created["id"])
    assert still["status"] == "unknown", "a 409 plus a 404 is not proof while the quote is still valid"
    assert still["events"][-1]["kind"] == "not_found_yet"

    advance_clock(20 * 60)  # past validUntil (15 min) plus the safety margin
    await worker.run_once(rt)
    closed = await booking(c["bob"], created["id"])
    assert closed["status"] == "rejected" and closed["status_code"] == "EXPIRED_UNACCEPTED"
    assert closed["outcome"] == "failed" and "No booking exists" in closed["explanation"]
    assert provider.bookings() == []


async def test_in_flight_create_that_completes_late_is_adopted_not_duplicated(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """Contract: "Concurrent identical requests create exactly one booking; the others return that same record."

    The first request is slow (still in flight when we time out). The retry with the same key
    runs concurrently with it. Whichever the provider commits first, there is one booking and we
    end confirmed.
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "delay", delay_ms=1500)
    await worker.run_once(rt)  # times out; the original is still in flight
    await worker.run_once(rt)  # replay while the original is in flight
    await asyncio.sleep(1.0)
    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "confirmed"
    assert len(provider_bookings(provider, created["client_reference"])) == 1


async def test_rate_limit_and_outage_are_retried_and_never_shown_as_failed(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """Contract: "400, 401, 429, and 503 responses do not create a new booking." So these are safe to retry.

    US-08: "Retrying the same booking intent does not create duplicate bookings".
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "error_429")
    provider.fault("createBooking", "error_503")

    seen = []
    for _ in range(3):
        await worker.run_once(rt)
        seen.append((await booking(c["bob"], created["id"]))["status"])
        advance_clock(30)  # honor Retry-After without sleeping
    assert seen == ["submitting", "submitting", "confirmed"]
    assert len(provider_bookings(provider, created["client_reference"])) == 1
    events = (await booking(c["bob"], created["id"]))["events"]
    assert [e["http_status"] for e in events if e["kind"] == "provider_busy"] == [429, 503]
    assert all(e["provider_request_id"] for e in events if e["kind"] == "provider_busy")  # traceable at the provider


async def test_outage_until_quote_expiry_is_a_clear_not_booked(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """If every attempt was answered "nothing created" until the quote expired, the outcome is certain: not booked."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    provider.fault("createBooking", "error_503", count=5)
    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "submitting"
    advance_clock(20 * 60)
    await worker.run_once(rt)
    result = await booking(c["bob"], created["id"])
    assert result["status"] == "rejected" and result["status_code"] == "QUOTE_EXPIRED"
    assert provider.bookings() == []


async def test_worker_crash_between_send_and_record_is_recovered(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-08: "Interrupted operations do not erase already confirmed bookings or silently turn uncertainty into success."

    Simulated crash: a worker claims the intent, the provider accepts the booking, and the worker
    dies before recording anything. After its lease expires another worker finds the attempt
    unrecorded, treats it as possibly delivered, replays it and adopts the existing booking.
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)

    (claimed,) = await bookings.claim_due(rt, 5)
    await rt.provider.create_booking(idempotency_key=claimed.idempotency_key, body=claimed.request_body)
    # ...the worker process dies here: nothing recorded, lease still held.

    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "submitting", "leased work is not taken by others"

    advance_clock(rt.settings.lease_seconds + 1)
    await worker.run_once(rt)
    recovered = await booking(c["bob"], created["id"])
    assert recovered["status"] == "confirmed"
    assert [e["kind"] for e in recovered["events"]] == ["requested", "attempt_interrupted", "replayed"]
    assert len(provider_bookings(provider, created["client_reference"])) == 1


async def test_stale_worker_cannot_overwrite_a_newer_result(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """Fencing: a worker whose lease expired mid-call must not write its late result."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    (slow_worker_claim,) = await bookings.claim_due(rt, 5)

    advance_clock(rt.settings.lease_seconds + 1)
    await worker.run_once(rt)  # a second worker takes over and confirms
    assert (await booking(c["bob"], created["id"]))["status"] == "confirmed"

    wrote = await bookings._record(
        rt, slow_worker_claim, "rejected", event="rejected", code="OFFER_CHANGED", message="late and wrong"
    )
    assert wrote is False
    assert (await booking(c["bob"], created["id"]))["status"] == "confirmed"  # terminal outcomes never reverse


async def test_many_workers_claim_each_intent_once(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """Simultaneous execution: with several workers claiming at once, no intent is processed twice."""
    trip, c = await shared_trip(login)
    offers = [HOTEL, ACTIVITY, "offer-transport-001", "offer-activity-003", "offer-activity-007"]
    created = [await request_booking(c["bob"], trip["id"], offer) for offer in offers]
    batches = await asyncio.gather(*(bookings.claim_due(rt, 2) for _ in range(6)))
    claimed = [intent.id for batch in batches for intent in batch]
    assert len(claimed) == len(set(claimed)) == len(created)


async def test_repeated_and_simultaneous_confirmations_create_one_booking(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-08: repeated requests and double clicks never create a second intent, hence never a second booking."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    item = (await review(c["bob"], trip_id, (await add_item(c["bob"], trip_id, HOTEL))["id"]))["item"]

    first = await confirm(c["bob"], trip_id, item, request_key="click-0001-abcdef")
    again = await confirm(c["bob"], trip_id, item, request_key="click-0001-abcdef")
    assert (first.status_code, again.status_code) == (202, 200)
    assert first.json()["id"] == again.json()["id"]

    other = (await review(c["bob"], trip_id, (await add_item(c["bob"], trip_id, ACTIVITY))["id"]))["item"]
    responses = await asyncio.gather(*(confirm(client, trip_id, other) for client in [c["alice"], c["bob"]] * 4))
    assert sorted(r.status_code for r in responses) == [202] + [409] * 7
    assert {r.json()["code"] for r in responses if r.status_code == 409} == {"BOOKING_EXISTS"}

    for _ in range(3):
        await worker.run_once(rt)
    assert len(provider.bookings()) == 2  # one per option, despite ten confirmations


async def test_pending_then_confirmed_or_failed_at_the_provider(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-08: "Bookings distinguish pending, confirmed, failed, and locally unknown outcomes." """
    trip, c = await shared_trip(login)
    provider.booking_outcome("pending")
    hotel = await request_booking(c["bob"], trip["id"], HOTEL)
    activity = await request_booking(c["bob"], trip["id"], ACTIVITY)
    await worker.run_once(rt)
    await worker.run_once(rt)

    for created in (hotel, activity):
        state = await booking(c["bob"], created["id"])
        assert state["status"] == "pending" and state["outcome"] == "pending"
        assert "has not confirmed or failed it yet" in state["explanation"]

    by_reference = {b["clientReference"]: b["id"] for b in provider.bookings()}
    provider.resolve_booking(by_reference[hotel["client_reference"]], "confirmed")
    provider.resolve_booking(by_reference[activity["client_reference"]], "failed")
    await worker.run_once(rt)

    confirmed = await booking(c["bob"], hotel["id"])
    failed = await booking(c["bob"], activity["id"])
    assert confirmed["status"] == "confirmed"
    assert failed["status"] == "failed" and failed["outcome"] == "failed"
    assert "accepted the request but the booking then failed" in failed["explanation"]
    assert failed["next_steps"]


async def test_partial_outcome_keeps_each_result_visible(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-08: "If one selection is booked and another fails, each outcome remains visible and the application
    explains available next steps." There is no rollback across suppliers (out of scope), and none is implied.
    """
    trip, c = await shared_trip(login)
    hotel = await request_booking(c["bob"], trip["id"], HOTEL)
    activity = await request_booking(c["bob"], trip["id"], ACTIVITY)
    provider.patch_offer(ACTIVITY, available=False)
    await worker.run_once(rt)

    view = await trip_view(c["carol"], trip["id"])
    by_id = {b["id"]: b for b in view["bookings"]}
    assert by_id[hotel["id"]]["outcome"] == "confirmed"
    assert by_id[activity["id"]]["outcome"] == "failed" and by_id[activity["id"]]["next_steps"]
    costs = view["costs"]
    assert (costs["confirmed"], costs["estimated"], costs["total"]) == ("420.00", "120.00", "540.00")
    kinds = {line["title"]: line["kind"] for line in costs["lines"]}
    assert sorted(kinds.values()) == ["confirmed", "estimate"]


async def test_confirmed_price_is_unaffected_by_later_provider_changes(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-05: "Confirmed booking prices remain understandable after provider prices change." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    created = await request_booking(c["bob"], trip_id, HOTEL)
    await worker.run_once(rt)
    provider.patch_offer(HOTEL, price="999.00", available=False)

    view = await trip_view(c["carol"], trip_id)
    item = view["items"][0]
    assert item["price"] == "420.00" and item["price_kind"] == "confirmed" and item["price_expired"] is False
    assert (await booking(c["carol"], created["id"]))["accepted_offer"]["price"] == "420.00"

    # A booked option cannot be removed or re-quoted (cancellation is out of scope).
    removed = await c["bob"].delete(f"/api/trips/{trip_id}/items/{item['id']}", params={"base_seq": view["seq"]})
    assert removed.status_code == 409 and removed.json()["code"] == "ITEM_HAS_BOOKING"
    assert (await c["bob"].post(f"/api/trips/{trip_id}/items/{item['id']}/refresh")).status_code == 409


async def test_unresolved_booking_blocks_removal_and_rebooking(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """An option whose booking outcome is unknown cannot be removed or booked again until it is resolved."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    created = await request_booking(c["bob"], trip_id, HOTEL)
    provider.fault("createBooking", "stall_after_commit", delay_ms=3000)
    await worker.run_once(rt)
    view = await trip_view(c["bob"], trip_id)
    item = view["items"][0]
    removed = await c["bob"].delete(f"/api/trips/{trip_id}/items/{item['id']}", params={"base_seq": view["seq"]})
    assert removed.status_code == 409 and removed.json()["details"]["booking_status"] == "unknown"
    again = await confirm(c["bob"], trip_id, item)
    assert again.status_code == 409 and again.json()["code"] == "BOOKING_EXISTS"

    # "Check now" lets an editor trigger reconciliation; a viewer may not.
    assert (await c["carol"].post(f"/api/bookings/{created['id']}/reconcile")).status_code == 403
    assert (await c["bob"].post(f"/api/bookings/{created['id']}/reconcile")).status_code == 200
    await worker.run_once(rt)
    assert (await booking(c["bob"], created["id"]))["status"] == "confirmed"


async def test_changed_provider_credential_is_never_used_for_a_retry(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """Contract: "Booking and reference visibility and idempotency keys are scoped to the authenticated caller."

    A retry under a different credential would not be deduplicated, so the worker refuses to send it.
    """
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    other = rt.settings.model_copy(update={"provider_token": rt.settings.provider_token.__class__("travel-demo-token-2")})
    original, rt.provider = rt.provider, ProviderClient(other)
    try:
        await worker.run_once(rt)
    finally:
        await rt.provider.aclose()
        rt.provider = original
    state = await booking(c["bob"], created["id"])
    assert state["status"] == "needs_attention" and state["status_code"] == "PROVIDER_CREDENTIAL_CHANGED"
    assert state["outcome"] == "unknown"
    assert provider.bookings() == []


async def test_booking_state_survives_restart(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """Cross-cutting: "Saved state survives normal restarts". A fresh runtime (new process state) continues the work."""
    trip, c = await shared_trip(login)
    created = await request_booking(c["bob"], trip["id"], HOTEL)
    fresh = Runtime.build(rt.settings)
    try:
        await worker.run_once(fresh)
        async with fresh.sessions() as session:
            intent = await session.scalar(
                select(BookingIntent).where(BookingIntent.client_reference == created["client_reference"])
            )
            assert intent is not None and intent.status == "confirmed"
    finally:
        await fresh.aclose()
