"""Money helpers: integer cents inside, contract decimal strings at the edge.

The contract encodes amounts as strings matching ``^(0|[1-9][0-9]*)\\.[0-9]{2}$``.
Conversions are pure integer and string operations; no ``float`` or ``Decimal`` is involved,
so no rounding can occur.
"""

from __future__ import annotations

import re
from typing import Final

# ``fullmatch`` is used on purpose: Python's ``$`` also matches before a trailing newline,
# which the contract's ECMA-262 pattern does not allow.
_AMOUNT_RE: Final = re.compile(r"(0|[1-9][0-9]*)\.([0-9]{2})")

CURRENCY: Final = "USD"


def is_amount(value: str) -> bool:
    """Return True when ``value`` is a contract money amount string."""
    return _AMOUNT_RE.fullmatch(value) is not None


def amount_to_cents(value: str) -> int:
    """Parse a contract amount string into integer cents."""
    match = _AMOUNT_RE.fullmatch(value)
    if match is None:
        raise ValueError(f"not a contract money amount: {value!r}")
    return int(match.group(1)) * 100 + int(match.group(2))


def cents_to_amount(cents: int) -> str:
    """Format integer cents as a contract amount string."""
    if cents < 0:
        raise ValueError("money amounts are nonnegative")
    major, minor = divmod(cents, 100)
    return f"{major}.{minor:02d}"
