"""SQLite persistence for the provider mock.

Every public method opens its own connection, does its work and closes it, so a method is
safe to call from any worker thread and no connection is ever shared across an ``await``.
Writes run inside one ``BEGIN IMMEDIATE`` transaction: SQLite then holds the single write
lock for the whole check-and-insert, which is what makes booking creation atomic.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Final

from provider_mock.fixtures import FixtureSet, load_fixtures
from provider_mock.models import Offer
from provider_mock.money import amount_to_cents
from provider_mock.records import (
    BookingRecord,
    BookingRequest,
    BookingStatus,
    Category,
    FaultKind,
    FaultRecord,
    OfferRecord,
    Operation,
    OutcomePolicy,
    RejectionCode,
    StateSnapshot,
    SupplierMode,
    SupplierRecord,
    TerminalStatus,
)
from provider_mock.timeutil import local_date, now_ms, parse_utc_offset

SCHEMA_VERSION: Final = 1

_SCHEMA: Final = (
    """
    CREATE TABLE IF NOT EXISTS suppliers (
        provider_id TEXT PRIMARY KEY,
        position    INTEGER NOT NULL,
        name        TEXT NOT NULL,
        categories  TEXT NOT NULL,
        mode        TEXT NOT NULL DEFAULT 'ok'
                    CHECK (mode IN ('ok', 'unavailable', 'timeout', 'rate_limited')),
        latency_ms  INTEGER NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
        retry_after INTEGER NOT NULL DEFAULT 1 CHECK (retry_after >= 1)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS offers (
        id               TEXT PRIMARY KEY,
        position         INTEGER NOT NULL,
        provider_id      TEXT NOT NULL REFERENCES suppliers (provider_id),
        category         TEXT NOT NULL
                         CHECK (category IN ('transport', 'accommodation', 'activity')),
        title            TEXT NOT NULL,
        description      TEXT NOT NULL,
        destination      TEXT NOT NULL,
        destination_key  TEXT NOT NULL,
        origin           TEXT,
        origin_key       TEXT,
        starts_at        TEXT NOT NULL,
        ends_at          TEXT NOT NULL,
        local_start_date TEXT NOT NULL,
        local_end_date   TEXT NOT NULL,
        travelers        INTEGER NOT NULL CHECK (travelers BETWEEN 1 AND 20),
        price_cents      INTEGER NOT NULL CHECK (price_cents >= 0),
        revision_no      INTEGER NOT NULL CHECK (revision_no >= 1),
        available        INTEGER NOT NULL CHECK (available IN (0, 1)),
        valid_until_ms   INTEGER NOT NULL,
        restrictions     TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS offers_search
        ON offers (category, destination_key, travelers)
    """,
    """
    CREATE TABLE IF NOT EXISTS bookings (
        id                      TEXT PRIMARY KEY,
        caller                  TEXT NOT NULL,
        client_reference        TEXT NOT NULL,
        offer_id                TEXT NOT NULL,
        offer_snapshot          TEXT NOT NULL,
        status                  TEXT NOT NULL
                                CHECK (status IN ('pending', 'confirmed', 'failed')),
        failure_code            TEXT,
        failure_message         TEXT,
        created_at_ms           INTEGER NOT NULL,
        updated_at_ms           INTEGER NOT NULL CHECK (updated_at_ms >= created_at_ms),
        resolve_at_ms           INTEGER,
        resolve_to              TEXT CHECK (resolve_to IN ('confirmed', 'failed')),
        resolve_failure_code    TEXT,
        resolve_failure_message TEXT,
        UNIQUE (caller, client_reference),
        CHECK (status != 'failed' OR (failure_code IS NOT NULL AND failure_message IS NOT NULL))
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS idempotency_records (
        caller          TEXT NOT NULL,
        idempotency_key TEXT NOT NULL,
        request_json    TEXT NOT NULL,
        booking_id      TEXT NOT NULL UNIQUE REFERENCES bookings (id),
        created_at_ms   INTEGER NOT NULL,
        PRIMARY KEY (caller, idempotency_key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS faults (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        operation   TEXT NOT NULL,
        kind        TEXT NOT NULL,
        remaining   INTEGER NOT NULL CHECK (remaining >= 1),
        delay_ms    INTEGER NOT NULL CHECK (delay_ms >= 0),
        retry_after INTEGER NOT NULL CHECK (retry_after >= 1)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS booking_outcome (
        id               INTEGER PRIMARY KEY CHECK (id = 1),
        mode             TEXT NOT NULL CHECK (mode IN ('pending', 'confirmed', 'failed')),
        resolve_to       TEXT CHECK (resolve_to IN ('confirmed', 'failed')),
        resolve_after_ms INTEGER CHECK (resolve_after_ms >= 0),
        failure_code     TEXT NOT NULL,
        failure_message  TEXT NOT NULL
    )
    """,
)

_BOOKING_SELECT: Final = """
    SELECT b.*, i.idempotency_key, i.request_json
    FROM bookings AS b
    JOIN idempotency_records AS i ON i.booking_id = b.id
"""

# A pending booking whose scheduled outcome is due becomes terminal. The guard on
# status = 'pending' is what keeps terminal outcomes from ever changing again.
_SETTLE_DUE: Final = """
    UPDATE bookings
    SET status = resolve_to,
        updated_at_ms = max(resolve_at_ms, created_at_ms),
        failure_code = CASE WHEN resolve_to = 'failed' THEN resolve_failure_code END,
        failure_message = CASE WHEN resolve_to = 'failed' THEN resolve_failure_message END
    WHERE status = 'pending'
      AND resolve_to IS NOT NULL
      AND resolve_at_ms IS NOT NULL
      AND resolve_at_ms <= ?
"""


class UnknownSupplierError(Exception):
    """The supplied providerId is not a configured supplier."""


class OfferNotFoundError(Exception):
    """No offer has the supplied identifier."""


class BookingNotFoundError(Exception):
    """No booking has the supplied identifier."""


class BookingRejectedError(Exception):
    """A createBooking request was rejected; nothing was created or bound."""

    def __init__(self, code: RejectionCode) -> None:
        super().__init__(code)
        self.code: RejectionCode = code


class InvalidTransitionError(Exception):
    """A booking outcome can only be set while the booking is pending."""

    def __init__(self, current: BookingStatus) -> None:
        super().__init__(current)
        self.current: BookingStatus = current


def is_busy_error(exc: sqlite3.OperationalError) -> bool:
    """True when SQLite gave up waiting for a lock (nothing was written)."""
    return exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _supplier_from_row(row: sqlite3.Row) -> SupplierRecord:
    return SupplierRecord(
        provider_id=row["provider_id"],
        name=row["name"],
        categories=tuple(json.loads(row["categories"])),
        mode=row["mode"],
        latency_ms=row["latency_ms"],
        retry_after=row["retry_after"],
    )


def _offer_from_row(row: sqlite3.Row) -> OfferRecord:
    return OfferRecord(
        id=row["id"],
        provider_id=row["provider_id"],
        category=row["category"],
        title=row["title"],
        description=row["description"],
        destination=row["destination"],
        origin=row["origin"],
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        travelers=row["travelers"],
        price_cents=row["price_cents"],
        revision_no=row["revision_no"],
        available=bool(row["available"]),
        valid_until_ms=row["valid_until_ms"],
        restrictions=tuple(json.loads(row["restrictions"])),
    )


def _booking_from_row(row: sqlite3.Row) -> BookingRecord:
    return BookingRecord(
        id=row["id"],
        caller=row["caller"],
        client_reference=row["client_reference"],
        idempotency_key=row["idempotency_key"],
        request_json=row["request_json"],
        offer_id=row["offer_id"],
        offer_snapshot_json=row["offer_snapshot"],
        status=row["status"],
        failure_code=row["failure_code"],
        failure_message=row["failure_message"],
        created_at_ms=row["created_at_ms"],
        updated_at_ms=row["updated_at_ms"],
        resolve_at_ms=row["resolve_at_ms"],
        resolve_to=row["resolve_to"],
    )


def _fault_from_row(row: sqlite3.Row) -> FaultRecord:
    return FaultRecord(
        id=row["id"],
        operation=row["operation"],
        kind=row["kind"],
        remaining=row["remaining"],
        delay_ms=row["delay_ms"],
        retry_after=row["retry_after"],
    )


def location_key(name: str) -> str:
    """Case-insensitive comparison key for destination and origin names."""
    return name.casefold()


class Store:
    """All mock state, kept in one SQLite file."""

    def __init__(
        self,
        path: Path,
        *,
        quote_ttl_seconds: int,
        busy_timeout_ms: int = 5000,
        fixtures_path: Path | None = None,
    ) -> None:
        self._path = path
        self._quote_ttl_ms = quote_ttl_seconds * 1000
        self._busy_timeout_ms = busy_timeout_ms
        self._fixtures_path = fixtures_path

    # ------------------------------------------------------------------ connections

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        conn = sqlite3.connect(
            self._path, timeout=self._busy_timeout_ms / 1000, isolation_level=None
        )
        try:
            conn.row_factory = sqlite3.Row
            conn.execute(f"PRAGMA busy_timeout = {int(self._busy_timeout_ms)}")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA synchronous = FULL")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _write(self) -> Generator[sqlite3.Connection]:
        """One ``BEGIN IMMEDIATE`` transaction: committed on success, rolled back on error."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # ---------------------------------------------------------------- initialization

    def initialize(self) -> None:
        """Create the schema and load fixtures once, if the database has no offers yet."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fixtures = load_fixtures(self._fixtures_path)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version not in (0, SCHEMA_VERSION):
                raise RuntimeError(
                    f"{self._path} has schema version {version}, expected {SCHEMA_VERSION}; "
                    "delete the file to start from fixtures"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                for statement in _SCHEMA:
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                if conn.execute("SELECT 1 FROM offers LIMIT 1").fetchone() is None:
                    self._load_fixtures(conn, fixtures)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def reset(self) -> None:
        """Deliberate fixture reset: forget bookings, keys, faults and modes; reload fixtures."""
        fixtures = load_fixtures(self._fixtures_path)
        with self._write() as conn:
            for table in ("idempotency_records", "bookings", "faults", "offers", "suppliers"):
                conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
            conn.execute("DELETE FROM booking_outcome")
            conn.execute("DELETE FROM sqlite_sequence WHERE name = 'faults'")
            self._load_fixtures(conn, fixtures)

    def _load_fixtures(self, conn: sqlite3.Connection, fixtures: FixtureSet) -> None:
        valid_until = now_ms() + self._quote_ttl_ms
        for position, supplier in enumerate(fixtures.suppliers):
            conn.execute(
                "INSERT INTO suppliers (provider_id, position, name, categories) "
                "VALUES (?, ?, ?, ?)",
                (supplier.id, position, supplier.name, json.dumps(supplier.categories)),
            )
        for position, offer in enumerate(fixtures.offers):
            zone = parse_utc_offset(fixtures.utc_offset_of(offer.destination))
            conn.execute(
                "INSERT INTO offers (id, position, provider_id, category, title, description, "
                "destination, destination_key, origin, origin_key, starts_at, ends_at, "
                "local_start_date, local_end_date, travelers, price_cents, revision_no, "
                "available, valid_until_ms, restrictions) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                (
                    offer.id,
                    position,
                    offer.provider_id,
                    offer.category,
                    offer.title,
                    offer.description,
                    offer.destination,
                    location_key(offer.destination),
                    offer.origin,
                    None if offer.origin is None else location_key(offer.origin),
                    offer.starts_at,
                    offer.ends_at,
                    local_date(offer.starts_at, zone).isoformat(),
                    local_date(offer.ends_at, zone).isoformat(),
                    offer.travelers,
                    amount_to_cents(offer.price),
                    int(offer.available),
                    valid_until,
                    json.dumps(offer.restrictions),
                ),
            )
        default = OutcomePolicy()
        conn.execute(
            "INSERT INTO booking_outcome (id, mode, resolve_to, resolve_after_ms, "
            "failure_code, failure_message) VALUES (1, ?, ?, ?, ?, ?)",
            (
                default.mode,
                default.resolve_to,
                default.resolve_after_ms,
                default.failure_code,
                default.failure_message,
            ),
        )

    def ping(self) -> None:
        """Cheap liveness probe used by /healthz."""
        with self._connect() as conn:
            conn.execute("SELECT 1 FROM booking_outcome").fetchone()

    # ----------------------------------------------------------------------- offers

    def suppliers_for_search(
        self, category: Category, provider_id: str | None
    ) -> list[SupplierRecord]:
        """The suppliers a search queries: the named one, or all that serve the category."""
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM suppliers ORDER BY position").fetchall()
        suppliers = [_supplier_from_row(row) for row in rows]
        if provider_id is not None:
            named = [s for s in suppliers if s.provider_id == provider_id]
            if not named:
                raise UnknownSupplierError(provider_id)
            return named
        return [s for s in suppliers if category in s.categories]

    def supplier_of_offer(self, offer_id: str) -> SupplierRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT s.* FROM suppliers AS s JOIN offers AS o ON o.provider_id = s.provider_id "
                "WHERE o.id = ?",
                (offer_id,),
            ).fetchone()
        return None if row is None else _supplier_from_row(row)

    def search_offers(
        self,
        *,
        category: Category,
        destination: str,
        origin: str | None,
        starts_on: date,
        ends_on: date,
        travelers: int,
        provider_ids: Sequence[str],
    ) -> tuple[list[OfferRecord], int]:
        """Offers of the given suppliers that fit the party and the destination-local window.

        Returns the offers (expired quotes already refreshed) and the search instant.
        """
        if not provider_ids:
            return [], now_ms()
        placeholders = ", ".join("?" for _ in provider_ids)
        # Only "?" placeholders are interpolated; every value is bound as a parameter.
        sql = (
            "SELECT * FROM offers WHERE category = ? AND destination_key = ? AND travelers = ? "  # noqa: S608
            "AND local_start_date >= ? AND local_end_date <= ? "
            f"AND provider_id IN ({placeholders})"
        )
        params: list[object] = [
            category,
            location_key(destination),
            travelers,
            starts_on.isoformat(),
            ends_on.isoformat(),
            *provider_ids,
        ]
        if category == "transport":
            sql += " AND origin_key = ?"
            params.append(location_key(origin or ""))
        sql += " ORDER BY position"
        with self._write() as conn:
            now = now_ms()
            rows = conn.execute(sql, params).fetchall()
            offers = [self._refresh_if_expired(conn, _offer_from_row(row), now) for row in rows]
        return offers, now

    def get_offer(self, offer_id: str) -> OfferRecord | None:
        """Current terms of one offer; an expired quote is refreshed when still quotable."""
        with self._write() as conn:
            row = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
            if row is None:
                return None
            return self._refresh_if_expired(conn, _offer_from_row(row), now_ms())

    def _refresh_if_expired(
        self, conn: sqlite3.Connection, offer: OfferRecord, now: int
    ) -> OfferRecord:
        # Terms of an unavailable offer cannot be quoted, so its expired quote is left alone.
        if not offer.available or offer.valid_until_ms > now:
            return offer
        refreshed = replace(
            offer, revision_no=offer.revision_no + 1, valid_until_ms=now + self._quote_ttl_ms
        )
        conn.execute(
            "UPDATE offers SET revision_no = ?, valid_until_ms = ? WHERE id = ?",
            (refreshed.revision_no, refreshed.valid_until_ms, offer.id),
        )
        return refreshed

    def patch_offer(
        self,
        offer_id: str,
        *,
        price_cents: int | None,
        available: bool | None,
        valid_for_seconds: int | None,
    ) -> OfferRecord:
        """Control: change terms. The revision is bumped exactly when a term really changed."""
        with self._write() as conn:
            row = conn.execute("SELECT * FROM offers WHERE id = ?", (offer_id,)).fetchone()
            if row is None:
                raise OfferNotFoundError(offer_id)
            current = _offer_from_row(row)
            patched = current
            if price_cents is not None:
                patched = replace(patched, price_cents=price_cents)
            if available is not None:
                patched = replace(patched, available=available)
            if valid_for_seconds is not None:
                patched = replace(patched, valid_until_ms=now_ms() + valid_for_seconds * 1000)
            if patched == current:
                return current
            patched = replace(patched, revision_no=current.revision_no + 1)
            conn.execute(
                "UPDATE offers SET price_cents = ?, available = ?, valid_until_ms = ?, "
                "revision_no = ? WHERE id = ?",
                (
                    patched.price_cents,
                    int(patched.available),
                    patched.valid_until_ms,
                    patched.revision_no,
                    offer_id,
                ),
            )
            return patched

    # --------------------------------------------------------------------- bookings

    def create_booking(
        self, caller: str, idempotency_key: str, request: BookingRequest
    ) -> tuple[BookingRecord, bool]:
        """Accept a booking or replay an earlier acceptance, atomically.

        Returns ``(booking, created)``. Raises ``BookingRejectedError`` or
        ``OfferNotFoundError`` without writing anything.
        """
        with self._write() as conn:
            now = now_ms()

            # 1. An existing Idempotency-Key for this caller is resolved before anything else.
            known = conn.execute(
                "SELECT request_json, booking_id FROM idempotency_records "
                "WHERE caller = ? AND idempotency_key = ?",
                (caller, idempotency_key),
            ).fetchone()
            if known is not None:
                if known["request_json"] != request.canonical_json:
                    raise BookingRejectedError("IDEMPOTENCY_CONFLICT")
                conn.execute(_SETTLE_DUE, (now,))
                replayed = conn.execute(
                    _BOOKING_SELECT + " WHERE b.id = ?", (known["booking_id"],)
                ).fetchone()
                return _booking_from_row(replayed), False

            # 2. A new key must not reuse a clientReference that was already accepted.
            taken = conn.execute(
                "SELECT 1 FROM bookings WHERE caller = ? AND client_reference = ?",
                (caller, request.client_reference),
            ).fetchone()
            if taken is not None:
                raise BookingRejectedError("REFERENCE_CONFLICT")

            # 3. Current offer terms, checked under the same write lock as the insert.
            row = conn.execute("SELECT * FROM offers WHERE id = ?", (request.offer_id,)).fetchone()
            if row is None:
                raise OfferNotFoundError(request.offer_id)
            offer = _offer_from_row(row)
            if (
                offer.revision != request.expected_revision
                or offer.price_cents != request.expected_price_cents
                or now >= offer.valid_until_ms
            ):
                raise BookingRejectedError("OFFER_CHANGED")
            if not offer.available:
                raise BookingRejectedError("OFFER_UNAVAILABLE")

            # 4. Accept: the outcome follows the configured policy.
            policy = self._read_outcome(conn)
            failed = policy.mode == "failed"
            scheduled = policy.mode == "pending" and policy.resolve_after_ms is not None
            booking_id = f"booking-{uuid.uuid4().hex}"
            snapshot = Offer.from_record(offer).model_dump_json(by_alias=True, exclude_none=True)
            conn.execute(
                "INSERT INTO bookings (id, caller, client_reference, offer_id, offer_snapshot, "
                "status, failure_code, failure_message, created_at_ms, updated_at_ms, "
                "resolve_at_ms, resolve_to, resolve_failure_code, resolve_failure_message) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    booking_id,
                    caller,
                    request.client_reference,
                    offer.id,
                    snapshot,
                    policy.mode,
                    policy.failure_code if failed else None,
                    policy.failure_message if failed else None,
                    now,
                    now,
                    now + (policy.resolve_after_ms or 0) if scheduled else None,
                    policy.resolve_to if scheduled else None,
                    policy.failure_code if scheduled else None,
                    policy.failure_message if scheduled else None,
                ),
            )
            conn.execute(
                "INSERT INTO idempotency_records (caller, idempotency_key, request_json, "
                "booking_id, created_at_ms) VALUES (?, ?, ?, ?, ?)",
                (caller, idempotency_key, request.canonical_json, booking_id, now),
            )
            created = conn.execute(_BOOKING_SELECT + " WHERE b.id = ?", (booking_id,)).fetchone()
            return _booking_from_row(created), True

    def _settle_due(self) -> None:
        """Lazily apply scheduled outcomes; only takes the write lock when one is due."""
        now = now_ms()
        with self._connect() as conn:
            due = conn.execute(
                "SELECT 1 FROM bookings WHERE status = 'pending' AND resolve_to IS NOT NULL "
                "AND resolve_at_ms IS NOT NULL AND resolve_at_ms <= ? LIMIT 1",
                (now,),
            ).fetchone()
        if due is None:
            return
        with self._write() as conn:
            conn.execute(_SETTLE_DUE, (now,))

    def get_booking(self, caller: str, booking_id: str) -> BookingRecord | None:
        self._settle_due()
        with self._connect() as conn:
            row = conn.execute(
                _BOOKING_SELECT + " WHERE b.caller = ? AND b.id = ?", (caller, booking_id)
            ).fetchone()
        return None if row is None else _booking_from_row(row)

    def get_booking_by_reference(self, caller: str, client_reference: str) -> BookingRecord | None:
        self._settle_due()
        with self._connect() as conn:
            row = conn.execute(
                _BOOKING_SELECT + " WHERE b.caller = ? AND b.client_reference = ?",
                (caller, client_reference),
            ).fetchone()
        return None if row is None else _booking_from_row(row)

    def resolve_booking(
        self,
        booking_id: str,
        status: TerminalStatus,
        *,
        failure_code: str,
        failure_message: str,
    ) -> BookingRecord:
        """Control: give a pending booking its terminal outcome."""
        failed = status == "failed"
        with self._write() as conn:
            now = now_ms()
            conn.execute(_SETTLE_DUE, (now,))
            cursor = conn.execute(
                "UPDATE bookings SET status = ?, updated_at_ms = max(?, created_at_ms), "
                "failure_code = ?, failure_message = ? WHERE id = ? AND status = 'pending'",
                (
                    status,
                    now,
                    failure_code if failed else None,
                    failure_message if failed else None,
                    booking_id,
                ),
            )
            row = conn.execute(_BOOKING_SELECT + " WHERE b.id = ?", (booking_id,)).fetchone()
            if row is None:
                raise BookingNotFoundError(booking_id)
            booking = _booking_from_row(row)
            if cursor.rowcount != 1:
                raise InvalidTransitionError(booking.status)
            return booking

    # ---------------------------------------------------------------------- control

    def set_supplier_mode(
        self, provider_id: str, mode: SupplierMode, *, latency_ms: int, retry_after: int
    ) -> SupplierRecord:
        with self._write() as conn:
            cursor = conn.execute(
                "UPDATE suppliers SET mode = ?, latency_ms = ?, retry_after = ? "
                "WHERE provider_id = ?",
                (mode, latency_ms, retry_after, provider_id),
            )
            if cursor.rowcount != 1:
                raise UnknownSupplierError(provider_id)
            row = conn.execute(
                "SELECT * FROM suppliers WHERE provider_id = ?", (provider_id,)
            ).fetchone()
            return _supplier_from_row(row)

    def add_fault(
        self, operation: Operation, kind: FaultKind, *, count: int, delay_ms: int, retry_after: int
    ) -> FaultRecord:
        with self._write() as conn:
            cursor = conn.execute(
                "INSERT INTO faults (operation, kind, remaining, delay_ms, retry_after) "
                "VALUES (?, ?, ?, ?, ?)",
                (operation, kind, count, delay_ms, retry_after),
            )
            row = conn.execute("SELECT * FROM faults WHERE id = ?", (cursor.lastrowid,)).fetchone()
            return _fault_from_row(row)

    def list_faults(self) -> list[FaultRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM faults ORDER BY id").fetchall()
        return [_fault_from_row(row) for row in rows]

    def clear_faults(self) -> int:
        with self._write() as conn:
            return conn.execute("DELETE FROM faults").rowcount

    def pop_fault(self, operation: Operation) -> FaultRecord | None:
        """Take the oldest queued one-shot fault for ``operation``, if any."""
        with self._connect() as conn:
            queued = conn.execute(
                "SELECT 1 FROM faults WHERE operation = ? LIMIT 1", (operation,)
            ).fetchone()
        if queued is None:
            return None
        with self._write() as conn:
            row = conn.execute(
                "SELECT * FROM faults WHERE operation = ? ORDER BY id LIMIT 1", (operation,)
            ).fetchone()
            if row is None:
                return None
            fault = _fault_from_row(row)
            if fault.remaining <= 1:
                conn.execute("DELETE FROM faults WHERE id = ?", (fault.id,))
            else:
                conn.execute(
                    "UPDATE faults SET remaining = remaining - 1 WHERE id = ?", (fault.id,)
                )
            return fault

    def _read_outcome(self, conn: sqlite3.Connection) -> OutcomePolicy:
        row = conn.execute("SELECT * FROM booking_outcome WHERE id = 1").fetchone()
        return OutcomePolicy(
            mode=row["mode"],
            resolve_to=row["resolve_to"],
            resolve_after_ms=row["resolve_after_ms"],
            failure_code=row["failure_code"],
            failure_message=row["failure_message"],
        )

    def set_outcome(self, policy: OutcomePolicy) -> OutcomePolicy:
        with self._write() as conn:
            conn.execute(
                "UPDATE booking_outcome SET mode = ?, resolve_to = ?, resolve_after_ms = ?, "
                "failure_code = ?, failure_message = ? WHERE id = 1",
                (
                    policy.mode,
                    policy.resolve_to,
                    policy.resolve_after_ms,
                    policy.failure_code,
                    policy.failure_message,
                ),
            )
            return self._read_outcome(conn)

    def snapshot(self) -> StateSnapshot:
        """Everything the control API shows, read in one consistent transaction."""
        self._settle_due()
        with self._connect() as conn:
            conn.execute("BEGIN")
            try:
                suppliers = conn.execute("SELECT * FROM suppliers ORDER BY position").fetchall()
                faults = conn.execute("SELECT * FROM faults ORDER BY id").fetchall()
                bookings = conn.execute(
                    _BOOKING_SELECT + " ORDER BY b.created_at_ms, b.rowid"
                ).fetchall()
                offer_count = int(conn.execute("SELECT count(*) FROM offers").fetchone()[0])
                idempotency_count = int(
                    conn.execute("SELECT count(*) FROM idempotency_records").fetchone()[0]
                )
                outcome = self._read_outcome(conn)
            finally:
                conn.execute("ROLLBACK")
        return StateSnapshot(
            now_ms=now_ms(),
            suppliers=tuple(_supplier_from_row(row) for row in suppliers),
            faults=tuple(_fault_from_row(row) for row in faults),
            outcome=outcome,
            bookings=tuple(_booking_from_row(row) for row in bookings),
            offer_count=offer_count,
            idempotency_count=idempotency_count,
        )
