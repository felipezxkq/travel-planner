"""Trips, sharing and edit conflicts (PRD US-01, US-02, US-06)."""

import asyncio

import httpx
from sqlalchemy import text

from tests.conftest import TRIP, Login, make_trip, share, shared_trip, trip_view, user_id
from travel_core.api import create_app
from travel_core.runtime import Runtime

# --- US-01 -----------------------------------------------------------------------------------


async def test_trip_is_saved_and_found_in_another_session(login: Login) -> None:
    """US-01: "The organizer can return to the trip in another session and find its saved information." """
    first = await login("alice")
    created = await make_trip(first, destinations=["Lisbon", "Porto"])
    second = await login("alice")  # a separate session (new cookie jar)
    listed = (await second.get("/api/trips")).json()
    assert [t["id"] for t in listed] == [created["id"]]
    view = await trip_view(second, created["id"])
    assert view["destinations"] == ["Lisbon", "Porto"]
    assert (view["starts_on"], view["ends_on"]) == ("2030-06-10", "2030-06-13")
    assert view["budget"] == "1500.00" and view["currency"] == "USD"
    assert view["role"] == "organizer"


async def test_trip_survives_an_application_restart(rt: Runtime, login: Login) -> None:
    """US-01: "Trips and their associated information survive an application restart."

    A second application instance, built from scratch on the same database, serves the same trip.
    """
    alice = await login("alice")
    created = await make_trip(alice)
    restarted = create_app(Runtime.build(rt.settings))
    async with restarted.router.lifespan_context(restarted):
        transport = httpx.ASGITransport(app=restarted)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            assert (await client.post("/api/session", json={"handle": "alice"})).status_code == 200
            view = (await client.get(f"/api/trips/{created['id']}")).json()
            assert view["name"] == TRIP["name"] and view["budget"] == "1500.00"
        await restarted.state.rt.aclose()


async def test_invalid_input_gives_actionable_feedback_and_saves_nothing(rt: Runtime, login: Login) -> None:
    """US-01: "Invalid or incomplete inputs produce actionable feedback rather than an apparently successful save." """
    alice = await login("alice")
    cases = [
        ({"budget": 1500}, "budget"),  # a JSON number is refused, not guessed at
        ({"budget": "1500"}, "budget"),
        ({"budget": "-5.00"}, "budget"),
        ({"destinations": []}, "destinations"),
        ({"ends_on": "2030-06-01"}, "ends_on"),
        ({"travelers": 0}, "travelers"),
        ({"name": "   "}, "name"),
        ({"starts_on": "not-a-date"}, "starts_on"),
    ]
    for override, field in cases:
        response = await alice.post("/api/trips", json={**TRIP, **override})
        assert response.status_code == 422, (override, response.text)
        body = response.json()
        assert body["code"] == "VALIDATION_ERROR" and body["request_id"]
        assert "Nothing was saved" in body["message"]
        assert field in body["message"], body["message"]
    incomplete = await alice.post("/api/trips", json={"name": "x"})
    assert incomplete.status_code == 422
    assert {f["field"] for f in incomplete.json()["details"]["fields"]} >= {"destinations", "starts_on", "budget"}
    async with rt.engine.connect() as conn:
        assert (await conn.execute(text("SELECT count(*) FROM trips"))).scalar() == 0


# --- US-02 -----------------------------------------------------------------------------------


async def test_roles_decide_what_each_participant_can_do(login: Login) -> None:
    """US-02: editors can plan; viewers cannot change the trip; nonparticipants cannot access it at all."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    seq = (await trip_view(c["alice"], trip_id))["seq"]

    for name in ("alice", "bob", "carol"):
        assert (await c[name].get(f"/api/trips/{trip_id}")).status_code == 200

    # Viewer: read-only.
    denied = await c["carol"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "name": "Hijacked"})
    assert denied.status_code == 403 and denied.json()["code"] == "FORBIDDEN"
    assert "view-only" in denied.json()["message"]
    assert (await c["carol"].post(f"/api/trips/{trip_id}/documents")).status_code == 403

    # Editor: can change the trip, cannot manage participants.
    assert (await c["bob"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "name": "Lisbon!"})).status_code == 200
    dave = await user_id(c["alice"], "dave")
    seq = (await trip_view(c["alice"], trip_id))["seq"]
    not_organizer = await c["bob"].put(f"/api/trips/{trip_id}/members/{dave}", json={"role": "editor", "base_seq": seq})
    assert not_organizer.status_code == 403

    # Nonparticipant: the trip does not exist for them (404, same as an unknown id; no probing).
    for response in (
        await c["dave"].get(f"/api/trips/{trip_id}"),
        await c["dave"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "name": "x"}),
        await c["dave"].post(f"/api/trips/{trip_id}/documents"),
        await c["dave"].get(f"/api/trips/{trip_id}/events"),
    ):
        assert response.status_code == 404 and response.json()["code"] == "NOT_FOUND"
    assert (await c["dave"].get("/api/trips")).json() == []


async def test_unauthenticated_requests_are_refused(app) -> None:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as anonymous:
        for response in (await anonymous.get("/api/trips"), await anonymous.post("/api/trips", json=TRIP)):
            assert response.status_code == 401 and response.json()["code"] == "UNAUTHENTICATED"


async def test_revoking_access_takes_effect_immediately(login: Login) -> None:
    """Roles are read from the database on every request, so a still-valid session loses access at once."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    assert (await c["bob"].get(f"/api/trips/{trip_id}")).status_code == 200
    bob = await user_id(c["alice"], "bob")
    seq = (await trip_view(c["alice"], trip_id))["seq"]
    assert (await c["alice"].delete(f"/api/trips/{trip_id}/members/{bob}", params={"base_seq": seq})).status_code == 200
    assert (await c["bob"].get(f"/api/trips/{trip_id}")).status_code == 404

    # Downgrade editor -> viewer also applies to the very next request.
    await share(c["alice"], trip_id, "bob", "editor")
    await share(c["alice"], trip_id, "bob", "viewer")
    seq = (await trip_view(c["alice"], trip_id))["seq"]
    assert (await c["bob"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "name": "x"})).status_code == 403


