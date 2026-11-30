"""Search, itinerary and budget through the API, against the real provider mock (PRD US-03, US-04, US-05, US-06)."""

import asyncio
from datetime import UTC, datetime, timedelta

from tests.conftest import Login, MockProvider, shared_trip, trip_view
from tests.test_bookings import add_item
from travel_core import clock
from travel_core.runtime import Runtime
from travel_core.search import get_cache

STAYS = {"category": "accommodation", "destination": "Lisbon"}
ACTIVITIES = {"category": "activity", "destination": "Lisbon"}


async def search(client, trip_id: str, **query: object) -> dict:
    response = await client.post(f"/api/trips/{trip_id}/search", json=query)
    assert response.status_code == 200, response.text
    return response.json()


# --- US-03 -----------------------------------------------------------------------------------


async def test_complete_search_shows_terms_and_freshness(login: Login, provider: MockProvider) -> None:
    """US-03: price, currency, schedule, availability, restrictions; estimates are labelled; freshness is explicit."""
    trip, c = await shared_trip(login)
    result = await search(c["carol"], trip["id"], **STAYS)  # a viewer can search
    assert result["status"] == "complete" and result["warnings"] == []
    assert "estimates" in result["message"] and result["from_cache"] is False
    assert result["searched_at"] and result["age_seconds"] is not None
    offer = next(o for o in result["offers"] if o["id"] == "offer-hotel-001")
    assert offer["price"] == "420.00" and offer["currency"] == "USD" and offer["price_kind"] == "estimate"
    assert offer["starts_at"] == "2030-06-10T15:00:00+01:00"  # destination-local offset preserved
    assert offer["available"] is True and offer["restrictions"] and offer["valid_until"]
    assert all(o["travelers"] == 2 for o in result["offers"])  # party size defaults to the trip's
    prices = [float(o["price"]) for o in result["offers"] if o["available"]]
    assert prices == sorted(prices), "available offers are ordered cheapest first"
    assert result["offers"][-1]["available"] is False, "unavailable offers are listed last, not hidden"


async def test_partial_empty_and_failed_searches_are_distinguishable(login: Login, provider: MockProvider) -> None:
    """US-03: "Users can distinguish a complete search, partial results, an empty result, and a failed search."

    "Successful results remain useful when another supplier fails."
    """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]

    provider.supplier("supplier-b", "unavailable")
    partial = await search(c["bob"], trip_id, **STAYS)
    assert partial["status"] == "partial"
    assert [w["provider_id"] for w in partial["warnings"]] == ["supplier-b"]
    assert partial["offers"] and {o["provider_id"] for o in partial["offers"]} == {"supplier-a"}
    assert "supplier-b" in partial["message"] and "missing" in partial["message"]

    provider.supplier("supplier-a", "unavailable")
    failed = await search(c["bob"], trip_id, **STAYS)
    assert failed["status"] == "failed" and failed["offers"] == [] and failed["searched_at"] is None
    assert "Nothing is shown" in failed["message"]

    provider.supplier("supplier-a", "ok")
    provider.supplier("supplier-b", "ok")
    empty = await search(
        c["bob"], trip_id, category="activity", destination="Lisbon", starts_on="2030-06-13", ends_on="2030-06-13"
    )
    assert empty["status"] == "empty" and empty["offers"] == [] and empty["warnings"] == []
    assert "no supplier has matching options" in empty["message"]

    filtered = await search(c["bob"], trip_id, **STAYS, max_price="1.00")
    assert filtered["status"] == "empty" and "filter" in filtered["message"] and filtered["total_before_filters"] > 0


async def test_rate_limited_and_slow_providers_give_an_answer_not_a_hang(login: Login, provider: MockProvider) -> None:
    """Cross-cutting: "Slow, unavailable, or rate-limited providers do not leave the interface waiting indefinitely"."""
    trip, c = await shared_trip(login)
    provider.supplier("supplier-c", "rate_limited", retry_after=7)
    limited = await search(c["bob"], trip["id"], **ACTIVITIES, provider_id="supplier-c")
    assert limited["status"] == "failed" and limited["failure_code"] == "RATE_LIMITED"
    assert limited["retry_after_seconds"] == 7 and "7 s" in limited["message"]

    provider.supplier("supplier-c", "ok")
    provider.fault("searchOffers", "delay", delay_ms=4000)  # longer than the 2 s test deadline
    started = datetime.now(UTC)
    slow = await search(c["bob"], trip["id"], **ACTIVITIES)
    assert slow["status"] == "failed" and slow["failure_code"] == "PROVIDER_TIMEOUT"
    assert (datetime.now(UTC) - started).total_seconds() < 3.5


