"""createBooking and booking lookups: acceptance, idempotency, conflicts and rejections."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from tests.support import Api, Control, booking_body


def test_first_acceptance_returns_201_with_an_offer_snapshot(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "A first acceptance returns 201."

    Schema, Booking.updatedAt: "Most recent outcome change; not before createdAt."
    """
    response = api.create_booking(booking_body(hotel, "trip-42-hotel-attempt-1"), "intent-1")

    assert response.status_code == 201
    booking = response.json()
    assert booking["clientReference"] == "trip-42-hotel-attempt-1"
    assert booking["status"] == "confirmed"
    assert "failure" not in booking
    assert booking["offer"] == hotel
    created = datetime.fromisoformat(booking["createdAt"])
    assert created <= datetime.fromisoformat(booking["updatedAt"])
    assert created <= datetime.now(UTC)
    assert control.state()["counts"] == {
        "offers": control.state()["counts"]["offers"],
        "bookings": 1,
        "idempotency_records": 1,
        "faults": 0,
    }


def test_accepted_booking_can_be_read_by_id_and_by_reference(
    api: Api, hotel: dict[str, Any]
) -> None:
    """Contract (getBookingByReference): "Read the caller's accepted booking by
    clientReference, including pending records."

    Contract (getBookingByReference): "Lookups are consistent with committed accepted
    bookings."
    """
    created = api.create_booking(booking_body(hotel, "trip/42 hotel #1"), "intent-1").json()

    by_id = api.get_booking(created["id"])
    by_reference = api.http.get("/bookings/by-reference/trip%2F42%20hotel%20%231")
    api.contract.check_response("getBookingByReference", by_reference)

    assert by_id.status_code == 200
    assert by_reference.status_code == 200
    assert by_id.json() == created == by_reference.json()


