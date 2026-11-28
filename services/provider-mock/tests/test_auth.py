"""Bearer authentication, caller scoping and the error envelope."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from tests.support import (
    CALLER_A,
    CALLER_B,
    HOTEL_SEARCH,
    TOKEN_A,
    Api,
    Contract,
    Control,
    LiveMock,
    booking_body,
)

OPERATIONS: list[tuple[str, str, str]] = [
    ("searchOffers", "POST", "/offers/search"),
    ("getOffer", "GET", "/offers/offer-hotel-001"),
    ("createBooking", "POST", "/bookings"),
    ("getBookingByReference", "GET", "/bookings/by-reference/some-reference"),
    ("getBooking", "GET", "/bookings/booking-unknown"),
]
BAD_CREDENTIALS: list[dict[str, str]] = [
    {},
    {"Authorization": "Bearer not-a-configured-token"},
    {"Authorization": "Bearer"},
    {"Authorization": f"Basic {TOKEN_A}"},
    {"Authorization": TOKEN_A},
    {"Authorization": f"Bearer {TOKEN_A}x"},
]


@pytest.mark.parametrize(("operation_id", "method", "path"), OPERATIONS)
@pytest.mark.parametrize("headers", BAD_CREDENTIALS)
def test_missing_or_invalid_token_is_401_on_every_operation(
    mock: LiveMock,
    contract: Contract,
    control: Control,
    operation_id: str,
    method: str,
    path: str,
    headers: dict[str, str],
) -> None:
    """Response Unauthorized: "The provider token is missing or invalid."

    Authentication is checked before the body, so an empty POST is still a 401 and not a 400.
    """
    response = httpx.request(method, mock.public_url + path, headers=headers)

    assert response.status_code == 401
    contract.check_response(operation_id, response)
    assert response.json()["code"] == "UNAUTHORIZED"
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert control.state()["counts"]["bookings"] == 0


def test_bearer_scheme_is_case_insensitive(mock: LiveMock, contract: Contract) -> None:
    """Security scheme providerToken: "Service-to-service demo token, for example
    travel-demo-token."
    """
    response = httpx.post(
        mock.public_url + "/offers/search",
        json=HOTEL_SEARCH,
        headers={"Authorization": f"bearer {TOKEN_A}"},
    )
    assert response.status_code == 200
    contract.check_response("searchOffers", response)


def test_bookings_are_visible_only_to_the_caller_that_created_them(
    api: Api, api_b: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract (getBooking): "Only the authenticated caller that created the booking can
    see it."

    Contract (getBooking): "Return 404 for missing or nonvisible records."
    """
    created = api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1")
    assert created.status_code == 201
    booking_id = created.json()["id"]

    assert api.get_booking(booking_id).status_code == 200
    assert api.by_reference("trip-1-hotel").status_code == 200

    hidden = api_b.get_booking(booking_id)
    assert hidden.status_code == 404
    assert hidden.json()["code"] == "NOT_FOUND"
    assert api_b.by_reference("trip-1-hotel").status_code == 404

    assert api.get_booking("booking-does-not-exist").status_code == 404
    assert [b["caller"] for b in control.bookings()] == [CALLER_A]


def test_client_references_and_idempotency_keys_are_scoped_per_caller(
    api: Api, api_b: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract, info: "Booking and reference visibility and idempotency keys are scoped to
    the authenticated caller."

    The second caller reuses both the Idempotency-Key and the clientReference of the first
    caller, with a different body: neither conflicts, and each caller gets its own booking.
    """
    transport = api.get_offer("offer-transport-001").json()

    first = api.create_booking(booking_body(hotel, "shared-reference"), "shared-key")
    second = api_b.create_booking(booking_body(transport, "shared-reference"), "shared-key")

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    assert api.by_reference("shared-reference").json()["offer"]["id"] == "offer-hotel-001"
    assert api_b.by_reference("shared-reference").json()["offer"]["id"] == "offer-transport-001"
    assert sorted(b["caller"] for b in control.bookings()) == sorted([CALLER_A, CALLER_B])

    # Each caller replays its own request with the shared key and gets its own booking back.
    replay = api_b.create_booking(booking_body(transport, "shared-reference"), "shared-key")
    assert replay.status_code == 200
    assert replay.json()["id"] == second.json()["id"]


def test_every_error_carries_a_unique_request_id(api: Api) -> None:
    """Schema, Error.requestId: "Identifier usable to correlate provider diagnostics." """
    request_ids = {api.get_offer("offer-missing").json()["requestId"] for _ in range(5)}
    assert len(request_ids) == 5


def test_unknown_paths_and_methods_still_use_the_error_envelope(
    mock: LiveMock, contract: Contract
) -> None:
    """Schema, Error.message: "Human-readable explanation."

    Framework-level 404 and 405 answers are not operations of the contract, but they keep
    the same Error body so a client never has to parse a second error shape.
    """
    headers = {"Authorization": f"Bearer {TOKEN_A}"}

    unknown = httpx.get(mock.public_url + "/nothing/here", headers=headers)
    assert unknown.status_code == 404
    contract.validate("Error", unknown.json())

    wrong_method = httpx.delete(mock.public_url + "/bookings", headers=headers)
    assert wrong_method.status_code == 405
    assert "POST" in wrong_method.headers["Allow"]
    contract.validate("Error", wrong_method.json())


def test_control_api_is_not_served_on_the_public_port(mock: LiveMock) -> None:
    """Contract, info: "Control endpoints are outside this public contract and application
    workflows must not depend on them."
    """
    headers = {"Authorization": f"Bearer {TOKEN_A}"}
    for path in ("/control/state", "/v1/control/state"):
        assert httpx.get(mock.public_root + path, headers=headers).status_code == 404
    assert httpx.post(mock.public_root + "/control/reset", headers=headers).status_code == 404
