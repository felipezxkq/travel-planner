"""State survives a normal restart of the provider; a deliberate reset clears it."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any

from tests.support import TOKEN_A, TOKEN_B, Api, Contract, Control, booking_body, start_mock


def test_bookings_references_and_keys_survive_a_restart(tmp_path: Path, contract: Contract) -> None:
    """Contract, info: "Accepted bookings, client references, and idempotency records
    survive transport failures and normal provider restarts."
    """
    db_path = tmp_path / "state" / "mock.sqlite"

    first = start_mock(db_path)
    api, control = Api(first, contract, TOKEN_A), Control(first)
    hotel: dict[str, Any] = api.get_offer("offer-hotel-001").json()
    body = booking_body(hotel, "trip-1-hotel")
    created = api.create_booking(body, "key-1")
    assert created.status_code == 201
    control.set_outcome("pending", resolve_to="confirmed", resolve_after_ms=300)
    flight = api.get_offer("offer-transport-001").json()
    pending = api.create_booking(booking_body(flight, "trip-1-flight"), "key-2").json()
    assert pending["status"] == "pending"
    control.patch_offer("offer-hotel-004", price="501.00")
    control.set_supplier("supplier-c", "unavailable")
    api.close()
    control.close()
    first.stop()

    time.sleep(0.3)
    second = start_mock(db_path)
    try:
        api, control = Api(second, contract, TOKEN_A), Control(second)
        other = Api(second, contract, TOKEN_B)

        # Accepted bookings are still there, by id and by reference, for their caller only.
        assert api.get_booking(created.json()["id"]).json() == created.json()
        assert api.by_reference("trip-1-hotel").json() == created.json()
        assert other.by_reference("trip-1-hotel").status_code == 404

        # Idempotency records survive: the same key replays, a different body conflicts.
        replay = api.create_booking(body, "key-1")
        assert replay.status_code == 200
        assert replay.json() == created.json()
        different = booking_body(hotel, "trip-1-hotel-other")
        assert api.create_booking(different, "key-1").json()["code"] == "IDEMPOTENCY_CONFLICT"

        # Client references survive: a new key cannot book the reference again.
        assert api.create_booking(body, "key-3").json()["code"] == "REFERENCE_CONFLICT"

        # A scheduled outcome that came due while the provider was down is applied on read.
        resolved = api.by_reference("trip-1-flight").json()
        assert resolved["status"] == "confirmed"
        assert resolved["id"] == pending["id"]

        # Fixtures were not reloaded over the existing data.
        assert api.get_offer("offer-hotel-004").json()["price"]["amount"] == "501.00"
        state = control.state()
        assert len(state["bookings"]) == 2
        assert state["counts"]["idempotency_records"] == 2
        modes = {s["provider_id"]: s["mode"] for s in state["suppliers"]}
        assert modes["supplier-c"] == "unavailable"
        api.close()
        control.close()
        other.close()
    finally:
        second.stop()


def test_store_uses_wal_and_unique_constraints(tmp_path: Path, contract: Contract) -> None:
    """Contract: "Keep clientReference unique for the lifetime of the mock dataset."

    The database itself refuses a second booking for (caller, client_reference) and a second
    record for (caller, idempotency_key), independently of the application-level checks.
    """
    db_path = tmp_path / "mock.sqlite"
    live = start_mock(db_path)
    try:
        api = Api(live, contract, TOKEN_A)
        hotel: dict[str, Any] = api.get_offer("offer-hotel-001").json()
        api.create_booking(booking_body(hotel, "trip-1-hotel"), "key-1")
        api.close()

        conn = sqlite3.connect(db_path)
        try:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            columns = "id, caller, client_reference, offer_id, offer_snapshot, status, "
            columns += "created_at_ms, updated_at_ms"
            duplicate_reference = (
                f"INSERT INTO bookings ({columns}) "  # noqa: S608 - fixed column list
                "SELECT 'booking-dup', caller, client_reference, offer_id, offer_snapshot, "
                "status, created_at_ms, updated_at_ms FROM bookings"
            )
            duplicate_key = (
                "INSERT INTO idempotency_records "
                "SELECT caller, idempotency_key, request_json, 'booking-other', created_at_ms "
                "FROM idempotency_records"
            )
            for statement in (duplicate_reference, duplicate_key):
                try:
                    conn.execute(statement)
                except sqlite3.IntegrityError as exc:
                    assert "UNIQUE constraint failed" in str(exc)
                else:
                    raise AssertionError("the database accepted a duplicate")
        finally:
            conn.close()
    finally:
        live.stop()


def test_deliberate_reset_clears_bookings_and_restores_fixtures(
    api: Api, control: Control, hotel: dict[str, Any]
) -> None:
    """Contract, info: "A deliberate fixture reset may clear them." """
    body = booking_body(hotel, "trip-1-hotel")
    created = api.create_booking(body, "key-1").json()
    control.patch_offer(hotel["id"], price="999.00")
    control.set_supplier("supplier-b", "unavailable")
    control.add_fault("getOffer", "error_503", count=3)
    control.set_outcome("pending")

    state = control.reset()

    assert state["bookings"] == []
    assert state["faults"] == []
    assert state["counts"]["idempotency_records"] == 0
    assert {s["mode"] for s in state["suppliers"]} == {"ok"}
    assert state["booking_outcome"]["mode"] == "confirmed"
    assert api.get_booking(created["id"]).status_code == 404
    assert api.by_reference("trip-1-hotel").status_code == 404
    restored = api.get_offer(hotel["id"]).json()
    assert restored["price"]["amount"] == "420.00"
    assert restored["revision"] == "quote-hotel-001-v1"
    # The key and the reference are free again after the reset.
    assert api.create_booking(booking_body(restored, "trip-1-hotel"), "key-1").status_code == 201
