"""The control API (not part of the contract): shapes, validation and state."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from tests.support import CALLER_A, Api, Contract, Control, LiveMock, booking_body


def test_state_reports_suppliers_faults_counts_and_all_bookings(
    api: Api, api_b: Api, control: Control, contract: Contract, hotel: dict[str, Any]
) -> None:
    """Control API only: /control/state shows every caller's bookings in contract shape."""
    api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1")
    api_b.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1")
    control.set_supplier("supplier-b", "rate_limited", retry_after=5)
    control.add_fault("getOffer", "delay", delay_ms=10, count=2)

    state = control.state()

    assert [s["provider_id"] for s in state["suppliers"]] == [
        "supplier-a",
        "supplier-b",
        "supplier-c",
    ]
    assert state["suppliers"][1] == {
        "provider_id": "supplier-b",
        "name": "Supplier B",
        "categories": ["transport", "accommodation"],
        "mode": "rate_limited",
        "latency_ms": 0,
        "retry_after": 5,
    }
    assert state["faults"] == [
        {
            "id": state["faults"][0]["id"],
            "operation": "getOffer",
            "kind": "delay",
            "remaining": 2,
            "delay_ms": 10,
            "retry_after": 1,
        }
    ]
    assert state["counts"] == {"offers": 37, "bookings": 2, "idempotency_records": 2, "faults": 2}
    assert state["booking_outcome"]["mode"] == "confirmed"
    assert len(state["bookings"]) == 2
    mine = next(b for b in state["bookings"] if b["caller"] == CALLER_A)
    assert mine["idempotency_key"] == "key-1"
    assert mine["request"] == booking_body(hotel, "trip-1-hotel")
    for entry in state["bookings"]:
        contract.validate("Booking", entry["booking"])


def test_patch_offer_returns_the_offer_in_contract_shape(
    control: Control, contract: Contract
) -> None:
    """Control API only: PATCH /control/offers/{offerId} answers with a contract Offer."""
    patched = control.patch_offer("offer-hotel-001", price="450.00")

    contract.validate("Offer", patched)
    assert patched["price"] == {"amount": "450.00", "currency": "USD"}
    assert patched["revision"] == "quote-hotel-001-v2"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/control/suppliers/supplier-a", {"mode": "exploded"}),
        ("PUT", "/control/suppliers/supplier-a", {"mode": "ok", "latency_ms": -1}),
        ("PUT", "/control/suppliers/supplier-a", {"mode": "rate_limited", "retry_after": 0}),
        ("PUT", "/control/suppliers/supplier-a", {"mode": "ok", "extra": 1}),
        ("PATCH", "/control/offers/offer-hotel-001", {}),
        ("PATCH", "/control/offers/offer-hotel-001", {"price": "450"}),
        ("PATCH", "/control/offers/offer-hotel-001", {"price": 450.0}),
        ("PATCH", "/control/offers/offer-hotel-001", {"available": "yes"}),
        ("POST", "/control/faults", {"operation": "deleteBooking", "kind": "delay"}),
        ("POST", "/control/faults", {"operation": "getOffer", "kind": "explode"}),
        ("POST", "/control/faults", {"operation": "getOffer", "kind": "delay", "count": 0}),
        ("PUT", "/control/booking-outcome", {"mode": "unknown"}),
        ("PUT", "/control/booking-outcome", {"mode": "pending", "resolve_after_ms": 10}),
        ("POST", "/control/bookings/booking-x/resolve", {"status": "pending"}),
    ],
)
def test_control_api_rejects_invalid_bodies_with_the_envelope(
    mock: LiveMock, control: Control, method: str, path: str, body: dict[str, Any]
) -> None:
    """Control API only: validation errors are 400 with {code, message, request_id}."""
    response = httpx.request(method, mock.control_url + path, json=body)

    assert response.status_code == 400
    error = response.json()
    assert error["code"] == "BAD_REQUEST"
    assert error["request_id"]
    assert error["details"]["errors"]


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/control/suppliers/supplier-zzz", {"mode": "ok"}),
        ("PATCH", "/control/offers/offer-missing", {"available": False}),
        ("POST", "/control/bookings/booking-missing/resolve", {"status": "failed"}),
        ("GET", "/control/nothing", None),
    ],
)
def test_control_api_answers_404_for_unknown_targets(
    mock: LiveMock, control: Control, method: str, path: str, body: dict[str, Any] | None
) -> None:
    """Control API only: unknown suppliers, offers and bookings are 404."""
    response = httpx.request(method, mock.control_url + path, json=body)

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_control_port_needs_no_token_and_does_not_serve_the_contract(mock: LiveMock) -> None:
    """Control API only: it has no authentication and no /v1 routes."""
    assert httpx.get(mock.control_url + "/control/state").status_code == 200
    assert httpx.get(mock.control_url + "/healthz").json() == {"status": "ok"}
    assert httpx.get(mock.public_root + "/healthz").json() == {"status": "ok"}
    assert httpx.get(mock.control_url + "/v1/offers/offer-hotel-001").status_code == 404
