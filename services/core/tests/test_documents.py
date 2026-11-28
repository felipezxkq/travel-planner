"""Trip documents (PRD US-09, US-10; guide: "Documents and storage")."""

import asyncio
import hashlib
from pathlib import Path

import pytest

from tests.conftest import Login, MockProvider, make_trip, shared_trip, trip_view
from tests.test_bookings import add_item, advance_clock, request_booking
from travel_core import documents, worker
from travel_core.runtime import Runtime


class SimulatedCrash(BaseException):
    """Stands in for the process dying: not an Exception, so no handler records anything."""


async def generate(client, trip_id: str) -> dict:
    response = await client.post(f"/api/trips/{trip_id}/documents")
    assert response.status_code in (200, 202), response.text
    return response.json()


async def document(client, document_id: str) -> dict:
    response = await client.get(f"/api/documents/{document_id}")
    assert response.status_code == 200, response.text
    return response.json()


def stored_file(rt: Runtime, sha256: str) -> Path:
    return rt.settings.documents_dir / sha256[:2] / f"{sha256}.html"


async def test_document_contains_itinerary_costs_and_booking_statuses(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-09: contents and visible states. US-10: it identifies the trip information and point in time it represents."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    await request_booking(c["bob"], trip_id, "offer-hotel-001")
    await worker.run_once(rt)  # hotel confirmed
    await add_item(c["bob"], trip_id, "offer-activity-003")  # stays an estimate

    assert (await c["carol"].post(f"/api/trips/{trip_id}/documents")).status_code == 403  # viewers cannot start generation
    queued = await generate(c["bob"], trip_id)
    assert queued["status"] == "queued" and queued["headline"] == "Waiting to be generated"
    not_ready = await c["bob"].get(f"/api/documents/{queued['id']}/download")
    assert not_ready.status_code == 409 and not_ready.json()["code"] == "DOCUMENT_NOT_READY"

    await worker.run_once(rt)

    ready = await document(c["carol"], queued["id"])  # reloading restores the current state, for a viewer too
    assert ready["status"] == "ready" and ready["sha256"] and ready["size_bytes"] > 0 and ready["is_current"] is True
    listed = (await trip_view(c["carol"], trip_id))["documents"]
    assert [d["id"] for d in listed] == [queued["id"]]

    download = await c["carol"].get(f"/api/documents/{queued['id']}/download")  # participants can download
    assert download.status_code == 200
    assert hashlib.sha256(download.content).hexdigest() == ready["sha256"]  # the file matches its record
    assert download.headers["content-disposition"].startswith("attachment;")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in download.headers["content-security-policy"]
    html = download.text
    for expected in (
        "Lisbon in June",
        "Three-night central hotel stay",
        "Confirmed booking price",
        "Estimate",
        "420.00",
        "570.00",  # total: 420.00 confirmed + 150.00 estimate
        "<strong>confirmed</strong>",
        f"Trip version {ready['trip_seq']} as it was on",
        "(UTC)",
    ):
        assert expected in html, expected

    assert (await c["dave"].get(f"/api/documents/{queued['id']}/download")).status_code == 404  # nonparticipant
    assert (await c["dave"].get(f"/api/documents/{queued['id']}")).status_code == 404


async def test_later_edits_do_not_alter_an_existing_document(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-10: "Later itinerary edits do not silently alter an existing document." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    await add_item(c["bob"], trip_id, "offer-hotel-001")
    first = await generate(c["bob"], trip_id)
    await worker.run_once(rt)
    before = (await c["bob"].get(f"/api/documents/{first['id']}/download")).content

    await add_item(c["bob"], trip_id, "offer-activity-003")
    await c["bob"].patch(
        f"/api/trips/{trip_id}", json={"base_seq": (await trip_view(c["bob"], trip_id))["seq"], "name": "Renamed"}
    )

    after = (await c["bob"].get(f"/api/documents/{first['id']}/download")).content
    assert after == before and b"Renamed" not in after
    assert (await document(c["bob"], first["id"]))["is_current"] is False  # and the UI can say it is outdated

    second = await generate(c["bob"], trip_id)
    assert second["id"] != first["id"]
    await worker.run_once(rt)
    assert b"Renamed" in (await c["bob"].get(f"/api/documents/{second['id']}/download")).content


async def test_repeated_requests_reuse_one_document(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-09: "Interruptions or repeated requests do not leave a missing or incomplete file presented as ready." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    responses = await asyncio.gather(
        *(client.post(f"/api/trips/{trip_id}/documents") for client in [c["alice"], c["bob"]] * 3)
    )
    assert sorted(r.status_code for r in responses) == [200] * 5 + [202]
    assert len({r.json()["id"] for r in responses}) == 1
    await worker.run_once(rt)
    again = await c["bob"].post(f"/api/trips/{trip_id}/documents")
    assert again.status_code == 200 and again.json()["status"] == "ready"  # unchanged trip: the same document


@pytest.mark.parametrize("crash_at", ["rendered", "stored"])
async def test_interrupted_generation_is_never_reported_ready_and_recovers(
    rt: Runtime, login: Login, provider: MockProvider, crash_at: str
) -> None:
    """US-10: "Interrupted operations do not leave documents inaccessible or falsely reported as ready."

    The worker dies after rendering, or after the file is durably stored but before the row is
    updated. Either way the row is not `ready`. When the lease expires another worker redoes it;
    because storage is content-addressed, the retry lands on the same file.
    """
    trip, c = await shared_trip(login)
    queued = await generate(c["bob"], trip["id"])

    def crash(step: str) -> None:
        if step == crash_at:
            raise SimulatedCrash

    rt.extras["document_fault"] = crash
    with pytest.raises(SimulatedCrash):
        await worker.run_once(rt)
    rt.extras.pop("document_fault")

    interrupted = await document(c["bob"], queued["id"])
    assert interrupted["status"] == "running" and interrupted["sha256"] is None
    assert (await c["bob"].get(f"/api/documents/{queued['id']}/download")).status_code == 409

    await worker.run_once(rt)
    assert (await document(c["bob"], queued["id"]))["status"] == "running", "still leased by the dead worker"
    advance_clock(rt.settings.lease_seconds + 1)
    await worker.run_once(rt)

    recovered = await document(c["bob"], queued["id"])
    assert recovered["status"] == "ready" and recovered["attempts"] == 2
    assert stored_file(rt, recovered["sha256"]).exists()
    stored = [p for p in rt.settings.documents_dir.rglob("*.html")]
    assert len(stored) == 1, "the interrupted attempt and the retry produced one file, not two"
    assert (await c["bob"].get(f"/api/documents/{queued['id']}/download")).status_code == 200


async def test_failed_generation_is_visible_and_can_be_retried(rt: Runtime, login: Login, provider: MockProvider) -> None:
    """US-09: "There is a way to recover or retry a failed generation." """
    trip, c = await shared_trip(login)
    queued = await generate(c["bob"], trip["id"])

    def broken(step: str) -> None:
        raise OSError("disk unavailable")

    rt.extras["document_fault"] = broken
    for _ in range(rt.settings.document_max_attempts):
        await worker.run_once(rt)
        advance_clock(60)
    failed = await document(c["carol"], queued["id"])
    assert failed["status"] == "failed" and "disk unavailable" in failed["error"]
    assert failed["headline"].startswith("Generation failed")

    assert (await c["carol"].post(f"/api/documents/{queued['id']}/retry")).status_code == 403  # editors only
    rt.extras.pop("document_fault")
    retried = await c["bob"].post(f"/api/documents/{queued['id']}/retry")
    assert retried.status_code == 200 and retried.json()["status"] == "queued"
    await worker.run_once(rt)
    assert (await document(c["bob"], queued["id"]))["status"] == "ready"


async def test_missing_or_altered_file_is_detected_and_regenerated_identically(
    rt: Runtime, login: Login, provider: MockProvider
) -> None:
    """US-10: "The application can detect or recover from mismatches between stored files and their references." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    await add_item(c["bob"], trip_id, "offer-hotel-001")
    created = await generate(c["bob"], trip_id)
    await worker.run_once(rt)
    ready = await document(c["bob"], created["id"])
    path = stored_file(rt, ready["sha256"])

    # 1) The file is altered behind our back: the periodic sweep notices.
    path.write_bytes(path.read_bytes() + b"<!-- tampered -->")
    assert (await documents.sweep(rt))["flagged_missing"] == 1
    flagged = await document(c["bob"], created["id"])
    assert flagged["status"] == "missing"
    refused = await c["bob"].get(f"/api/documents/{created['id']}/download")
    assert refused.status_code == 409  # never serves bytes that do not match the record

    # 2) Regenerating rebuilds the same content from the stored snapshot (same hash, same point in time).
    assert (await c["bob"].post(f"/api/documents/{created['id']}/retry")).status_code == 200
    await worker.run_once(rt)
    rebuilt = await document(c["bob"], created["id"])
    assert rebuilt["status"] == "ready" and rebuilt["sha256"] == ready["sha256"]
    assert rebuilt["snapshot_at"] == ready["snapshot_at"]

    # 3) The file disappears: the download itself detects it and says what to do.
    path.unlink()
    gone = await c["carol"].get(f"/api/documents/{created['id']}/download")
    assert gone.status_code == 409 and gone.json()["code"] == "DOCUMENT_UNAVAILABLE"
    assert "Regenerate" in gone.json()["message"]
    assert (await document(c["carol"], created["id"]))["status"] == "missing"


async def test_document_text_cannot_become_markup(rt: Runtime, login: Login) -> None:
    """User and provider text is escaped; the download is an attachment, never rendered in the app's origin."""
    alice = await login("alice")
    trip = await make_trip(alice, name="<script>alert('x')</script> & co")
    created = await generate(alice, trip["id"])
    await worker.run_once(rt)
    html = (await alice.get(f"/api/documents/{created['id']}/download")).text
    assert "<script>alert" not in html and "&lt;script&gt;alert" in html


async def test_interrupted_writes_leave_no_referenced_garbage(rt: Runtime) -> None:
    """Leftover temporary files of interrupted writes are never referenced and are cleaned up."""
    storage = documents.get_storage(rt)
    storage.prepare()
    leftover = rt.settings.documents_dir / "tmp" / "dead.part"
    leftover.write_bytes(b"half a document")
    assert storage.remove_stale_temp(older_than_s=-1) == 1 and not leftover.exists()
    key, sha, size = storage.write_atomic(b"complete")
    assert storage.read_verified(key, sha, size) == b"complete"
    assert storage.read_verified(key, sha, size + 1) is None
    assert storage.read_verified("../../etc/passwd", sha, size) is None  # keys cannot escape the storage root
