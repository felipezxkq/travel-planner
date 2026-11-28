"""Wall-clock helpers. Instants are stored as integer epoch milliseconds (UTC)."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime, timedelta, timezone


def now_ms() -> int:
    """Current wall-clock time as epoch milliseconds. The mock has no controllable clock."""
    return time.time_ns() // 1_000_000


def format_instant(ms: int) -> str:
    """Render epoch milliseconds as an RFC 3339 UTC instant, e.g. 2030-06-01T12:15:00.000Z."""
    seconds, millis = divmod(ms, 1000)
    moment = datetime.fromtimestamp(seconds, UTC)
    return f"{moment:%Y-%m-%dT%H:%M:%S}.{millis:03d}Z"


def parse_utc_offset(offset: str) -> timezone:
    """Parse a fixed ``+HH:MM`` / ``-HH:MM`` offset."""
    if len(offset) != 6 or offset[0] not in "+-" or offset[3] != ":":
        raise ValueError(f"not a UTC offset: {offset!r}")
    sign = 1 if offset[0] == "+" else -1
    delta = timedelta(hours=int(offset[1:3]), minutes=int(offset[4:6]))
    return timezone(sign * delta)


def local_date(instant: str, zone: timezone) -> date:
    """Calendar date of an offset-carrying instant as seen in ``zone``."""
    moment = datetime.fromisoformat(instant)
    if moment.tzinfo is None:
        raise ValueError(f"instant has no UTC offset: {instant!r}")
    return moment.astimezone(zone).date()
