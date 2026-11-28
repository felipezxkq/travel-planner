"""Control-API faults: every kind, on the operations where it matters."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from tests.support import HOTEL_SEARCH, Api, Control, booking_body


def _calls(api: Api, hotel: dict[str, Any]) -> dict[str, Callable[[], httpx.Response]]:
    """One valid request per contract operation."""
    return {
        "searchOffers": lambda: api.search(HOTEL_SEARCH),
        "getOffer": lambda: api.get_offer(hotel["id"]),
        "createBooking": lambda: api.create_booking(booking_body(hotel, "trip-9"), "key-9"),
        "getBookingByReference": lambda: api.by_reference("trip-1-hotel"),
        "getBooking": lambda: api.get_booking("booking-unknown"),
    }


OPERATION_IDS = ["searchOffers", "getOffer", "createBooking", "getBookingByReference", "getBooking"]


@pytest.mark.parametrize("operation", OPERATION_IDS)
def test_error_503_fault_rejects_one_request_of_that_operation(
    api: Api, control: Control, hotel: dict[str, Any], operation: str
) -> None:
    """Response Unavailable: "The requested provider operation is temporarily unavailable."

    Contract: "400, 401, 429, and 503 responses do not create a new booking."
    """
    api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1")
    calls = _calls(api, hotel)
    control.add_fault(operation, "error_503")

    failed = calls[operation]()

    assert failed.status_code == 503
    assert failed.json()["code"] == "PROVIDER_UNAVAILABLE"
    assert len(control.bookings()) == 1, "the rejected request created nothing"
    assert control.state()["faults"] == []
    # One-shot: the next request of the same operation is served normally.
    assert calls[operation]().status_code in (200, 201, 404)


@pytest.mark.parametrize("operation", OPERATION_IDS)
def test_error_429_fault_answers_with_retry_after(
    api: Api, control: Control, hotel: dict[str, Any], operation: str
) -> None:
    """Response RateLimited: "The provider rate limit was reached."

    Response RateLimited, Retry-After: "Whole seconds to wait before another request."
    """
    control.add_fault(operation, "error_429", retry_after=9)

    limited = _calls(api, hotel)[operation]()

    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMITED"
    assert limited.headers["Retry-After"] == "9"
    assert control.bookings() == []


def test_rejecting_faults_do_not_bind_the_idempotency_key(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "400, 401, 429, and 503 responses do not create a new booking." """
    body = booking_body(hotel, "trip-1-hotel")
    control.add_fault("createBooking", "error_503")
    control.add_fault("createBooking", "error_429")

    assert api.create_booking(body, "key-1").status_code == 503
    assert api.create_booking(body, "key-1").status_code == 429
    state = control.state()
    assert state["bookings"] == []
    assert state["counts"]["idempotency_records"] == 0

    retried = api.create_booking(body, "key-1")
    assert retried.status_code == 201, "the retry is a first acceptance, not a replay"


