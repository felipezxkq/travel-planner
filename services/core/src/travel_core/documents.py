"""Trip documents (PRD US-09 and US-10).

A document is an immutable snapshot of the trip plus the state of the job that renders it:

- Request: under the trip lock, the trip is frozen into a JSON snapshot (itinerary, costs, booking
  statuses, version and timestamp) and a `queued` row is saved. Later edits cannot alter it.
  Requesting again while the trip content is identical returns the existing document.
- Generate (worker): render the snapshot to HTML, store the file durably (atomic rename), and only
  then mark the row `ready` with the file's SHA-256 and size. A row is never `ready` before its
  file exists. Rendering depends only on the snapshot, so regenerating gives identical bytes.
- Download: participants only. The file is checked against its recorded hash and size before it
  is served; a mismatch flips the row to `missing` and the user is told to regenerate.
- Recovery: a crashed job's lease expires and it is picked up again; after repeated failures it
  becomes `failed` and can be retried; a periodic sweep finds files that disappeared or changed
  and removes leftovers of interrupted writes.
"""

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from functools import lru_cache
from typing import Any

import anyio.to_thread
from jinja2 import Environment, PackageLoader, StrictUndefined
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from travel_core import views
from travel_core.authz import Action, authorize
from travel_core.clock import utcnow
from travel_core.errors import Conflict, NotFound
from travel_core.models import (
    DOC_FAILED,
    DOC_MISSING,
    DOC_QUEUED,
    DOC_READY,
    DOC_RUNNING,
    Document,
    Trip,
    User,
)
from travel_core.runtime import Runtime
from travel_core.schemas import DocumentOut, TripView
from travel_core.storage import DocumentStorage
from travel_core.trips import lock_trip

log = logging.getLogger(__name__)

SNAPSHOT_SCHEMA_VERSION = 1
_LIVE = (DOC_QUEUED, DOC_RUNNING, DOC_READY)


def get_storage(rt: Runtime) -> DocumentStorage:
    storage = rt.extras.get("storage")
    if storage is None:
        storage = DocumentStorage(rt.settings.documents_dir)
        rt.extras["storage"] = storage
    return storage


def build_snapshot(view: TripView) -> dict[str, Any]:
    """The trip information a document represents. JSON-safe; money is the contract string."""
    data = view.model_dump(mode="json")
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "trip": {
            k: data[k] for k in ("id", "name", "destinations", "starts_on", "ends_on", "travelers", "budget", "currency")
        },
        "members": data["members"],
        "items": data["items"],
        "findings": data["findings"],
        "budget": data["costs"],
        "bookings": [
            {
                k: b[k]
                for k in (
                    "id",
                    "item_id",
                    "item_title",
                    "status",
                    "outcome",
                    "headline",
                    "accepted_price",
                    "client_reference",
                    "provider_booking_id",
                    "updated_at",
                )
            }
            for b in data["bookings"]
        ],
        "rules": data["rules"],
    }