async def test_one_stalled_supplier_does_not_hide_the_others(login: Login, provider: MockProvider) -> None:
    """US-03: "Successful results remain useful when another supplier fails", when failing means stalling.

    The provider answers for all suppliers in one response, so a stalled supplier holds that
    response past the deadline. The suppliers seen before are then asked one by one.
    """
    trip, c = await shared_trip(login)
    first = await search(c["bob"], trip["id"], **ACTIVITIES)
    assert first["status"] == "complete"
    assert {o["provider_id"] for o in first["offers"]} == {"supplier-a", "supplier-c"}

    provider.supplier("supplier-c", "timeout", latency_ms=8000)  # far longer than the 2 s test deadline
    started = datetime.now(UTC)
    stalled = await search(c["bob"], trip["id"], **ACTIVITIES)
    elapsed = (datetime.now(UTC) - started).total_seconds()

    assert stalled["status"] == "partial"
    assert stalled["offers"] and {o["provider_id"] for o in stalled["offers"]} == {"supplier-a"}
    assert [(w["provider_id"], w["code"]) for w in stalled["warnings"]] == [("supplier-c", "PROVIDER_TIMEOUT")]
    assert "supplier-c" in stalled["message"] and "missing" in stalled["message"]
    assert stalled["from_cache"] is False
    assert elapsed < 5.5  # one deadline for the combined search, one for the suppliers asked separately

    # A partial answer is never reused: once the supplier recovers, the next search is complete again.
    provider.supplier("supplier-c", "ok")
    recovered = await search(c["bob"], trip["id"], **ACTIVITIES)
    assert recovered["status"] == "complete"


