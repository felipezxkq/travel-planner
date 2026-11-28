"""getOffer: current terms, quote refresh, revisions and money strings."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from typing import Any

import pytest

from provider_mock.money import amount_to_cents, cents_to_amount, is_amount
from tests.support import HOTEL_SEARCH, MONEY_PATTERN, Api, Control


def _valid_until(offer: dict[str, Any]) -> datetime:
    return datetime.fromisoformat(offer["validUntil"])


def test_get_offer_returns_current_terms(api: Api) -> None:
    """Contract: "Returns current offer terms, including availability, revision, and
    expiry."
    """
    example = api.contract.spec["components"]["examples"]["TransportOffer"]["value"]

    response = api.get_offer("offer-transport-001")

    assert response.status_code == 200
    offer = response.json()
    for key in example:
        if key != "validUntil":
            assert offer[key] == example[key], key
    assert _valid_until(offer) > datetime.now(UTC)


def test_get_offer_unknown_id_is_404(api: Api) -> None:
    """Response NotFound: "No visible record exists for the supplied identifier at lookup
    time."
    """
    response = api.get_offer("offer-does-not-exist")
    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"

    assert api.get_offer("x" * 129).status_code == 404


def test_get_offer_is_stable_while_the_quote_is_valid(api: Api, control: Control) -> None:
    """Contract: "No inventory hold or booking is created." """
    first = api.get_offer("offer-hotel-001").json()
    second = api.get_offer("offer-hotel-001").json()

    assert first == second
    assert control.state()["counts"]["bookings"] == 0


def test_get_offer_refreshes_a_quote_that_expired_on_the_real_clock(
    api: Api, control: Control
) -> None:
    """Contract: "Refresh an expired quote with a future validUntil and a new revision when
    terms can still be quoted."
    """
    short_lived = control.patch_offer("offer-hotel-001", valid_for_seconds=1)
    still_valid = api.get_offer("offer-hotel-001").json()
    assert still_valid["revision"] == short_lived["revision"]
    assert still_valid["validUntil"] == short_lived["validUntil"]

    time.sleep(max(0.0, (_valid_until(short_lived) - datetime.now(UTC)).total_seconds()) + 0.05)
    refreshed = api.get_offer("offer-hotel-001").json()

    assert refreshed["revision"] != short_lived["revision"]
    assert _valid_until(refreshed) > datetime.now(UTC)
    assert refreshed["price"] == short_lived["price"]
    assert refreshed["available"] is True


def test_get_offer_returns_unavailable_offer_without_refreshing_it(
    api: Api, control: Control
) -> None:
    """Contract: "An unavailable offer may be returned with available=false."

    Terms of a sold-out offer cannot be quoted, so its expired quote keeps its revision.
    """
    assert api.get_offer("offer-hotel-007").json()["available"] is False

    control.patch_offer("offer-hotel-001", available=False)
    expired = control.patch_offer("offer-hotel-001", valid_for_seconds=-60)
    response = api.get_offer("offer-hotel-001")

    assert response.status_code == 200
    assert response.json()["available"] is False
    assert response.json()["revision"] == expired["revision"]
    assert _valid_until(response.json()) < datetime.now(UTC)


@pytest.mark.parametrize(
    "change",
    [{"price": "450.00"}, {"available": False}, {"valid_for_seconds": 120}],
    ids=["price", "availability", "validity deadline"],
)
def test_revision_changes_with_every_change_of_terms(
    api: Api, control: Control, change: dict[str, Any]
) -> None:
    """Contract: "Revision changes whenever the price, availability, schedule, party size,
    or validity deadline changes."
    """
    before = api.get_offer("offer-hotel-001").json()

    control.patch_offer("offer-hotel-001", **change)
    after = api.get_offer("offer-hotel-001").json()

    assert after["revision"] != before["revision"]
    assert after["id"] == before["id"]
    changed = {key for key in before if before[key] != after[key]}
    assert changed - {"revision"}, "a new revision must come with a visible change of terms"


def test_revision_is_kept_when_a_patch_changes_nothing(api: Api, control: Control) -> None:
    """Schema, Offer.revision: "Opaque quote version. Changes with price, availability,
    schedule, party size, or validity deadline."
    """
    before = api.get_offer("offer-hotel-001").json()

    control.patch_offer("offer-hotel-001", price=before["price"]["amount"], available=True)

    assert api.get_offer("offer-hotel-001").json() == before


def test_supplier_modes_apply_to_get_offer(api: Api, control: Control) -> None:
    """Response Unavailable: "The requested provider operation is temporarily unavailable."

    Response RateLimited: "The provider rate limit was reached."
    """
    control.set_supplier("supplier-a", "unavailable")
    assert api.get_offer("offer-hotel-001").status_code == 503
    assert api.get_offer("offer-transport-001").status_code == 200  # supplier-b is fine

    control.set_supplier("supplier-a", "rate_limited", retry_after=3)
    limited = api.get_offer("offer-hotel-001")
    assert limited.status_code == 429
    assert limited.headers["Retry-After"] == "3"

    control.set_supplier("supplier-a", "timeout", latency_ms=300)
    started = time.monotonic()
    timed_out = api.get_offer("offer-hotel-001")
    assert timed_out.status_code == 503
    assert time.monotonic() - started >= 0.3

    control.set_supplier("supplier-a", "ok")
    assert api.get_offer("offer-hotel-001").status_code == 200


def test_all_money_amounts_are_two_decimal_strings(api: Api) -> None:
    """Schema, Money.amount: "Nonnegative decimal amount in major currency units, encoded as
    a string with exactly two fractional digits."
    """
    amounts: list[str] = []
    for category in ("transport", "accommodation", "activity"):
        for destination in ("Lisbon", "Porto"):
            for origin in ("London", "Madrid"):
                for travelers in (1, 2, 4):
                    search = {
                        **HOTEL_SEARCH,
                        "category": category,
                        "destination": destination,
                        "origin": origin,
                        "startsOn": "2030-06-01",
                        "endsOn": "2030-06-30",
                        "travelers": travelers,
                    }
                    for offer in api.search(search).json()["offers"]:
                        assert offer["price"]["currency"] == "USD"
                        amounts.append(offer["price"]["amount"])

    assert len(amounts) >= 25
    assert all(isinstance(a, str) and re.fullmatch(MONEY_PATTERN, a) for a in amounts)
    assert "0.00" in amounts, "the free walk exercises the zero amount"
    assert "75.50" in amounts, "the surf lesson exercises non-zero cents"


def test_patched_price_round_trips_exactly(api: Api, control: Control) -> None:
    """Schema, Money.amount: "Nonnegative decimal amount in major currency units, encoded as
    a string with exactly two fractional digits."

    Amounts that a binary float cannot represent survive unchanged because the mock stores
    integer cents.
    """
    for amount in ("0.00", "0.07", "0.10", "1234567.89", "1000000.00", "0.30"):
        control.patch_offer("offer-hotel-001", price=amount)
        assert api.get_offer("offer-hotel-001").json()["price"]["amount"] == amount


@pytest.mark.parametrize(
    ("amount", "cents"),
    [("0.00", 0), ("0.01", 1), ("0.10", 10), ("420.00", 42000), ("75.50", 7550), ("10.07", 1007)],
)
def test_money_helpers_convert_without_rounding(amount: str, cents: int) -> None:
    """Schema, Money.amount pattern ``^(0|[1-9][0-9]*)\\.[0-9]{2}$`` maps to integer cents."""
    assert amount_to_cents(amount) == cents
    assert cents_to_amount(cents) == amount


@pytest.mark.parametrize(
    "amount", ["420", "420.0", "420.000", "0420.00", "-1.00", "1,00", " 1.00", "1.00\n", ".50", ""]
)
def test_money_helpers_reject_strings_outside_the_contract_pattern(amount: str) -> None:
    """Schema, Money.amount pattern: a trailing newline or a missing digit is not an amount."""
    assert not is_amount(amount)
    with pytest.raises(ValueError, match="not a contract money amount"):
        amount_to_cents(amount)
