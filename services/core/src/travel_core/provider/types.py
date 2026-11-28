"""Domain types returned by the provider adapter.

Wire models (see `wire.py`) never leave the adapter; the rest of the application sees only these.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from travel_core.money import format_money


@dataclass(frozen=True, slots=True)
class Offer:
    id: str
    provider_id: str
    category: str
    title: str
    description: str
    destination: str
    origin: str | None
    starts_at: datetime
    ends_at: datetime
    starts_at_raw: str
    ends_at_raw: str
    travelers: int
    price_cents: int
    revision: str
    available: bool
    valid_until: datetime
    restrictions: tuple[str, ...]

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe snapshot (money as the contract string) for storing accepted terms."""
        return {
            "id": self.id,
            "provider_id": self.provider_id,
            "category": self.category,
            "title": self.title,
            "description": self.description,
            "destination": self.destination,
            "origin": self.origin,
            "starts_at": self.starts_at_raw,
            "ends_at": self.ends_at_raw,
            "travelers": self.travelers,
            "price": format_money(self.price_cents),
            "currency": "USD",
            "revision": self.revision,
            "available": self.available,
            "valid_until": self.valid_until.isoformat(),
            "restrictions": list(self.restrictions),
        }


@dataclass(frozen=True, slots=True)
class SupplierWarning:
    provider_id: str
    code: str
    message: str


@dataclass(frozen=True, slots=True)
class SearchQuery:
    category: str
    destination: str
    starts_on: str  # ISO date
    ends_on: str
    travelers: int
    origin: str | None = None
    provider_id: str | None = None


@dataclass(frozen=True, slots=True)
class SearchResult:
    offers: tuple[Offer, ...]
    partial: bool
    warnings: tuple[SupplierWarning, ...]
    searched_at: datetime


@dataclass(frozen=True, slots=True)
class ProviderBooking:
    id: str
    client_reference: str
    offer: Offer
    status: str  # pending | confirmed | failed
    created_at: datetime
    updated_at: datetime
    failure_code: str | None
    failure_message: str | None
    raw: dict[str, Any]  # the provider's JSON, kept verbatim as the immutable record


# --- Results of POST /bookings -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Accepted:
    """The provider holds a booking for this intent (201 new, or 200 idempotent replay)."""

    booking: ProviderBooking
    replay: bool


@dataclass(frozen=True, slots=True)
class Refused:
    """The provider answered with its own contract error body. `code` is the contract error code."""

    http_status: int
    code: str
    message: str
    request_id: str
    retry_after_s: int | None = None


@dataclass(frozen=True, slots=True)
class Uncertain:
    """No trustworthy answer: timeout, connection failure, cancellation, or an unreadable response.

    The request may or may not have been processed. Never treat this as a rejection.
    """

    reason: str
    http_status: int | None = None


CreateOutcome = Accepted | Refused | Uncertain


class ProviderError(Exception):
    """Base class for failures of read operations."""


class ProviderRefused(ProviderError):
    def __init__(self, refused: Refused):
        super().__init__(f"{refused.http_status} {refused.code}: {refused.message}")
        self.refused = refused


class ProviderUnreachable(ProviderError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
