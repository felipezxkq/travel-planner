"""Concurrent createBooking requests against the live server."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from tests.support import TOKEN_A, Api, Contract, Control, LiveMock, booking_body

PARALLEL = 24


def _fire(
    mock: LiveMock, contract: Contract, build: Callable[[int], tuple[str, dict[str, Any]]]
) -> list[httpx.Response]:
    """Send PARALLEL createBooking requests at the same moment, each on its own connection."""
    barrier = threading.Barrier(PARALLEL)

    def send(index: int) -> httpx.Response:
        key, body = build(index)
        headers = {"Authorization": f"Bearer {TOKEN_A}", "Idempotency-Key": key}
        with httpx.Client(base_url=mock.public_url, headers=headers, timeout=30) as client:
            barrier.wait(timeout=30)
            response = client.post("/bookings", json=body)
        contract.check_response("createBooking", response)
        return response

    with ThreadPoolExecutor(max_workers=PARALLEL) as pool:
        return list(pool.map(send, range(PARALLEL)))


def test_concurrent_identical_requests_create_exactly_one_booking(
    mock: LiveMock, contract: Contract, api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "Concurrent identical requests create exactly one booking; the others
    return that same record."
    """
    body = booking_body(hotel, "trip-1-hotel")

    responses = _fire(mock, contract, lambda _index: ("intent-1", body))

    assert Counter(r.status_code for r in responses) == {201: 1, 200: PARALLEL - 1}
    assert len({r.json()["id"] for r in responses}) == 1
    assert len({r.text for r in responses}) == 1, "every caller sees the same record"
    state = control.state()
    assert len(state["bookings"]) == 1
    assert state["bookings"][0]["booking"]["clientReference"] == "trip-1-hotel"
    assert state["counts"]["idempotency_records"] == 1


def test_concurrent_new_keys_for_one_reference_create_exactly_one_booking(
    mock: LiveMock, contract: Contract, api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "A new key with a clientReference already associated with an accepted
    request returns 409 REFERENCE_CONFLICT; it never creates another booking for that
    reference."
    """
    body = booking_body(hotel, "trip-1-hotel")

    responses = _fire(mock, contract, lambda index: (f"intent-{index}", body))

    assert Counter(r.status_code for r in responses) == {201: 1, 409: PARALLEL - 1}
    conflicts = [r.json()["code"] for r in responses if r.status_code == 409]
    assert set(conflicts) == {"REFERENCE_CONFLICT"}
    state = control.state()
    assert len(state["bookings"]) == 1
    assert state["counts"]["idempotency_records"] == 1
    winner = next(r for r in responses if r.status_code == 201)
    assert api.by_reference("trip-1-hotel").json()["id"] == winner.json()["id"]


def test_concurrent_distinct_intents_are_all_accepted(
    mock: LiveMock, contract: Contract, api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract: "A first acceptance returns 201."

    Distinct keys and references never block each other: every intent gets its own booking.
    """
    responses = _fire(
        mock, contract, lambda index: (f"intent-{index}", booking_body(hotel, f"trip-{index}"))
    )

    assert Counter(r.status_code for r in responses) == {201: PARALLEL}
    assert len({r.json()["id"] for r in responses}) == PARALLEL
    assert len(control.bookings()) == PARALLEL
