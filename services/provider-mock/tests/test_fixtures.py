"""The fixture data set itself."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime
from itertools import combinations
from typing import Any

from provider_mock.fixtures import FixtureSet, load_fixtures
from tests.support import Api, Contract


def _fixtures() -> FixtureSet:
    return load_fixtures()


def test_fixtures_cover_all_categories_with_several_suppliers() -> None:
    """Contract, info: "The mock represents multiple logical suppliers and supports
    transportation, accommodation, and activities."

    Contract, info: "Provide data for all three categories and enough suppliers to
    demonstrate partial search results."
    """
    fixtures = _fixtures()

    assert [s.id for s in fixtures.suppliers] == ["supplier-a", "supplier-b", "supplier-c"]
    assert 25 <= len(fixtures.offers) <= 40
    for category in ("transport", "accommodation", "activity"):
        serving = {s.id for s in fixtures.suppliers if category in s.categories}
        with_offers = {o.provider_id for o in fixtures.offers if o.category == category}
        assert len(serving) >= 2, f"{category} needs two suppliers for a partial search"
        assert with_offers == serving
    single_category = [s.id for s in fixtures.suppliers if len(s.categories) == 1]
    assert single_category == ["supplier-c"]


def test_fixtures_use_future_dates_and_documented_locations() -> None:
    """Contract, info: "Fixtures must use future dates or a documented controllable clock so
    validity and expiry scenarios remain reproducible."
    """
    fixtures = _fixtures()

    assert {location.name for location in fixtures.locations} == {
        "Lisbon",
        "Porto",
        "London",
        "Madrid",
    }
    assert {o.destination for o in fixtures.offers} == {"Lisbon", "Porto"}
    assert {o.origin for o in fixtures.offers if o.origin} == {"London", "Madrid"}
    for offer in fixtures.offers:
        starts, ends = (
            datetime.fromisoformat(offer.starts_at),
            datetime.fromisoformat(offer.ends_at),
        )
        assert starts > datetime.now(UTC)
        assert date(2030, 6, 1) <= starts.date() <= ends.date() <= date(2030, 6, 30)
        assert ends > starts
        assert (offer.origin is not None) == (offer.category == "transport")


def test_fixtures_vary_party_sizes_prices_and_availability() -> None:
    """Schema, Offer: "Price is the total for all travelers and the complete offered
    segment, stay, or activity."
    """
    fixtures = _fixtures()

    for category in ("transport", "accommodation", "activity"):
        sizes = {o.travelers for o in fixtures.offers if o.category == category}
        assert {1, 2, 4} <= sizes, category
    assert len({o.price for o in fixtures.offers}) >= 25
    assert [o.id for o in fixtures.offers if not o.available] == ["offer-hotel-007"]
    assert sum(1 for o in fixtures.offers if o.restrictions) >= 20
    assert any(not o.restrictions for o in fixtures.offers)
    assert Counter(o.id for o in fixtures.offers).most_common(1)[0][1] == 1


def test_fixtures_contain_overlapping_activities_on_the_same_day() -> None:
    """Schema, Offer.endsAt: "End instant, including timezone offset; later than
    startsAt."
    """
    activities = [o for o in _fixtures().offers if o.category == "activity"]
    overlapping: list[tuple[str, str]] = []
    for left, right in combinations(activities, 2):
        same_party = (left.destination, left.travelers) == (right.destination, right.travelers)
        left_start = datetime.fromisoformat(left.starts_at)
        right_start = datetime.fromisoformat(right.starts_at)
        if (
            same_party
            and left_start < datetime.fromisoformat(right.ends_at)
            and right_start < datetime.fromisoformat(left.ends_at)
        ):
            overlapping.append((left.id, right.id))

    assert ("offer-activity-001", "offer-activity-002") in overlapping
    assert len(overlapping) >= 2


def test_fixture_offers_match_the_contract_examples(api: Api, contract: Contract) -> None:
    """Contract, info: "Examples use an illustrative clock."

    offer-hotel-001 and offer-transport-001 equal the contract examples in every field
    except validUntil, which follows the real clock.
    """
    examples: dict[str, Any] = contract.spec["components"]["examples"]
    for name in ("AccommodationOffer", "TransportOffer"):
        example = examples[name]["value"]
        served = api.get_offer(example["id"]).json()
        assert {k: v for k, v in served.items() if k != "validUntil"} == {
            k: v for k, v in example.items() if k != "validUntil"
        }


def test_every_fixture_offer_is_a_valid_contract_offer(api: Api, contract: Contract) -> None:
    """Schema, Offer.startsAt: "Start instant, including timezone offset." """
    fixtures = _fixtures()
    for fixture in fixtures.offers:
        served = api.get_offer(fixture.id).json()
        contract.validate("Offer", served)
        assert served["startsAt"] == fixture.starts_at
        assert served["endsAt"] == fixture.ends_at
        assert served["price"]["amount"] == fixture.price
        assert served["available"] is fixture.available
        assert served["revision"] == f"quote-{fixture.id.removeprefix('offer-')}-v1"
