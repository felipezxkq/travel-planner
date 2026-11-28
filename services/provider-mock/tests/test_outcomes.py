"""Booking outcomes: pending, confirmed, failed, and their transitions."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

import pytest

from tests.support import Api, Control, booking_body


def _create(api: Api, hotel: dict[str, Any], reference: str = "trip-1-hotel") -> dict[str, Any]:
    response = api.create_booking(booking_body(hotel, reference), f"key-{reference}")
    assert response.status_code == 201
    booking: dict[str, Any] = response.json()
    return booking


def _immutable_part(booking: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in booking.items() if k not in ("status", "failure", "updatedAt")}


def test_accepted_booking_may_be_confirmed_pending_or_failed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "An accepted booking may be pending, confirmed, or failed."

    Schema, Booking: "A failed booking includes failure; pending and confirmed bookings omit
    it."
    """
    confirmed = _create(api, hotel, "trip-confirmed")
    control.set_outcome("pending")
    pending = _create(api, hotel, "trip-pending")
    control.set_outcome("failed", failure_code="NO_ROOMS", failure_message="No rooms left.")
    failed = _create(api, hotel, "trip-failed")

    assert confirmed["status"] == "confirmed"
    assert "failure" not in confirmed
    assert pending["status"] == "pending"
    assert "failure" not in pending
    assert failed["status"] == "failed"
    assert failed["failure"] == {"code": "NO_ROOMS", "message": "No rooms left."}
    assert len(control.bookings()) == 3


def test_failed_acceptance_is_replayed_as_failed(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "A failed accepted request is replayed as failed rather than creating a
    replacement."
    """
    control.set_outcome("failed")
    failed = _create(api, hotel)
    control.set_outcome("confirmed")

    replay = api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-trip-1-hotel")
    new_key = api.create_booking(booking_body(hotel, "trip-1-hotel"), "another-key")

    assert replay.status_code == 200
    assert replay.json() == failed
    assert replay.json()["status"] == "failed"
    assert new_key.status_code == 409
    assert new_key.json()["code"] == "REFERENCE_CONFLICT"
    assert len(control.bookings()) == 1


def test_pending_booking_is_visible_in_lookups(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getBookingByReference): "Read the caller's accepted booking by
    clientReference, including pending records."
    """
    control.set_outcome("pending")
    pending = _create(api, hotel)

    assert api.by_reference("trip-1-hotel").json() == pending
    assert api.get_booking(pending["id"]).json()["status"] == "pending"
    # Without a schedule the booking stays pending until it is resolved through the control API.
    time.sleep(0.2)
    assert api.get_booking(pending["id"]).json() == pending


@pytest.mark.parametrize("outcome", ["confirmed", "failed"])
def test_pending_booking_is_resolved_manually(
    api: Api, control: Control, hotel: dict[str, Any], outcome: str
) -> None:
    """Contract: "Pending may transition to confirmed or failed; terminal outcomes do not
    reverse."

    Contract: "Booking totals and accepted offer snapshots are immutable; only a pending
    booking's outcome and updatedAt may change."
    """
    control.set_outcome("pending")
    pending = _create(api, hotel)

    resolved = control.resolve(pending["id"], outcome, failure_code="SUPPLIER_DECLINED")
    assert resolved.status_code == 200

    after = api.get_booking(pending["id"]).json()
    assert after["status"] == outcome
    assert ("failure" in after) == (outcome == "failed")
    if outcome == "failed":
        assert after["failure"]["code"] == "SUPPLIER_DECLINED"
    assert _immutable_part(after) == _immutable_part(pending)
    assert datetime.fromisoformat(after["updatedAt"]) >= datetime.fromisoformat(
        pending["updatedAt"]
    )
    assert api.by_reference("trip-1-hotel").json() == after
    replay = api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-trip-1-hotel")
    assert replay.status_code == 200
    assert replay.json() == after


@pytest.mark.parametrize("outcome", ["confirmed", "failed"])
def test_pending_booking_resolves_on_schedule(
    api: Api, control: Control, hotel: dict[str, Any], outcome: str
) -> None:
    """Contract (getBooking): "Pending records may transition to confirmed or failed;
    terminal outcomes do not reverse."

    Schema, Booking.updatedAt: "Most recent outcome change; not before createdAt."
    """
    control.set_outcome(
        "pending", resolve_to=outcome, resolve_after_ms=400, failure_message="Declined late."
    )
    pending = _create(api, hotel)
    assert pending["status"] == "pending"
    assert api.get_booking(pending["id"]).json()["status"] == "pending"

    time.sleep(0.5)
    after = api.by_reference("trip-1-hotel").json()

    assert after["status"] == outcome
    if outcome == "failed":
        assert after["failure"]["message"] == "Declined late."
    else:
        assert "failure" not in after
    assert _immutable_part(after) == _immutable_part(pending)
    elapsed = datetime.fromisoformat(after["updatedAt"]) - datetime.fromisoformat(
        after["createdAt"]
    )
    assert elapsed.total_seconds() == pytest.approx(0.4, abs=0.001)
    # Reading again does not move updatedAt: the transition happened once.
    time.sleep(0.05)
    assert api.get_booking(pending["id"]).json() == after


@pytest.mark.parametrize("terminal", ["confirmed", "failed"])
def test_terminal_outcomes_never_reverse(
    api: Api, control: Control, hotel: dict[str, Any], terminal: str
) -> None:
    """Contract: "Pending may transition to confirmed or failed; terminal outcomes do not
    reverse."
    """
    control.set_outcome(terminal)
    booking = _create(api, hotel)
    assert booking["status"] == terminal

    for attempt in ("confirmed", "failed"):
        refused = control.resolve(booking["id"], attempt)
        assert refused.status_code == 409
        assert refused.json()["code"] == "INVALID_TRANSITION"
    # A later change of policy does not touch bookings that were already accepted.
    control.set_outcome("pending", resolve_to="failed", resolve_after_ms=0)

    assert api.get_booking(booking["id"]).json() == booking
    assert api.by_reference("trip-1-hotel").json() == booking


def test_resolved_pending_booking_cannot_be_resolved_again(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getBooking): "Pending records may transition to confirmed or failed;
    terminal outcomes do not reverse."
    """
    control.set_outcome("pending", resolve_to="confirmed", resolve_after_ms=100)
    pending = _create(api, hotel)
    time.sleep(0.2)

    # The schedule already confirmed it, even though nobody has read it since.
    refused = control.resolve(pending["id"], "failed")

    assert refused.status_code == 409
    assert api.get_booking(pending["id"]).json()["status"] == "confirmed"


def test_resolving_an_unknown_booking_is_404(control: Control) -> None:
    """Control API only: there is nothing to resolve."""
    assert control.resolve("booking-missing", "confirmed").status_code == 404