async def test_search_results_are_reused_briefly_and_say_so(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """Guide: "sensible reuse of results without presenting stale data as confirmed"."""
    rt.settings.search_cache_ttl_s = 60
    get_cache(rt).clear()
    trip, c = await shared_trip(login)
    first = await search(c["bob"], trip["id"], **STAYS)
    provider.patch_offer("offer-hotel-001", price="499.00")
    second = await search(c["bob"], trip["id"], **STAYS)
    assert first["from_cache"] is False and second["from_cache"] is True and second["age_seconds"] is not None
    assert next(o for o in second["offers"] if o["id"] == "offer-hotel-001")["price"] == "420.00"

    # A cached list is never the basis of an itinerary price: adding re-reads the provider.
    item = await add_item(c["bob"], trip["id"], "offer-hotel-001")
    assert item["price"] == "499.00"

    # Partial results are never cached (that would freeze a transient outage).
    provider.supplier("supplier-b", "unavailable")
    partial = await search(c["bob"], trip["id"], category="transport", destination="Lisbon", origin="London")
    assert partial["status"] == "partial"
    provider.supplier("supplier-b", "ok")
    again = await search(c["bob"], trip["id"], category="transport", destination="Lisbon", origin="London")
    assert again["status"] == "complete" and again["from_cache"] is False


async def test_search_validation_is_actionable(login: Login, provider: MockProvider) -> None:
    trip, c = await shared_trip(login)
    response = await c["bob"].post(
        f"/api/trips/{trip['id']}/search", json={"category": "transport", "destination": "Lisbon"}
    )
    assert response.status_code == 422 and "origin is required" in response.json()["message"]
    assert (await c["dave"].post(f"/api/trips/{trip['id']}/search", json=STAYS)).status_code == 404


# --- US-04 / US-05 ---------------------------------------------------------------------------


async def test_itinerary_shows_schedule_costs_and_findings(login: Login, provider: MockProvider) -> None:
    """US-04 and US-05: selected options appear with schedule and cost; conflicts and gaps are identified;
    costs are itemized in USD and match the selected options."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    for offer in ("offer-activity-001", "offer-activity-002", "offer-hotel-006", "offer-activity-005"):
        await add_item(c["bob"], trip_id, offer)

    view = await trip_view(c["carol"], trip_id)
    assert [i["offer_id"] for i in view["items"]] == [
        "offer-activity-001", "offer-activity-002", "offer-hotel-006", "offer-activity-005",
    ]  # fmt: skip
    assert all(i["price_kind"] == "estimate" and i["booking"] is None for i in view["items"])
    by_code = {f["code"]: f for f in view["findings"]}

    overlap = by_code["SCHEDULE_OVERLAP"]  # the two activities on 11 June overlap 11:00-13:00
    assert overlap["severity"] == "problem" and len(overlap["item_ids"]) == 2
    assert "2030-06-12" in by_code["MISSING_ACCOMMODATION"]["message"]  # the stay ends on 12 June
    assert "MISSING_TRANSPORT" in by_code
    assert "priced for 4" in by_code["PARTY_SIZE_MISMATCH"]["message"]

    costs = view["costs"]
    assert [line["amount"] for line in costs["lines"]] == ["120.00", "180.00", "300.00", "210.00"]
    assert costs["estimated"] == costs["total"] == "810.00" and costs["confirmed"] == "0.00"
    assert costs["budget"] == "1500.00" and costs["remaining"] == "690.00" and costs["over_budget"] is False
    assert costs["currency"] == "USD" and view["rules"]

    seq = view["seq"]
    assert (await c["bob"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "budget": "500.00"})).status_code == 200
    costs = (await trip_view(c["carol"], trip_id))["costs"]
    assert costs["remaining"] == "-310.00" and costs["over_budget"] is True


async def test_expired_quote_is_flagged_as_an_estimate(login: Login, provider: MockProvider) -> None:
    """US-04: "The application identifies ... expired prices". Shown by this application's clock, never as confirmed."""
    trip, c = await shared_trip(login)
    await add_item(c["bob"], trip["id"], "offer-hotel-001")
    target = datetime.now(UTC) + timedelta(hours=1)  # the quote was valid for 15 minutes
    clock.set_clock(lambda: target)
    view = await trip_view(c["bob"], trip["id"])
    assert view["items"][0]["price_expired"] is True and view["items"][0]["price_kind"] == "estimate"
    assert any(f["code"] == "PRICE_EXPIRED" for f in view["findings"])
    assert "expired quote" in view["costs"]["lines"][0]["note"]


async def test_the_server_not_the_client_decides_prices(login: Login, provider: MockProvider) -> None:
    """An editor cannot inject a price: the request carries only the offer id and anything else is rejected."""
    trip, c = await shared_trip(login)
    url = f"/api/trips/{trip['id']}/items"
    forged = await c["bob"].post(url, json={"offer_id": "offer-hotel-001", "price": "1.00"})
    assert forged.status_code == 422
    assert (await c["carol"].post(url, json={"offer_id": "offer-hotel-001"})).status_code == 403
    unknown = await c["bob"].post(url, json={"offer_id": "offer-does-not-exist"})
    assert unknown.status_code == 404 and unknown.json()["code"] == "OFFER_NOT_FOUND"
    assert "Nothing was changed" in unknown.json()["message"]
    assert (await trip_view(c["bob"], trip["id"]))["items"] == []


async def test_provider_outage_while_adding_changes_nothing(login: Login, provider: MockProvider) -> None:
    """Cross-cutting: "records do not imply success before the corresponding operation succeeds"."""
    trip, c = await shared_trip(login)
    provider.fault("getOffer", "error_503")
    response = await c["bob"].post(f"/api/trips/{trip['id']}/items", json={"offer_id": "offer-hotel-001"})
    assert response.status_code == 503 and response.json()["code"] == "PROVIDER_UNAVAILABLE"
    assert response.json()["details"]["provider_request_id"]  # correlates with the provider's diagnostics
    assert (await trip_view(c["bob"], trip["id"]))["items"] == []


# --- US-06 on the itinerary ------------------------------------------------------------------


async def test_unrelated_itinerary_edits_do_not_conflict_but_related_ones_do(login: Login, provider: MockProvider) -> None:
    """US-06: no silent loss, and no needless conflicts either.

    Two editors adding different options at the same time both succeed. Removing an option that
    someone else changed since you loaded the trip, or reordering a list that changed, is refused
    with an explanation.
    """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    added = await asyncio.gather(
        add_item(c["alice"], trip_id, "offer-hotel-001"),
        add_item(c["bob"], trip_id, "offer-activity-003"),
        add_item(c["alice"], trip_id, "offer-activity-007"),
        add_item(c["bob"], trip_id, "offer-transport-001"),
    )
    view = await trip_view(c["alice"], trip_id)
    assert {i["id"] for i in view["items"]} == {i["id"] for i in added}
    assert sorted(i["position"] for i in view["items"]) == [1, 2, 3, 4]  # no gaps or duplicates under concurrency

    loaded = view["seq"]
    ids = [i["id"] for i in view["items"]]
    # Alice rearranges; Bob, still on the old version, rearranges too.
    assert (
        await c["alice"].put(f"/api/trips/{trip_id}/items/order", json={"base_seq": loaded, "item_ids": ids[::-1]})
    ).status_code == 200
    stale = await c["bob"].put(f"/api/trips/{trip_id}/items/order", json={"base_seq": loaded, "item_ids": ids})
    assert stale.status_code == 409 and stale.json()["code"] == "EDIT_CONFLICT"
    assert "Rearranged" in stale.json()["details"]["changes"][-1]["summary"]
    assert [i["id"] for i in (await trip_view(c["bob"], trip_id))["items"]] == ids[::-1]

    # Both try to remove the same option: one succeeds, the other is told it is already gone.
    current = (await trip_view(c["alice"], trip_id))["seq"]
    target = ids[0]
    results = await asyncio.gather(
        c["alice"].delete(f"/api/trips/{trip_id}/items/{target}", params={"base_seq": current}),
        c["bob"].delete(f"/api/trips/{trip_id}/items/{target}", params={"base_seq": current}),
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    loser = next(r for r in results if r.status_code == 409)
    assert "already removed" in loser.json()["message"]

    # An incomplete order is rejected rather than silently dropping options.
    view = await trip_view(c["alice"], trip_id)
    partial = await c["alice"].put(
        f"/api/trips/{trip_id}/items/order", json={"base_seq": view["seq"], "item_ids": [view["items"][0]["id"]]}
    )
    assert partial.status_code == 422 and "every itinerary option exactly once" in partial.json()["message"]


async def test_same_option_cannot_be_added_twice(login: Login, provider: MockProvider) -> None:
    trip, c = await shared_trip(login)
    results = await asyncio.gather(
        *(
            client.post(f"/api/trips/{trip['id']}/items", json={"offer_id": "offer-hotel-001"})
            for client in (c["alice"], c["bob"])
        )
    )
    assert sorted(r.status_code for r in results) == [201, 409]
