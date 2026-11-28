"""Setup, readiness, diagnostics and the published API contract (guide: "Setup and deployability",
"Security, configuration, and diagnostics", "clear frontend/backend contracts")."""

import json
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from tests.conftest import CORE_DIR, Login, make_trip
from travel_core import api, openapi, planning
from travel_core.config import Settings
from travel_core.planning import ItemFacts, TripFacts
from travel_core.runtime import Runtime


def test_expected_schema_revision_is_the_migration_head() -> None:
    """Readiness compares the database with this constant, so it must track the newest migration."""
    config = Config(str(CORE_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(CORE_DIR / "migrations"))
    assert ScriptDirectory.from_config(config).get_current_head() == api.EXPECTED_SCHEMA_REVISION


def test_committed_openapi_matches_the_code() -> None:
    """The frontend generates its types from this file; it must not drift from the implementation.

    Regenerate with: uv run python -m travel_core.openapi > openapi.json
    """
    committed = (CORE_DIR / "openapi.json").read_text()
    assert json.loads(committed) == json.loads(openapi.render())


async def test_readiness_reflects_database_schema_and_listener(app, rt: Runtime) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as client:
        assert (await client.get("/healthz")).json() == {"status": "alive"}
        ready = await client.get("/readyz")
        assert ready.status_code == 200 and ready.json()["checks"] == {
            "database": "ok", "schema": "ok", "change_listener": "ok",
        }  # fmt: skip
        async with rt.engine.begin() as conn:
            await conn.execute(text("UPDATE alembic_version SET version_num = 'old'"))
        try:
            behind = await client.get("/readyz")
            assert behind.status_code == 503 and "expected" in behind.json()["checks"]["schema"]
        finally:
            async with rt.engine.begin() as conn:
                await conn.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": api.EXPECTED_SCHEMA_REVISION})


async def test_every_error_has_one_shape_and_a_request_id(login: Login) -> None:
    """Guide: "understandable errors" and "enough diagnostic information to trace a failed operation"."""
    alice = await login("alice")
    trip = await make_trip(alice)
    responses = [
        await alice.get("/api/trips/00000000-0000-0000-0000-000000000000"),  # 404
        await alice.get("/api/trips/not-a-uuid"),  # 422
        await alice.post("/api/trips", json={}),  # 422
        await alice.patch(f"/api/trips/{trip['id']}", json={"base_seq": 99, "name": "x"}),  # 422 (base ahead)
        await alice.get("/api/no-such-route"),  # 404 from routing
        await alice.put(f"/api/trips/{trip['id']}"),  # 405
    ]
    for response in responses:
        body = response.json()
        assert set(body) >= {"code", "message", "request_id"}, body
        assert body["request_id"] == response.headers["x-request-id"]
        assert "Traceback" not in body["message"]


def test_configuration_comes_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TP_PROVIDER_BASE_URL", "http://provider.internal/v1")
    monkeypatch.setenv("TP_PROVIDER_TOKEN", "from-env")
    monkeypatch.setenv("TP_SEARCH_CACHE_TTL_S", "5")
    settings = Settings()
    assert settings.provider_base_url == "http://provider.internal/v1" and settings.search_cache_ttl_s == 5
    assert "from-env" not in repr(settings)  # secrets never appear in logs or reprs
    with pytest.raises(ValueError, match="TP_LEASE_SECONDS"):
        Settings(lease_seconds=5, provider_booking_deadline_s=10).validate_invariants()


def test_no_application_code_knows_the_mock() -> None:
    """Guide: "consume the provider through its public contract, not through its database or test controls"."""
    source = Path(CORE_DIR / "src")
    offenders = [
        str(path.relative_to(source))
        for path in source.rglob("*.py")
        if any(marker in path.read_text() for marker in ("provider_mock", "/control/", "MOCK_"))
    ]
    assert offenders == []


# --- Itinerary rules (pure) ------------------------------------------------------------------

TRIP_FACTS = TripFacts(("Lisbon",), planning.date(2030, 6, 10), planning.date(2030, 6, 13), 2, 100_000)
NOW = planning.datetime.fromisoformat("2030-06-01T12:00:00+00:00")


def fact(id_: str, category: str, start: str, end: str, **over: object) -> ItemFacts:
    base = {
        "id": id_, "category": category, "title": id_, "destination": "Lisbon", "origin": None,
        "starts_at": planning.datetime.fromisoformat(start), "ends_at": planning.datetime.fromisoformat(end),
        "starts_at_raw": start, "ends_at_raw": end, "travelers": 2, "price_cents": 10_000, "available": True,
        "valid_until": planning.datetime.fromisoformat("2030-06-01T13:00:00+00:00"),
    }  # fmt: skip
    return ItemFacts(**{**base, **over})  # type: ignore[arg-type]


def codes(items: list[ItemFacts]) -> list[str]:
    return [f.code for f in planning.analyze_itinerary(TRIP_FACTS, items, NOW)]


def test_overlap_rules() -> None:
    """US-04: "relevant schedule conflicts, such as overlapping activities"."""
    morning = fact("a", "activity", "2030-06-11T10:00:00+01:00", "2030-06-11T13:00:00+01:00")
    clash = fact("b", "activity", "2030-06-11T12:00:00+01:00", "2030-06-11T14:00:00+01:00")
    back_to_back = fact("c", "activity", "2030-06-11T13:00:00+01:00", "2030-06-11T15:00:00+01:00")
    flight = fact("f", "transport", "2030-06-11T09:00:00+01:00", "2030-06-11T10:30:00+01:00", origin="London")
    stay = fact("s", "accommodation", "2030-06-10T15:00:00+01:00", "2030-06-13T11:00:00+01:00")
    other_stay = fact("t", "accommodation", "2030-06-12T15:00:00+01:00", "2030-06-13T11:00:00+01:00")

    assert codes([morning, clash, stay, flight]).count("SCHEDULE_OVERLAP") == 2  # a-b and a-f
    assert "SCHEDULE_OVERLAP" not in codes([morning, back_to_back, stay])  # touching ranges do not overlap
    assert "SCHEDULE_OVERLAP" not in codes([morning, stay])  # an activity during a stay is normal
    assert "SCHEDULE_OVERLAP" in codes([stay, other_stay])  # two stays at once is a conflict
    # The same instant in different offsets is compared as an instant.
    same_instant = fact("z", "activity", "2030-06-11T11:00:00+02:00", "2030-06-11T12:00:00+02:00")
    assert "SCHEDULE_OVERLAP" in codes([morning, same_instant, stay])


def test_date_and_gap_rules_use_the_destination_local_date() -> None:
    stay = fact("s", "accommodation", "2030-06-10T15:00:00+01:00", "2030-06-12T11:00:00+01:00")
    findings = planning.analyze_itinerary(TRIP_FACTS, [stay], NOW)
    gap = next(f for f in findings if f.code == "MISSING_ACCOMMODATION")
    assert "2030-06-12" in gap.message and "2030-06-10" not in gap.message
    # Lands 01:00 local on the 14th, which is 00:00 UTC: the local date decides, so it is outside the trip.
    late = fact(
        "l", "transport", "2030-06-13T22:00:00+01:00", "2030-06-14T01:00:00+01:00", origin="Lisbon", destination="London"
    )
    assert "OUTSIDE_TRIP_DATES" in codes([late, stay])
    inside = fact(
        "i", "transport", "2030-06-13T20:00:00+01:00", "2030-06-13T23:30:00+01:00", origin="Lisbon", destination="London"
    )
    assert "OUTSIDE_TRIP_DATES" not in codes([inside, stay])
    assert "DESTINATION_NOT_IN_TRIP" not in codes([inside, stay])  # a flight home starts at a trip destination
    elsewhere = fact("p", "activity", "2030-06-11T10:00:00+01:00", "2030-06-11T11:00:00+01:00", destination="Porto")
    assert "DESTINATION_NOT_IN_TRIP" in codes([elsewhere, stay])


def test_budget_buckets_are_exact_and_never_mixed() -> None:
    """US-05: costs "distinguish estimates from confirmed booking prices"; totals are exact."""
    items = [
        fact("confirmed", "accommodation", "2030-06-10T15:00:00+01:00", "2030-06-13T11:00:00+01:00",
             price_cents=99_999, booking_status="confirmed", booking_price_cents=42_000),
        fact("unknown", "activity", "2030-06-11T10:00:00+01:00", "2030-06-11T11:00:00+01:00",
             price_cents=1, booking_status="unknown", booking_price_cents=12_000),
        fact("rejected", "activity", "2030-06-12T10:00:00+01:00", "2030-06-12T11:00:00+01:00",
             price_cents=7_550, booking_status="rejected", booking_price_cents=7_000),
        fact("plain", "transport", "2030-06-10T09:00:00+01:00", "2030-06-10T11:00:00+01:00", price_cents=29),
    ]  # fmt: skip
    budget = planning.compute_budget(TRIP_FACTS, items, NOW)
    kinds = {line.item_id: (line.kind, line.amount_cents) for line in budget.lines}
    assert kinds == {
        "confirmed": ("confirmed", 42_000),  # the accepted price, not the provider's current one
        "unknown": ("pending", 12_000),  # counted: it may have been accepted
        "rejected": ("estimate", 7_550),  # back to the current quote
        "plain": ("estimate", 29),
    }
    assert (budget.confirmed_cents, budget.pending_cents, budget.estimated_cents) == (42_000, 12_000, 7_579)
    assert budget.total_cents == 61_579 and budget.remaining_cents == 38_421 and budget.over_budget is False
