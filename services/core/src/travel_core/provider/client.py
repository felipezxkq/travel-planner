"""HTTP adapter for the external travel provider (docs/assignment/openAPI.json).

Responsibilities:
- one shared connection pool, per-phase timeouts and an overall deadline for every call;
- separate concurrency lanes so interactive searches or the assistant cannot starve bookings;
- strict validation of every response against the contract;
- honest classification: only the provider's own contract error body counts as a definitive
  answer. Anything else after a booking POST was sent is `Uncertain`.

No retries happen here. Retry policy belongs to the caller, which knows whether a retry is safe.
"""

import asyncio
import hashlib
import logging
from typing import Any, Literal
from urllib.parse import quote

import httpx
from pydantic import ValidationError

from travel_core.config import Settings
from travel_core.provider import wire
from travel_core.provider.types import (
    Accepted,
    CreateOutcome,
    Offer,
    ProviderBooking,
    ProviderRefused,
    ProviderUnreachable,
    Refused,
    SearchQuery,
    SearchResult,
    Uncertain,
)

log = logging.getLogger(__name__)

Lane = Literal["interactive", "booking", "assistant"]


class ProviderClient:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None):
        self._settings = settings
        token = settings.provider_token.get_secret_value()
        self._http = httpx.AsyncClient(
            base_url=settings.provider_base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=httpx.Timeout(
                connect=settings.provider_connect_timeout_s,
                read=settings.provider_read_timeout_s,
                write=settings.provider_read_timeout_s,
                pool=settings.provider_connect_timeout_s,
            ),
            transport=transport,
        )
        self._lanes: dict[Lane, asyncio.Semaphore] = {
            "interactive": asyncio.Semaphore(settings.provider_interactive_concurrency),
            "booking": asyncio.Semaphore(settings.provider_booking_concurrency),
            "assistant": asyncio.Semaphore(settings.provider_assistant_concurrency),
        }
        # Non-secret label for the credential an intent was sent with. The contract scopes
        # idempotency keys and client references to the authenticated caller, so a retry with a
        # different credential would not be deduplicated.
        self.caller_label = "caller-" + hashlib.sha256(token.encode()).hexdigest()[:12]

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- Reads ---------------------------------------------------------------------------

    async def search_offers(self, query: SearchQuery, *, lane: Lane = "interactive") -> SearchResult:
        response = await self._read("POST", "/offers/search", lane, json=wire.search_request_body(query))
        return self._parse(response, wire.WireSearchResponse).to_domain()

    async def get_offer(self, offer_id: str, *, lane: Lane = "interactive") -> Offer:
        response = await self._read("GET", f"/offers/{quote(offer_id, safe='')}", lane)
        return self._parse(response, wire.WireOffer).to_domain()

    async def get_booking(self, booking_id: str, *, lane: Lane = "booking") -> ProviderBooking | None:
        return await self._read_booking(f"/bookings/{quote(booking_id, safe='')}", lane)

    async def get_booking_by_reference(self, client_reference: str, *, lane: Lane = "booking") -> ProviderBooking | None:
        """Returns None for the contract's 404: no visible accepted record at lookup time.

        A 404 is not proof that no booking will exist; an in-flight create may still complete.
        """
        return await self._read_booking(f"/bookings/by-reference/{quote(client_reference, safe='')}", lane)

    async def _read_booking(self, path: str, lane: Lane) -> ProviderBooking | None:
        try:
            response = await self._read("GET", path, lane)
        except ProviderRefused as exc:
            if exc.refused.http_status == 404 and exc.refused.code == "NOT_FOUND":
                return None
            raise
        model = self._parse(response, wire.WireBooking)
        return model.to_domain(response.json())

    async def _read(self, method: str, path: str, lane: Lane, *, json: Any = None) -> httpx.Response:
        """Perform a read. Raises ProviderRefused for contract errors, ProviderUnreachable otherwise."""
        try:
            async with self._lanes[lane], asyncio.timeout(self._settings.provider_deadline_s):
                response = await self._http.request(method, path, json=json)
        except TimeoutError as exc:
            raise ProviderUnreachable("provider did not answer within the deadline") from exc
        except httpx.HTTPError as exc:
            raise ProviderUnreachable(f"provider connection failed: {type(exc).__name__}") from exc
        if response.is_success:
            return response
        refused = _contract_error(response)
        if refused is None:
            raise ProviderUnreachable(f"provider returned an unreadable {response.status_code} response")
        raise ProviderRefused(refused)

    @staticmethod
    def _parse[T: wire.BaseModel](response: httpx.Response, model: type[T]) -> T:
        try:
            return model.model_validate_json(response.content)
        except ValidationError as exc:
            log.warning("provider response failed contract validation: %s", exc.errors(include_input=False)[:3])
            raise ProviderUnreachable("provider response did not match the contract") from exc

    # --- The one write -------------------------------------------------------------------

    async def create_booking(self, *, idempotency_key: str, body: dict[str, Any]) -> CreateOutcome:
        """POST /bookings. Never raises for provider behavior: the outcome is always classified.

        Cancellation propagates (after which the caller must treat the attempt as uncertain).
        """
        try:
            async with self._lanes["booking"], asyncio.timeout(self._settings.provider_booking_deadline_s):
                response = await self._http.post("/bookings", json=body, headers={"Idempotency-Key": idempotency_key})
        except TimeoutError:
            return Uncertain("no response within the deadline")
        except httpx.HTTPError as exc:
            return Uncertain(f"connection failed: {type(exc).__name__}")

        if response.status_code in (200, 201):
            try:
                model = wire.WireBooking.model_validate_json(response.content)
                booking = model.to_domain(response.json())
            except (ValidationError, ValueError):
                return Uncertain("success response did not match the contract", response.status_code)
            return Accepted(booking=booking, replay=response.status_code == 200)

        refused = _contract_error(response)
        if refused is None:
            # For example a 500, or a 503 produced by something in between that is not the provider.
            return Uncertain("error response did not match the contract", response.status_code)
        return refused


# Which contract error codes are legitimate for which status. A mismatch means the body cannot be trusted.
_CODES_BY_STATUS: dict[int, frozenset[str]] = {
    400: frozenset({"BAD_REQUEST"}),
    401: frozenset({"UNAUTHORIZED"}),
    404: frozenset({"NOT_FOUND"}),
    409: frozenset({"OFFER_CHANGED", "OFFER_UNAVAILABLE", "IDEMPOTENCY_CONFLICT", "REFERENCE_CONFLICT"}),
    429: frozenset({"RATE_LIMITED"}),
    503: frozenset({"PROVIDER_UNAVAILABLE"}),
}


def _contract_error(response: httpx.Response) -> Refused | None:
    allowed = _CODES_BY_STATUS.get(response.status_code)
    if allowed is None:
        return None
    try:
        error = wire.WireError.model_validate_json(response.content)
    except ValidationError:
        return None
    if error.code not in allowed:
        return None
    retry_after: int | None = None
    if response.status_code == 429:
        raw = response.headers.get("Retry-After", "")
        retry_after = int(raw) if raw.isdigit() and int(raw) >= 1 else None
    return Refused(
        http_status=response.status_code,
        code=error.code,
        message=error.message,
        request_id=error.requestId,
        retry_after_s=retry_after,
    )
