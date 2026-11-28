"""Money handling.

Rule (documented in docs/architecture.md): amounts are USD, stored and computed as integer cents.
The wire format is the provider contract's string with exactly two fraction digits. The only
arithmetic performed is integer addition and subtraction, so no rounding ever occurs and totals
are exactly reproducible. Floats and Decimals never carry money in this system.
"""

import re
from typing import Annotated

from pydantic import BeforeValidator, PlainSerializer, WithJsonSchema

MONEY_PATTERN = r"^(0|[1-9][0-9]*)\.[0-9]{2}$"
_MONEY_RE = re.compile(MONEY_PATTERN)
# Postgres BIGINT upper bound; far above any realistic amount, and it keeps arithmetic exact.
MAX_CENTS = 9_223_372_036_854_775_807


class MoneyError(ValueError):
    pass


def parse_money(value: object) -> int:
    """Parse the contract string (for example "420.00") into integer cents.

    Rejects numbers, exponent notation, extra or missing fraction digits, signs and whitespace.
    """
    if not isinstance(value, str):
        raise MoneyError("amount must be a string such as '420.00', not a number")
    if not _MONEY_RE.fullmatch(value):
        raise MoneyError("amount must be a nonnegative decimal string with exactly two fraction digits")
    whole, fraction = value.split(".")
    cents = int(whole) * 100 + int(fraction)
    if cents > MAX_CENTS:
        raise MoneyError("amount is too large")
    return cents


def format_money(cents: int) -> str:
    """Format nonnegative integer cents as the contract string."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise MoneyError("cents must be an integer")
    if cents < 0:
        raise MoneyError("cents must be nonnegative")
    return f"{cents // 100}.{cents % 100:02d}"


def format_signed_money(cents: int) -> str:
    """Format a difference (for example remaining budget), which may be negative."""
    if isinstance(cents, bool) or not isinstance(cents, int):
        raise MoneyError("cents must be an integer")
    return ("-" if cents < 0 else "") + format_money(abs(cents))


def _validate_cents(value: object) -> int:
    if isinstance(value, bool):
        raise MoneyError("amount must be a string such as '420.00'")
    if isinstance(value, int):
        # Internal construction from integer cents.
        if value < 0 or value > MAX_CENTS:
            raise MoneyError("cents out of range")
        return value
    return parse_money(value)


_MONEY_SCHEMA = WithJsonSchema({"type": "string", "pattern": MONEY_PATTERN, "examples": ["420.00"]})

# Response/internal field type: built from integer cents in code, contract string on the wire.
Cents = Annotated[int, BeforeValidator(_validate_cents), PlainSerializer(format_money, return_type=str), _MONEY_SCHEMA]

# Request field type: accepts ONLY the contract string. A JSON number is rejected rather than
# guessed at (420 could mean 420 dollars or 420 cents).
MoneyIn = Annotated[int, BeforeValidator(parse_money), PlainSerializer(format_money, return_type=str), _MONEY_SCHEMA]

# Same, but allows negative values; output only (differences such as remaining budget).
SignedCents = Annotated[
    int,
    PlainSerializer(format_signed_money, return_type=str),
    WithJsonSchema({"type": "string", "pattern": r"^-?(0|[1-9][0-9]*)\.[0-9]{2}$", "examples": ["-35.50"]}),
]