def content_key(snapshot: dict[str, Any]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


@lru_cache
def _environment() -> Environment:
    # autoescape: provider and user text is untrusted and must never become markup.
    return Environment(loader=PackageLoader("travel_core", "templates"), autoescape=True, undefined=StrictUndefined)


def render_document(snapshot: dict[str, Any], *, trip_seq: int, snapshot_at: str, key: str) -> bytes:
    """Deterministic: the output depends only on the stored snapshot and its metadata."""
    if snapshot.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
        raise ValueError(f"unsupported snapshot schema version {snapshot.get('schema_version')!r}")
    template = _environment().get_template("trip_document.html")
    html = template.render(**snapshot, trip_seq=trip_seq, snapshot_at=snapshot_at, content_key=key)
    return html.encode("utf-8")


# --- User actions ----------------------------------------------------------------------------


async def request_document(rt: Runtime, user_id: uuid.UUID, trip_id: uuid.UUID) -> tuple[DocumentOut, bool]:
    """Returns (document, created). created is False when an identical live document already exists."""
    for _ in range(2):
        try:
            async with rt.sessions() as session, session.begin():
                trip = await lock_trip(session, trip_id)  # freeze the trip while it is captured
                role = await authorize(session, user_id, trip_id, Action.EDIT)
                requester = await session.get(User, user_id)
                assert requester is not None
                view = await views.load_trip_view(session, trip_id, role)
                snapshot = build_snapshot(view)
                key = content_key(snapshot)
                existing = await session.scalar(
                    select(Document).where(
                        Document.trip_id == trip_id, Document.content_key == key, Document.status.in_(_LIVE)
                    )
                )
                if existing is not None:
                    owner = await session.get(User, existing.requested_by)
                    assert owner is not None
                    return views.document_out(existing, owner, trip.seq), False
                now = utcnow()
                document = Document(
                    id=uuid.uuid4(),
                    trip_id=trip_id,
                    requested_by=user_id,
                    trip_seq=trip.seq,
                    snapshot_at=now,
                    snapshot=snapshot,
                    content_key=key,
                    status=DOC_QUEUED,
                    next_attempt_at=now,
                    created_at=now,
                    updated_at=now,
                )
                session.add(document)
                await session.flush()
                out = views.document_out(document, requester, trip.seq)
            await rt.notify_trip(trip_id, "document")
            return out, True
        except IntegrityError:
            continue  # an identical request raced us; the retry returns that document
    raise Conflict("An identical document is already being generated.", code="DOCUMENT_EXISTS")


async def _load_authorized(rt: Runtime, user_id: uuid.UUID, document_id: uuid.UUID, action: Action) -> Document:
    async with rt.sessions() as session:
        document = await session.get(Document, document_id)
        if document is None:
            raise NotFound("Document not found.")
        await authorize(session, user_id, document.trip_id, action)
        return document


async def get_document(rt: Runtime, user_id: uuid.UUID, document_id: uuid.UUID) -> DocumentOut:
    async with rt.sessions() as session:
        document = await session.get(Document, document_id)
        if document is None:
            raise NotFound("Document not found.")
        await authorize(session, user_id, document.trip_id, Action.VIEW)
        owner = await session.get(User, document.requested_by)
        trip_seq = await session.scalar(select(Trip.seq).where(Trip.id == document.trip_id))
        assert owner is not None and trip_seq is not None
        return views.document_out(document, owner, trip_seq)


async def download_document(rt: Runtime, user_id: uuid.UUID, document_id: uuid.UUID) -> tuple[Document, bytes]:
    document = await _load_authorized(rt, user_id, document_id, Action.VIEW)
    if document.status != DOC_READY or not (document.storage_key and document.sha256 and document.size_bytes is not None):
        raise Conflict(
            f"This document is not ready to download (status: {document.status}).",
            code="DOCUMENT_NOT_READY",
            details={"status": document.status},
        )
    data = await anyio.to_thread.run_sync(
        get_storage(rt).read_verified, document.storage_key, document.sha256, document.size_bytes
    )
    if data is None:
        await _mark_missing(rt, document)
        raise Conflict(
            "The stored file for this document is missing or does not match its record. "
            "It has been flagged; use “Regenerate” to rebuild it from the same snapshot.",
            code="DOCUMENT_UNAVAILABLE",
        )
    return document, data


async def _mark_missing(rt: Runtime, document: Document) -> None:
    async with rt.sessions() as session, session.begin():
        result = await session.execute(
            update(Document)
            .where(Document.id == document.id, Document.status == DOC_READY)
            .values(
                status=DOC_MISSING,
                error="Stored file missing or does not match its recorded hash.",
                updated_at=utcnow(),
            )
        )
    if result.rowcount == 1:  # type: ignore[attr-defined]
        log.error("document file mismatch detected", extra={"document_id": str(document.id)})
        await rt.notify_trip(document.trip_id, "document")


async def retry_document(rt: Runtime, user_id: uuid.UUID, document_id: uuid.UUID) -> DocumentOut:
    """Regenerate a failed or missing document from its stored snapshot (same content, same point in time)."""
    document = await _load_authorized(rt, user_id, document_id, Action.EDIT)
    try:
        async with rt.sessions() as session, session.begin():
            result = await session.execute(
                update(Document)
                .where(Document.id == document_id, Document.status.in_((DOC_FAILED, DOC_MISSING)))
                .values(
                    status=DOC_QUEUED,
                    attempts=0,
                    error=None,
                    next_attempt_at=utcnow(),
                    updated_at=utcnow(),
                    lease_token=None,
                    lease_expires_at=None,
                )
            )
            if result.rowcount != 1:  # type: ignore[attr-defined]
                raise Conflict(
                    f"Only a failed or missing document can be retried (status: {document.status}).",
                    code="DOCUMENT_NOT_RETRYABLE",
                )
    except IntegrityError as exc:
        raise Conflict("An identical document already exists; use that one instead.", code="DOCUMENT_EXISTS") from exc
    await rt.notify_trip(document.trip_id, "document")
    return await get_document(rt, user_id, document_id)


# --- Worker side -----------------------------------------------------------------------------


async def claim_due(rt: Runtime, limit: int) -> list[Document]:
    """Claim queued documents, and running ones whose worker died (expired lease)."""
    now = utcnow()
    claimed: list[Document] = []
    async with rt.sessions() as session, session.begin():
        due = (
            await session.scalars(
                select(Document)
                .where(
                    Document.status.in_((DOC_QUEUED, DOC_RUNNING)),
                    Document.next_attempt_at <= now,
                    (Document.lease_expires_at.is_(None)) | (Document.lease_expires_at < now),
                )
                .order_by(Document.next_attempt_at)
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
        ).all()
        for document in due:
            if document.attempts >= rt.settings.document_max_attempts:
                document.status = DOC_FAILED
                document.error = document.error or "Generation was interrupted repeatedly."
                document.lease_token = None
                document.lease_expires_at = None
                document.updated_at = now
                continue
            document.status = DOC_RUNNING
            document.attempts += 1
            document.lease_token = uuid.uuid4()
            document.lease_expires_at = now + timedelta(seconds=rt.settings.lease_seconds)
            document.updated_at = now
            claimed.append(document)
        touched = {d.trip_id for d in due}
    for trip_id in touched:
        await rt.notify_trip(trip_id, "document")
    return claimed


async def process_document(rt: Runtime, document: Document) -> None:
    fault = rt.extras.get("document_fault")  # test seam: simulate a crash at a named step
    try:
        data = await anyio.to_thread.run_sync(
            lambda: render_document(
                document.snapshot,
                trip_seq=document.trip_seq,
                snapshot_at=document.snapshot_at.isoformat(timespec="seconds"),
                key=document.content_key,
            )
        )
        if fault:
            fault("rendered")
        key, sha256, size = await anyio.to_thread.run_sync(get_storage(rt).write_atomic, data)
        if fault:
            fault("stored")
    except Exception as exc:
        await _record_failure(rt, document, f"{type(exc).__name__}: {exc}")
        return

    # The file is durable under its final name; only now may the row say `ready`.
    async with rt.sessions() as session, session.begin():
        result = await session.execute(
            update(Document)
            .where(Document.id == document.id, Document.status == DOC_RUNNING, Document.lease_token == document.lease_token)
            .values(
                status=DOC_READY,
                storage_key=key,
                sha256=sha256,
                size_bytes=size,
                error=None,
                ready_at=utcnow(),
                updated_at=utcnow(),
                lease_token=None,
                lease_expires_at=None,
            )
        )
    if result.rowcount != 1:  # type: ignore[attr-defined]
        log.warning("stale document result discarded", extra={"document_id": str(document.id)})
        return
    await rt.notify_trip(document.trip_id, "document")


async def _record_failure(rt: Runtime, document: Document, error: str) -> None:
    final = document.attempts >= rt.settings.document_max_attempts
    log.warning("document generation failed", extra={"document_id": str(document.id), "error": error, "final": final})
    async with rt.sessions() as session, session.begin():
        await session.execute(
            update(Document)
            .where(Document.id == document.id, Document.status == DOC_RUNNING, Document.lease_token == document.lease_token)
            .values(
                status=DOC_FAILED if final else DOC_QUEUED,
                error=error[:500],
                next_attempt_at=utcnow() + timedelta(seconds=2**document.attempts),
                updated_at=utcnow(),
                lease_token=None,
                lease_expires_at=None,
            )
        )
    await rt.notify_trip(document.trip_id, "document")


async def run_due(rt: Runtime, limit: int | None = None) -> int:
    documents = await claim_due(rt, limit or rt.settings.worker_batch_size)
    for document in documents:
        await process_document(rt, document)
    return len(documents)


async def sweep(rt: Runtime) -> dict[str, int]:
    """Detect mismatches between stored files and their references, and clean interrupted writes."""
    storage = get_storage(rt)
    async with rt.sessions() as session:
        ready = (await session.scalars(select(Document).where(Document.status == DOC_READY))).all()
    flagged = 0
    for document in ready:
        assert document.storage_key and document.sha256 and document.size_bytes is not None
        data = await anyio.to_thread.run_sync(
            storage.read_verified, document.storage_key, document.sha256, document.size_bytes
        )
        if data is None:
            await _mark_missing(rt, document)
            flagged += 1
    removed = await anyio.to_thread.run_sync(storage.remove_stale_temp, 3600.0)
    return {"checked": len(ready), "flagged_missing": flagged, "temp_removed": removed}