def test_lookup_of_unknown_reference_is_404(api: Api) -> None:
    """Contract (getBookingByReference): "A 404 means no visible accepted record exists at
    lookup time; an in-flight create may still complete later."
    """
    response = api.by_reference("never-booked")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_identical_retry_returns_the_same_booking_with_200(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "An identical request with that key returns the same booking's current
    state with 200, even if the quote has since expired or changed."
    """
    body = booking_body(hotel, "trip-1-hotel")
    first = api.create_booking(body, "intent-1")

    replay = api.create_booking(body, "intent-1")

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert len(control.bookings()) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"price": "999.00"},
        {"valid_for_seconds": -60},
        {"available": False},
        {"price": "1.00", "available": False, "valid_for_seconds": -60},
    ],
    ids=["price changed", "quote expired", "sold out", "everything changed"],
)
def test_replay_ignores_later_changes_of_the_quote(
    api: Api, control: Control, hotel: dict[str, Any], change: dict[str, Any]
) -> None:
    """Contract: "Before checking current offer terms, resolve any existing Idempotency-Key
    for the caller."

    Contract: "An identical request with that key returns the same booking's current state
    with 200, even if the quote has since expired or changed."
    """
    body = booking_body(hotel, "trip-1-hotel")
    first = api.create_booking(body, "intent-1")
    control.patch_offer(hotel["id"], **change)

    replay = api.create_booking(body, "intent-1")

    assert replay.status_code == 200
    assert replay.json() == first.json()
    assert replay.json()["offer"] == hotel, "the snapshot keeps the accepted terms"
    assert len(control.bookings()) == 1


def test_property_order_does_not_make_a_body_different(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "The same key with a different semantic request body returns 409
    IDEMPOTENCY_CONFLICT; JSON property ordering does not make a body different."
    """
    body = booking_body(hotel, "trip-1-hotel")
    first = api.create_booking(body, "intent-1")

    reordered_price = dict(reversed(list(body["expectedPrice"].items())))
    reordered = dict(reversed(list({**body, "expectedPrice": reordered_price}.items())))
    assert list(reordered) != list(body)
    spaced = json.dumps(reordered, indent=4)
    replay = api.create_booking_raw(spaced, "intent-1")

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert len(control.bookings()) == 1


@pytest.mark.parametrize(
    "difference",
    [
        {"clientReference": "trip-1-hotel-other"},
        {"offerId": "offer-hotel-004"},
        {"expectedOfferRevision": "quote-hotel-001-v999"},
        {"expectedPrice": {"amount": "421.00", "currency": "USD"}},
    ],
    ids=["clientReference", "offerId", "expectedOfferRevision", "expectedPrice"],
)
def test_same_key_with_a_different_body_is_an_idempotency_conflict(
    api: Api, control: Control, hotel: dict[str, Any], difference: dict[str, Any]
) -> None:
    """Contract: "The same key with a different semantic request body returns 409
    IDEMPOTENCY_CONFLICT; JSON property ordering does not make a body different."

    The different body is also sent with its properties reordered, so only the semantic
    difference can explain the conflict.
    """
    body = booking_body(hotel, "trip-1-hotel")
    first = api.create_booking(body, "intent-1")
    different = dict(reversed(list({**body, **difference}.items())))

    response = api.create_booking(different, "intent-1")

    assert response.status_code == 409
    assert response.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert [b["booking"]["id"] for b in control.bookings()] == [first.json()["id"]]
    # The original request still replays after the conflict.
    assert api.create_booking(body, "intent-1").status_code == 200


def test_new_key_with_an_accepted_reference_is_a_reference_conflict(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "A new key with a clientReference already associated with an accepted
    request returns 409 REFERENCE_CONFLICT; it never creates another booking for that
    reference."
    """
    body = booking_body(hotel, "trip-1-hotel")
    first = api.create_booking(body, "intent-1")
    other_offer = api.get_offer("offer-hotel-004").json()

    same_body = api.create_booking(body, "intent-2")
    other_body = api.create_booking(booking_body(other_offer, "trip-1-hotel"), "intent-3")

    for response in (same_body, other_body):
        assert response.status_code == 409
        assert response.json()["code"] == "REFERENCE_CONFLICT"
    assert [b["booking"]["id"] for b in control.bookings()] == [first.json()["id"]]
    assert api.by_reference("trip-1-hotel").json()["id"] == first.json()["id"]
    assert control.state()["counts"]["idempotency_records"] == 1


def test_reference_conflict_is_reported_even_when_the_quote_has_changed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Keep clientReference unique for the lifetime of the mock dataset."

    The reference check comes before the offer checks: a stale quote on a reused reference
    is reported as REFERENCE_CONFLICT, which tells the caller a booking already exists.
    """
    body = booking_body(hotel, "trip-1-hotel")
    api.create_booking(body, "intent-1")
    control.patch_offer(hotel["id"], price="999.00")

    response = api.create_booking(body, "intent-2")

    assert response.status_code == 409
    assert response.json()["code"] == "REFERENCE_CONFLICT"


def test_mismatched_price_is_offer_changed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Expired quotes or mismatched revision/price return 409 OFFER_CHANGED;
    unavailable offers return 409 OFFER_UNAVAILABLE."
    """
    body = {
        **booking_body(hotel, "trip-1-hotel"),
        "expectedPrice": {"amount": "419.99", "currency": "USD"},
    }

    response = api.create_booking(body, "intent-1")

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"
    assert control.bookings() == []


def test_mismatched_revision_is_offer_changed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Expired quotes or mismatched revision/price return 409 OFFER_CHANGED;
    unavailable offers return 409 OFFER_UNAVAILABLE."
    """
    body = {**booking_body(hotel, "trip-1-hotel"), "expectedOfferRevision": "quote-hotel-001-v0"}

    response = api.create_booking(body, "intent-1")

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"
    assert control.bookings() == []


def test_price_change_after_review_is_offer_changed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "For a new request, atomically compare expectedOfferRevision and
    expectedPrice against the current offer, check validUntil has not passed, and check
    availability."
    """
    control.patch_offer(hotel["id"], price="450.00")

    stale = api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-1")
    assert stale.status_code == 409
    assert stale.json()["code"] == "OFFER_CHANGED"

    # Old revision with the new price is still a mismatch: both must match.
    half_updated = {
        **booking_body(hotel, "trip-1-hotel"),
        "expectedPrice": {"amount": "450.00", "currency": "USD"},
    }
    assert api.create_booking(half_updated, "intent-1").json()["code"] == "OFFER_CHANGED"
    assert control.bookings() == []

    # After reviewing the latest offer, the same key and reference are accepted.
    latest = api.get_offer(hotel["id"]).json()
    assert latest["price"]["amount"] == "450.00"
    accepted = api.create_booking(booking_body(latest, "trip-1-hotel"), "intent-1")
    assert accepted.status_code == 201
    assert accepted.json()["offer"]["price"]["amount"] == "450.00"


def test_expired_quote_is_offer_changed(api: Api, control: Control, hotel: dict[str, Any]) -> None:
    """Schema, Offer.validUntil: "Quote expires at this instant; a new acceptance at or
    after it must be rejected."

    The request names the current revision and price, so only the passed validUntil can
    explain the rejection.
    """
    expired = control.patch_offer(hotel["id"], valid_for_seconds=0)
    assert datetime.fromisoformat(expired["validUntil"]) <= datetime.now(UTC)

    response = api.create_booking(booking_body(expired, "trip-1-hotel"), "intent-1")

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_CHANGED"
    assert control.bookings() == []

    refreshed = api.get_offer(hotel["id"]).json()
    assert (
        api.create_booking(booking_body(refreshed, "trip-1-hotel"), "intent-1").status_code == 201
    )


def test_unavailable_offer_is_offer_unavailable(api: Api, control: Control) -> None:
    """Contract: "Expired quotes or mismatched revision/price return 409 OFFER_CHANGED;
    unavailable offers return 409 OFFER_UNAVAILABLE."
    """
    sold_out = api.get_offer("offer-hotel-007").json()
    assert sold_out["available"] is False

    response = api.create_booking(booking_body(sold_out, "trip-1-suite"), "intent-1")

    assert response.status_code == 409
    assert response.json()["code"] == "OFFER_UNAVAILABLE"
    assert control.bookings() == []


def test_offer_that_became_unavailable_is_rejected(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Expired quotes or mismatched revision/price return 409 OFFER_CHANGED;
    unavailable offers return 409 OFFER_UNAVAILABLE."

    Becoming unavailable bumps the revision, so the stale quote is OFFER_CHANGED and the
    re-read quote is OFFER_UNAVAILABLE.
    """
    current = control.patch_offer(hotel["id"], available=False)

    stale = api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-1")
    informed = api.create_booking(booking_body(current, "trip-1-hotel"), "intent-1")

    assert stale.json()["code"] == "OFFER_CHANGED"
    assert informed.status_code == 409
    assert informed.json()["code"] == "OFFER_UNAVAILABLE"
    assert control.bookings() == []


def test_unknown_offer_is_404_and_creates_nothing(api: Api, control: Control) -> None:
    """Response NotFound: "No visible record exists for the supplied identifier at lookup
    time."
    """
    body = {
        "clientReference": "trip-1-ghost",
        "offerId": "offer-does-not-exist",
        "expectedOfferRevision": "quote-ghost-v1",
        "expectedPrice": {"amount": "1.00", "currency": "USD"},
    }

    response = api.create_booking(body, "intent-1")

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    assert control.bookings() == []


def test_rejection_binds_neither_the_key_nor_the_reference(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Rejection does not create a booking."

    Response Conflict: "Booking not created: OFFER_CHANGED, OFFER_UNAVAILABLE,
    IDEMPOTENCY_CONFLICT, or REFERENCE_CONFLICT."

    After a rejection the same key may carry a different body (no IDEMPOTENCY_CONFLICT) and
    the same reference may be used with another key (no REFERENCE_CONFLICT).
    """
    wrong = {
        **booking_body(hotel, "trip-1-hotel"),
        "expectedPrice": {"amount": "1.00", "currency": "USD"},
    }
    rejected = api.create_booking(wrong, "intent-1")
    assert rejected.status_code == 409
    state = control.state()
    assert state["bookings"] == []
    assert state["counts"]["idempotency_records"] == 0
    assert api.by_reference("trip-1-hotel").status_code == 404

    same_key_new_body = api.create_booking(booking_body(hotel, "trip-1-hotel-b"), "intent-1")
    same_reference_new_key = api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-2")

    assert same_key_new_body.status_code == 201
    assert same_reference_new_key.status_code == 201


INVALID_BOOKINGS: list[tuple[str, dict[str, Any]]] = [
    ("missing clientReference", {"clientReference": ...}),
    ("missing expectedPrice", {"expectedPrice": ...}),
    ("empty clientReference", {"clientReference": ""}),
    ("overlong clientReference", {"clientReference": "r" * 129}),
    ("empty revision", {"expectedOfferRevision": ""}),
    ("numeric amount", {"expectedPrice": {"amount": 420.0, "currency": "USD"}}),
    ("one decimal", {"expectedPrice": {"amount": "420.0", "currency": "USD"}}),
    ("leading zero", {"expectedPrice": {"amount": "0420.00", "currency": "USD"}}),
    ("negative amount", {"expectedPrice": {"amount": "-420.00", "currency": "USD"}}),
    ("other currency", {"expectedPrice": {"amount": "420.00", "currency": "EUR"}}),
    ("missing currency", {"expectedPrice": {"amount": "420.00"}}),
    ("extra money property", {"expectedPrice": {"amount": "420.00", "currency": "USD", "x": 1}}),
    ("null offerId", {"offerId": None}),
    ("additional property", {"travelers": 2}),
]


@pytest.mark.parametrize(
    ("reason", "override"), INVALID_BOOKINGS, ids=[r for r, _ in INVALID_BOOKINGS]
)
def test_invalid_booking_bodies_are_400_and_create_nothing(
    api: Api, control: Control, hotel: dict[str, Any], reason: str, override: dict[str, Any]
) -> None:
    """Contract: "400, 401, 429, and 503 responses do not create a new booking."

    Every case here is also invalid under the CreateBookingRequest schema of the contract.
    """
    body = {**booking_body(hotel, "trip-1-hotel"), **override}
    body = {key: value for key, value in body.items() if value is not ...}
    assert not api.contract.is_valid("CreateBookingRequest", body), reason

    response = api.create_booking(body, "intent-1")

    assert response.status_code == 400, reason
    assert response.json()["code"] == "BAD_REQUEST"
    assert control.bookings() == []
    # The key was not bound by the rejected request.
    assert api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-1").status_code == 201


def test_amount_with_trailing_newline_is_rejected(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Schema, Money.amount: "Nonnegative decimal amount in major currency units, encoded as
    a string with exactly two fractional digits."

    JSON Schema patterns are ECMA-262 regular expressions, where ``$`` only matches at the
    very end. Python's ``re`` (and therefore the jsonschema package) also lets ``$`` match
    before a final newline, so this case cannot be cross-checked with the test validator.
    """
    body = {
        **booking_body(hotel, "trip-1-hotel"),
        "expectedPrice": {"amount": "420.00\n", "currency": "USD"},
    }

    response = api.create_booking(body, "intent-1")

    assert response.status_code == 400
    assert control.bookings() == []


@pytest.mark.parametrize("key", [None, "k" * 129], ids=["missing", "too long"])
def test_idempotency_key_header_is_required_and_bounded(
    api: Api, control: Control, hotel: dict[str, Any], key: str | None
) -> None:
    """Parameter Idempotency-Key: "Stable key for one booking intent. Reuse for retries of
    the identical request. Scoped to the authenticated caller; retained at least seven
    days."
    """
    response = api.create_booking(booking_body(hotel, "trip-1-hotel"), key)

    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"
    assert control.bookings() == []
    assert api.create_booking(booking_body(hotel, "trip-1-hotel"), "k" * 128).status_code == 201


def test_booking_snapshot_and_total_are_immutable(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Booking totals and accepted offer snapshots are immutable; only a pending
    booking's outcome and updatedAt may change."

    Schema, Booking: "Their validUntil describes the original quote, not the lifetime of a
    confirmed booking."
    """
    created = api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-1").json()

    control.patch_offer(hotel["id"], price="999.00", available=False, valid_for_seconds=-60)

    assert api.get_offer(hotel["id"]).json()["price"]["amount"] == "999.00"
    for read in (api.get_booking(created["id"]), api.by_reference("trip-1-hotel")):
        assert read.json() == created
        assert read.json()["offer"]["price"] == {"amount": "420.00", "currency": "USD"}
        assert read.json()["offer"]["validUntil"] == hotel["validUntil"]


def test_booking_does_not_consume_the_offer(api: Api, hotel: dict[str, Any]) -> None:
    """Contract (getOffer): "No inventory hold or booking is created."

    Reading chosen: the mock has no inventory, so an accepted booking leaves the offer and
    its revision unchanged and a different booking intent can accept it again.
    """
    api.create_booking(booking_body(hotel, "trip-1-hotel"), "intent-1")

    assert api.get_offer(hotel["id"]).json() == hotel
    assert api.create_booking(booking_body(hotel, "trip-2-hotel"), "intent-2").status_code == 201


def test_supplier_modes_apply_to_create_booking_and_create_nothing(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "400, 401, 429, and 503 responses do not create a new booking." """
    body = booking_body(hotel, "trip-1-hotel")

    control.set_supplier("supplier-a", "unavailable")
    assert api.create_booking(body, "intent-1").status_code == 503

    control.set_supplier("supplier-a", "rate_limited", retry_after=4)
    limited = api.create_booking(body, "intent-1")
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "4"

    control.set_supplier("supplier-a", "timeout", latency_ms=200)
    assert api.create_booking(body, "intent-1").status_code == 503

    state = control.state()
    assert state["bookings"] == []
    assert state["counts"]["idempotency_records"] == 0

    control.set_supplier("supplier-a", "ok")
    assert api.create_booking(body, "intent-1").status_code == 201
