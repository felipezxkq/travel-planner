"""Single source of 'now' so tests can control time inside the application.

The provider has its own clock; expiry shown to users is this application's local evaluation and
the provider re-validates atomically at booking time.
"""

from collections.abc import Callable
from datetime import UTC, datetime

_now: Callable[[], datetime] = lambda: datetime.now(UTC)  # noqa: E731


def utcnow() -> datetime:
    return _now()


def set_clock(fn: Callable[[], datetime] | None) -> None:
    """Test seam: replace or restore the clock."""
    global _now
    _now = fn if fn is not None else (lambda: datetime.now(UTC))
