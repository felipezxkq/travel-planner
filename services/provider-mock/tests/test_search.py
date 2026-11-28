"""searchOffers: matching, supplier outcomes and request validation."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from tests.support import HOTEL_SEARCH, Api, Control


def _ids(response_json: dict[str, Any]) -> list[str]:
    return [offer["id"] for offer in response_json["offers"]]


def test_complete_search_returns_matching_offers_from_all_suppliers(api: Api) -> None:
    """Contract: "An omitted providerId queries all configured suppliers supporting the
    category."

    Schema, SearchResponse.warnings: "Empty for a complete search; one entry for each failed
    supplier in a partial search."
    """
    response = api.search(HOTEL_SEARCH)

    assert response.status_code == 200
    body = response.json()
    assert body["partial"] is False
    assert body["warnings"] == []
    assert {offer["providerId"] for offer in body["offers"]} == {"supplier-a", "supplier-b"}
    assert "offer-hotel-001" in _ids(body)
    assert datetime.fromisoformat(body["searchedAt"]) <= datetime.now(UTC)


def test_search_matches_the_contract_example_offer(api: Api) -> None:
    """Contract, info: "Offer prices cover all travelers and the entire returned segment,
    stay, or activity; do not multiply by nights or travelers again."

    The fixture keeps offer-hotel-001 identical to the contract example apart from the
    illustrative clock (revision counter and validUntil).
    """
    example = api.contract.spec["components"]["examples"]["AccommodationOffer"]["value"]
    offers = {offer["id"]: offer for offer in api.search(HOTEL_SEARCH).json()["offers"]}
    offer = offers["offer-hotel-001"]

    for key in example:
        if key != "validUntil":
            assert offer[key] == example[key], key
    assert datetime.fromisoformat(offer["validUntil"]) > datetime.now(UTC)


def test_search_returns_only_offers_for_the_requested_party(api: Api) -> None:
    """Contract: "Returned options must fit the requested party and date window." """
    for travelers in (1, 2, 4):
        body = api.search({**HOTEL_SEARCH, "travelers": travelers}).json()
        assert body["offers"], f"no fixture offers for {travelers} traveler(s)"
        assert {offer["travelers"] for offer in body["offers"]} == {travelers}

    assert api.search({**HOTEL_SEARCH, "travelers": 3}).json()["offers"] == []


def test_search_window_is_inclusive_on_both_ends(api: Api) -> None:
    """Contract: "Search the inclusive destination-local calendar date window." """
    exact = api.search({**HOTEL_SEARCH, "startsOn": "2030-06-10", "endsOn": "2030-06-13"}).json()
    assert "offer-hotel-001" in _ids(exact)

    one_day = {
        "category": "activity",
        "destination": "Lisbon",
        "startsOn": "2030-06-11",
        "endsOn": "2030-06-11",
        "travelers": 2,
    }
    assert set(_ids(api.search(one_day).json())) == {
        "offer-activity-001",
        "offer-activity-002",
        "offer-activity-003",
    }


def test_search_excludes_offers_outside_the_window(api: Api) -> None:
    """Contract: "Returned options must fit the requested party and date window." """
    ends_too_early = api.search({**HOTEL_SEARCH, "endsOn": "2030-06-12"}).json()
    assert "offer-hotel-001" not in _ids(ends_too_early)
    assert "offer-hotel-006" in _ids(ends_too_early)  # the two-night stay still fits

    starts_too_late = api.search({**HOTEL_SEARCH, "startsOn": "2030-06-11"}).json()
    assert starts_too_late["offers"] == []


def test_search_window_uses_destination_local_dates(api: Api) -> None:
    """Contract: "Search the inclusive destination-local calendar date window."

    offer-transport-012 leaves Madrid at 00:30 on 11 June (+02:00), which is 23:30 on 10 June
    in Lisbon (+01:00), and lands at 00:50 on 11 June Lisbon time.
    """
    search = {
        "category": "transport",
        "origin": "Madrid",
        "destination": "Lisbon",
        "travelers": 2,
    }
    on_the_10th = api.search({**search, "startsOn": "2030-06-10", "endsOn": "2030-06-11"}).json()
    assert "offer-transport-012" in _ids(on_the_10th)

    only_the_11th = api.search({**search, "startsOn": "2030-06-11", "endsOn": "2030-06-11"}).json()
    assert "offer-transport-012" not in _ids(only_the_11th)


def test_destination_and_origin_match_case_insensitively(api: Api) -> None:
    """Contract: "Matching of destination and origin is case-insensitive; document fixture
    location names."
    """
    search = {
        "category": "transport",
        "startsOn": "2030-06-10",
        "endsOn": "2030-06-10",
        "travelers": 2,
    }
    canonical = api.search({**search, "origin": "London", "destination": "Lisbon"}).json()
    shouted = api.search({**search, "origin": "LONDON", "destination": "lisBON"}).json()

    assert _ids(canonical) == _ids(shouted) != []
    assert {offer["origin"] for offer in shouted["offers"]} == {"London"}
    assert {offer["destination"] for offer in shouted["offers"]} == {"Lisbon"}


def test_transport_search_filters_by_origin(api: Api) -> None:
    """Schema, SearchRequest.origin: "Origin for transport searches; required for
    transport."
    """
    search = {
        "category": "transport",
        "destination": "Lisbon",
        "startsOn": "2030-06-10",
        "endsOn": "2030-06-10",
        "travelers": 2,
    }
    from_madrid = api.search({**search, "origin": "Madrid"}).json()
    assert from_madrid["offers"]
    assert {offer["origin"] for offer in from_madrid["offers"]} == {"Madrid"}


def test_supplied_provider_id_queries_only_that_supplier(api: Api) -> None:
    """Contract: "A supplied providerId queries only that supplier; an unknown supplier
    returns 400."
    """
    body = api.search({**HOTEL_SEARCH, "providerId": "supplier-b"}).json()
    assert body["offers"]
    assert {offer["providerId"] for offer in body["offers"]} == {"supplier-b"}


def test_unknown_provider_id_returns_400(api: Api) -> None:
    """Contract: "A supplied providerId queries only that supplier; an unknown supplier
    returns 400."
    """
    response = api.search({**HOTEL_SEARCH, "providerId": "supplier-zzz"})
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"


def test_supplier_that_does_not_serve_the_category_completes_with_no_matches(api: Api) -> None:
    """Contract: "A complete search with no matches returns 200, partial=false, and an empty
    offers array."

    supplier-c only serves activities; asking it for accommodation is a complete, empty search.
    """
    response = api.search({**HOTEL_SEARCH, "providerId": "supplier-c"})
    assert response.status_code == 200
    assert response.json()["offers"] == []
    assert response.json()["partial"] is False


def test_complete_search_with_no_matches_is_200_and_empty(api: Api) -> None:
    """Contract: "A complete search with no matches returns 200, partial=false, and an empty
    offers array."
    """
    response = api.search({**HOTEL_SEARCH, "destination": "Atlantis"})
    assert response.status_code == 200
    assert response.json()["offers"] == []
    assert response.json()["partial"] is False
    assert response.json()["warnings"] == []


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("unavailable", "PROVIDER_UNAVAILABLE"),
        ("timeout", "PROVIDER_TIMEOUT"),
        ("rate_limited", "RATE_LIMITED"),
    ],
)
def test_partial_search_reports_each_failed_supplier(
    api: Api, control: Control, mode: str, code: str
) -> None:
    """Contract: "Partial results use 200 with partial=true and warnings for failed
    suppliers."

    Schema, SearchResponse.partial: "True exactly when at least one queried supplier failed
    and at least one succeeded."
    """
    control.set_supplier("supplier-b", mode)

    response = api.search(HOTEL_SEARCH)

    assert response.status_code == 200
    body = response.json()
    assert body["partial"] is True
    assert [(w["providerId"], w["code"]) for w in body["warnings"]] == [("supplier-b", code)]
    assert body["offers"]
    assert {offer["providerId"] for offer in body["offers"]} == {"supplier-a"}


def test_failed_supplier_outside_the_query_does_not_make_the_search_partial(
    api: Api, control: Control
) -> None:
    """Schema, SearchResponse.partial: "True exactly when at least one queried supplier
    failed and at least one succeeded."

    supplier-c does not serve accommodation, so its outage is not part of this search.
    """
    control.set_supplier("supplier-c", "unavailable")

    body = api.search(HOTEL_SEARCH).json()

    assert body["partial"] is False
    assert body["warnings"] == []


def test_search_returns_503_when_no_queried_supplier_succeeds(api: Api, control: Control) -> None:
    """Contract: "If no queried supplier succeeds, return 503 or 429 for a rate-limited
    single-supplier query."
    """
    control.set_supplier("supplier-a", "unavailable")
    control.set_supplier("supplier-b", "rate_limited")

    response = api.search(HOTEL_SEARCH)

    assert response.status_code == 503
    assert response.json()["code"] == "PROVIDER_UNAVAILABLE"


def test_single_unavailable_supplier_query_returns_503(api: Api, control: Control) -> None:
    """Contract: "If no queried supplier succeeds, return 503 or 429 for a rate-limited
    single-supplier query."
    """
    control.set_supplier("supplier-a", "unavailable")

    response = api.search({**HOTEL_SEARCH, "providerId": "supplier-a"})

    assert response.status_code == 503


def test_rate_limited_single_supplier_query_returns_429_with_retry_after(
    api: Api, control: Control
) -> None:
    """Contract: "If no queried supplier succeeds, return 503 or 429 for a rate-limited
    single-supplier query."

    Response RateLimited, Retry-After: "Whole seconds to wait before another request."
    """
    control.set_supplier("supplier-b", "rate_limited", retry_after=7)

    response = api.search({**HOTEL_SEARCH, "providerId": "supplier-b"})

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"
    assert response.json()["code"] == "RATE_LIMITED"


def test_search_refreshes_expired_quotes_before_returning(api: Api, control: Control) -> None:
    """Contract: "Expired quote terms may be refreshed with a new revision before returning
    results."
    """
    expired = control.patch_offer("offer-hotel-001", valid_for_seconds=-60)
    assert datetime.fromisoformat(expired["validUntil"]) < datetime.now(UTC)

    offers = {offer["id"]: offer for offer in api.search(HOTEL_SEARCH).json()["offers"]}
    refreshed = offers["offer-hotel-001"]

    assert refreshed["revision"] != expired["revision"]
    assert datetime.fromisoformat(refreshed["validUntil"]) > datetime.now(UTC)
    assert refreshed["price"] == expired["price"]


def test_search_holds_no_inventory_and_creates_no_booking(api: Api, control: Control) -> None:
    """Contract: "Search does not hold inventory or guarantee price." """
    first = api.search(HOTEL_SEARCH).json()
    second = api.search(HOTEL_SEARCH).json()

    assert _ids(first) == _ids(second)
    assert all(offer["available"] for offer in second["offers"] if offer["id"] != "offer-hotel-007")
    assert control.state()["counts"]["bookings"] == 0


def test_search_includes_sold_out_offers_marked_unavailable(api: Api) -> None:
    """Contract (getOffer): "An unavailable offer may be returned with available=false."

    Reading chosen for search: a matching sold-out offer is listed with available=false.
    """
    offers = {offer["id"]: offer for offer in api.search(HOTEL_SEARCH).json()["offers"]}
    assert offers["offer-hotel-007"]["available"] is False


INVALID_SEARCHES: list[tuple[str, dict[str, Any]]] = [
    ("missing travelers", {k: v for k, v in HOTEL_SEARCH.items() if k != "travelers"}),
    ("missing destination", {k: v for k, v in HOTEL_SEARCH.items() if k != "destination"}),
    ("unknown category", {**HOTEL_SEARCH, "category": "cruise"}),
    ("zero travelers", {**HOTEL_SEARCH, "travelers": 0}),
    ("too many travelers", {**HOTEL_SEARCH, "travelers": 21}),
    ("fractional travelers", {**HOTEL_SEARCH, "travelers": 2.5}),
    ("string travelers", {**HOTEL_SEARCH, "travelers": "2"}),
    ("boolean travelers", {**HOTEL_SEARCH, "travelers": True}),
    ("empty destination", {**HOTEL_SEARCH, "destination": ""}),
    ("overlong destination", {**HOTEL_SEARCH, "destination": "x" * 201}),
    ("not a date", {**HOTEL_SEARCH, "startsOn": "10/06/2030"}),
    ("impossible date", {**HOTEL_SEARCH, "endsOn": "2030-02-30"}),
    ("date with time", {**HOTEL_SEARCH, "endsOn": "2030-06-13T00:00:00Z"}),
    ("null origin", {**HOTEL_SEARCH, "origin": None}),
    ("empty providerId", {**HOTEL_SEARCH, "providerId": ""}),
    ("additional property", {**HOTEL_SEARCH, "currency": "USD"}),
]


@pytest.mark.parametrize(("reason", "body"), INVALID_SEARCHES, ids=[r for r, _ in INVALID_SEARCHES])
def test_search_rejects_bodies_that_violate_the_schema(
    api: Api, reason: str, body: dict[str, Any]
) -> None:
    """Response BadRequest: "Invalid request parameters or body."

    Every case here is also invalid under the SearchRequest schema of the contract itself.
    """
    assert not api.contract.is_valid("SearchRequest", body), reason

    response = api.search(body)

    assert response.status_code == 400, reason
    assert response.json()["code"] == "BAD_REQUEST"


def test_transport_search_requires_origin(api: Api) -> None:
    """Contract: "For transport, origin is required." """
    body = {**HOTEL_SEARCH, "category": "transport"}
    assert not api.contract.is_valid("SearchRequest", body)

    response = api.search(body)

    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"


def test_search_rejects_window_that_ends_before_it_starts(api: Api) -> None:
    """Contract: "startsOn must be on or before endsOn." """
    response = api.search({**HOTEL_SEARCH, "startsOn": "2030-06-13", "endsOn": "2030-06-10"})
    assert response.status_code == 400

    same_day = api.search({**HOTEL_SEARCH, "startsOn": "2030-06-10", "endsOn": "2030-06-10"})
    assert same_day.status_code == 200


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"{not json",
        b"[]",
        b'"a string"',
        b"null",
        b'{"category": NaN}',
        b"\xff\xfe",
        b'{"category":"activity","destination":"\\ud800","startsOn":"2030-06-10",'
        b'"endsOn":"2030-06-10","travelers":1}',
    ],
)
def test_search_rejects_bodies_that_are_not_a_json_object(api: Api, content: bytes) -> None:
    """Response BadRequest: "Invalid request parameters or body." """
    response = api.search_raw(content)
    assert response.status_code == 400
    assert response.json()["code"] == "BAD_REQUEST"


def test_search_accepts_whole_number_written_as_float(api: Api) -> None:
    """JSON Schema counts 2.0 as an integer, so SearchRequest.travelers accepts it."""
    body = {**HOTEL_SEARCH, "travelers": 2.0}
    assert api.contract.is_valid("SearchRequest", body)
    assert api.search(body).status_code == 200