async def test_a_trip_always_keeps_an_organizer(login: Login) -> None:
    alice = await login("alice")
    trip = await make_trip(alice)
    me = await user_id(alice, "alice")
    response = await alice.delete(f"/api/trips/{trip['id']}/members/{me}", params={"base_seq": trip["seq"]})
    assert response.status_code == 409 and response.json()["code"] == "LAST_ORGANIZER"


# --- US-06 -----------------------------------------------------------------------------------


async def test_stale_edit_is_refused_with_an_explanation_and_nothing_is_lost(login: Login) -> None:
    """US-06: concurrent edits do not silently discard saved changes; the affected person can see what happened.

    Alice and Bob both load the trip. Alice saves a new budget. Bob, still looking at the old
    version, changes the budget too: his save is refused, tells him who changed what, and
    Alice's saved value is intact. After reloading, his change goes through.
    """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    loaded = (await trip_view(c["alice"], trip_id))["seq"]  # both editors hold this version

    saved = await c["alice"].patch(f"/api/trips/{trip_id}", json={"base_seq": loaded, "budget": "2000.00"})
    assert saved.status_code == 200 and saved.json()["saved"] is True and saved.json()["seq"] == loaded + 1

    stale = await c["bob"].patch(f"/api/trips/{trip_id}", json={"base_seq": loaded, "budget": "900.00"})
    assert stale.status_code == 409
    body = stale.json()
    assert body["code"] == "EDIT_CONFLICT" and "not saved" in body["message"]
    assert body["details"]["current_seq"] == loaded + 1
    change = body["details"]["changes"][-1]
    assert change["by"].startswith("Alice") and "budget to 2000.00 USD" in change["summary"]

    assert (await trip_view(c["bob"], trip_id))["budget"] == "2000.00"  # Alice's change was not overwritten

    retried = await c["bob"].patch(
        f"/api/trips/{trip_id}", json={"base_seq": body["details"]["current_seq"], "budget": "900.00"}
    )
    assert retried.status_code == 200
    assert (await trip_view(c["alice"], trip_id))["budget"] == "900.00"


async def test_simultaneous_edits_never_both_win(login: Login) -> None:
    """US-06 under real concurrency: N editors submit at the same instant from the same base version.

    Exactly one is saved; every other one is told so. The stored value is the winner's and the
    sequence advanced exactly once. Repeated to give races a chance to show up.
    """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    for round_number in range(5):
        base = (await trip_view(c["alice"], trip_id))["seq"]
        budgets = [f"{1000 + round_number * 10 + i}.00" for i in range(8)]
        editors = [c["alice"], c["bob"]] * 4
        responses = await asyncio.gather(
            *(
                editor.patch(f"/api/trips/{trip_id}", json={"base_seq": base, "budget": budget})
                for editor, budget in zip(editors, budgets, strict=True)
            )
        )
        winners = [(r, b) for r, b in zip(responses, budgets, strict=True) if r.status_code == 200]
        losers = [r for r in responses if r.status_code == 409]
        assert len(winners) == 1 and len(losers) == 7, [r.status_code for r in responses]
        assert all(r.json()["code"] == "EDIT_CONFLICT" for r in losers)
        view = await trip_view(c["alice"], trip_id)
        assert view["budget"] == winners[0][1]
        assert view["seq"] == base + 1


async def test_conflict_handling_preserves_permissions(login: Login) -> None:
    """US-06: "Conflict handling preserves permissions": a viewer gets 403 even with a stale base, never a conflict hint."""
    trip, c = await shared_trip(login)
    response = await c["carol"].patch(f"/api/trips/{trip['id']}", json={"base_seq": 1, "budget": "1.00"})
    assert response.status_code == 403
    outsider = await c["dave"].patch(f"/api/trips/{trip['id']}", json={"base_seq": 1, "budget": "1.00"})
    assert outsider.status_code == 404