def test_faults_are_a_fifo_queue_per_operation(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Control API only: faults are one-shot, consumed oldest first, per operation."""
    control.add_fault("getOffer", "error_503", count=2)
    queued = control.add_fault("getOffer", "error_429")
    assert [(f["kind"], f["remaining"]) for f in queued["faults"]] == [
        ("error_503", 2),
        ("error_429", 1),
    ]
    assert control.state()["counts"]["faults"] == 3

    # Another operation is not affected and consumes nothing.
    assert api.search(HOTEL_SEARCH).status_code == 200

    statuses = [api.get_offer(hotel["id"]).status_code for _ in range(4)]
    assert statuses == [503, 503, 429, 200]


def test_faults_are_not_consumed_by_unauthenticated_requests(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Response Unauthorized: "The provider token is missing or invalid." """
    control.add_fault("getOffer", "error_503")

    anonymous = httpx.get(f"{api.http.base_url}offers/{hotel['id']}")

    assert anonymous.status_code == 401
    assert control.state()["counts"]["faults"] == 1
    assert api.get_offer(hotel["id"]).status_code == 503


def test_clearing_faults_empties_the_queue(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Control API only: DELETE /control/faults drops everything that is queued."""
    control.add_fault("getOffer", "error_503", count=5)
    control.add_fault("createBooking", "garbage_after_commit")

    assert control.clear_faults() == {"cleared": 2}

    assert control.state()["faults"] == []
    assert api.get_offer(hotel["id"]).status_code == 200


def test_delay_fault_slows_the_request_and_then_answers_normally(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getOffer): "Returns current offer terms, including availability, revision,
    and expiry."
    """
    control.add_fault("getOffer", "delay", delay_ms=400)

    started = time.monotonic()
    slow = api.get_offer(hotel["id"])
    slow_elapsed = time.monotonic() - started
    started = time.monotonic()
    fast = api.get_offer(hotel["id"])
    fast_elapsed = time.monotonic() - started

    assert slow.status_code == 200
    assert slow.json() == hotel == fast.json()
    assert slow_elapsed >= 0.4
    assert fast_elapsed < 0.3


def test_stall_after_commit_loses_the_response_but_keeps_the_booking(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Accepted bookings remain available through booking lookup and idempotent
    replay even when the create response is not received."

    Contract: "A transport failure or missing response is not proof of rejection."
    """
    body = booking_body(hotel, "trip-1-hotel")
    control.add_fault("createBooking", "stall_after_commit", delay_ms=1500)

    with pytest.raises(httpx.ReadTimeout):
        api.create_booking(body, "key-1", timeout=0.3)

    # The response never arrived, yet the booking was committed before the stall.
    found = api.by_reference("trip-1-hotel")
    assert found.status_code == 200
    assert found.json()["status"] == "confirmed"
    replay = api.create_booking(body, "key-1")
    assert replay.status_code == 200
    assert replay.json() == found.json()
    assert api.get_booking(found.json()["id"]).json() == found.json()
    assert len(control.bookings()) == 1


def test_stalled_request_does_not_freeze_other_requests(
    api: Api, api_b: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getBookingByReference): "A 404 means no visible accepted record exists at
    lookup time; an in-flight create may still complete later."

    While one create is stalled before it starts (delay fault), lookups are served at once
    and report 404; the create then completes and the record appears.
    """
    body = booking_body(hotel, "trip-1-hotel")
    control.add_fault("createBooking", "delay", delay_ms=1000)
    result: list[httpx.Response] = []
    worker = threading.Thread(target=lambda: result.append(api_b.create_booking(body, "key-1")))
    worker.start()
    time.sleep(0.3)

    started = time.monotonic()
    in_flight = api_b.by_reference("trip-1-hotel")
    other = api.get_offer(hotel["id"])
    elapsed = time.monotonic() - started

    assert in_flight.status_code == 404
    assert other.status_code == 200
    assert elapsed < 0.5, "requests are not queued behind the stalled one"
    worker.join(timeout=10)
    assert result[0].status_code == 201
    assert api_b.by_reference("trip-1-hotel").json()["id"] == result[0].json()["id"]


def test_garbage_after_commit_answers_500_but_keeps_the_booking(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Accepted bookings remain available through booking lookup and idempotent
    replay even when the create response is not received."

    The 500 body is deliberately outside the contract, so it is requested without the
    contract-checking client.
    """
    body = booking_body(hotel, "trip-1-hotel")
    control.add_fault("createBooking", "garbage_after_commit")

    garbage = api.http.post("/bookings", json=body, headers={"Idempotency-Key": "key-1"})

    assert garbage.status_code == 500
    assert garbage.headers["content-type"].startswith("text/html")
    assert not api.contract.is_valid("Booking", garbage.text)
    assert not api.contract.is_valid("Error", garbage.text)
    found = api.by_reference("trip-1-hotel")
    assert found.status_code == 200
    replay = api.create_booking(body, "key-1")
    assert replay.status_code == 200
    assert replay.json() == found.json()
    assert len(control.bookings()) == 1


def test_after_commit_faults_also_cover_rejected_creates(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Rejection does not create a booking."

    A garbage answer hides a rejection just as it hides an acceptance; reconciliation by
    reference is what tells them apart.
    """
    wrong = {
        **booking_body(hotel, "trip-1-hotel"),
        "expectedPrice": {"amount": "1.00", "currency": "USD"},
    }
    control.add_fault("createBooking", "garbage_after_commit")

    garbage = api.http.post("/bookings", json=wrong, headers={"Idempotency-Key": "key-1"})

    assert garbage.status_code == 500
    assert api.by_reference("trip-1-hotel").status_code == 404
    assert control.bookings() == []


def test_stall_after_commit_on_a_read_delays_only_the_answer(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getBooking): "Return 404 for missing or nonvisible records." """
    created = api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1").json()
    control.add_fault("getBooking", "stall_after_commit", delay_ms=300)

    started = time.monotonic()
    response = api.get_booking(created["id"])

    assert time.monotonic() - started >= 0.3
    assert response.status_code == 200
    assert response.json() == created


def test_slow_supplier_delays_the_search_without_failing_it(api: Api, control: Control) -> None:
    """Contract: "Partial results use 200 with partial=true and warnings for failed
    suppliers."

    A supplier in mode ok with latency is slow but succeeds; a supplier in mode timeout
    stalls for its latency and then counts as failed with PROVIDER_TIMEOUT.
    """
    control.set_supplier("supplier-a", "ok", latency_ms=300)
    started = time.monotonic()
    complete = api.search(HOTEL_SEARCH)
    assert time.monotonic() - started >= 0.3
    assert complete.json()["partial"] is False

    control.set_supplier("supplier-b", "timeout", latency_ms=500)
    started = time.monotonic()
    partial = api.search(HOTEL_SEARCH)
    elapsed = time.monotonic() - started
    assert 0.5 <= elapsed < 0.8, "suppliers are queried side by side: the slowest one decides"
    assert partial.json()["partial"] is True
    assert partial.json()["warnings"][0]["code"] == "PROVIDER_TIMEOUT"
