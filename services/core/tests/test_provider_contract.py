"""The provider adapter against the unmodified contract (guide: "Contract compliance", "Keep the supplied contract unchanged").

Two kinds of checks live here:
- conformance with docs/assignment/openAPI.json itself (examples parse, our requests validate);
- classification of responses the real mock cannot easily produce (wrong credential, proxies
  answering in the provider's place), using a stub transport. Behavior against the real mock is
  covered in test_bookings.py and test_search_itinerary.py.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
import jsonschema
import pytest
from pydantic import SecretStr, ValidationError

from tests.conftest import MockProvider
from travel_core.config import Settings
from travel_core.provider import wire
from travel_core.provider.client import ProviderClient
from travel_core.provider.types import (
    Accepted,
    ProviderRefused,
    ProviderUnreachable,
    Refused,
    SearchQuery,
    Uncertain,
)

REPO = Path(__file__).resolve().parents[3]
CONTRACT_DIR = REPO / "docs" / "assignment"
CONTRACT = json.loads((CONTRACT_DIR / "openAPI.json").read_text())

# SHA-256 of the files exactly as supplied. If one of these fails, an assignment file was edited.
SUPPLIED = {
    "openAPI.json": "9bf9b93e1083a76a373019562e5f3880466fe349b2afc5d1ea1c12f74c291be9",
    "prd.md": "94446e9a80c2874bcc7974f302ceb4fc827888ae62b64b9a45c8c339bd575b74",
    "candidate-guide.md": "c34dce17fc3d01988a848301c328c1137be7c3e3be803dbe2dc14355336e5038",
}


@pytest.mark.parametrize("name", sorted(SUPPLIED))
def test_supplied_assignment_files_are_unchanged(name: str) -> None:
    """Guide: "The supplied OpenAPI contract, unchanged." """
    assert hashlib.sha256((CONTRACT_DIR / name).read_bytes()).hexdigest() == SUPPLIED[name]


def validate(schema_name: str, instance: Any) -> None:
    schema = {"$ref": f"#/components/schemas/{schema_name}", "components": CONTRACT["components"]}
    jsonschema.validate(instance, schema, format_checker=jsonschema.FormatChecker())


def test_contract_examples_parse_with_our_models() -> None:
    examples = CONTRACT["components"]["examples"]
    hotel = wire.WireOffer.model_validate(examples["AccommodationOffer"]["value"]).to_domain()
    assert hotel.price_cents == 42000 and hotel.starts_at_raw == "2030-06-10T15:00:00+01:00"
    flight = wire.WireOffer.model_validate(examples["TransportOffer"]["value"]).to_domain()
    assert flight.origin == "London" and flight.price_cents == 28000
    raw = examples["ConfirmedBooking"]["value"]
    booking = wire.WireBooking.model_validate(raw).to_domain(raw)
    assert booking.status == "confirmed" and booking.offer.id == "offer-hotel-001"
    search = CONTRACT["paths"]["/offers/search"]["post"]["responses"]["200"]["content"]["application/json"]["examples"]
    for name in ("complete", "partial", "empty"):
        wire.WireSearchResponse.model_validate(search[name]["value"])


def test_requests_we_send_satisfy_the_contract() -> None:
    validate(
        "SearchRequest", wire.search_request_body(SearchQuery("accommodation", "lisbon", "2030-06-10", "2030-06-13", 2))
    )
    validate(
        "SearchRequest",
        wire.search_request_body(
            SearchQuery("transport", "lisbon", "2030-06-10", "2030-06-13", 2, origin="london", provider_id="supplier-b")
        ),
    )
    for cents in (0, 5, 42000, 123456789):
        body = wire.create_booking_body(client_reference="tp-abc", offer_id="offer-1", revision="r1", price_cents=cents)
        validate("CreateBookingRequest", body)


@pytest.mark.parametrize(
    "mutation",
    [
        {"price": {"amount": 420, "currency": "USD"}},  # a number instead of the string
        {"price": {"amount": "420.0", "currency": "USD"}},
        {"price": {"amount": "420.00", "currency": "EUR"}},
        {"startsAt": "2030-06-10T15:00:00"},  # no offset
        {"travelers": 0},
        {"unexpected": True},  # additionalProperties: false
        {"available": "yes"},
    ],
)
def test_responses_outside_the_contract_are_rejected(mutation: dict[str, Any]) -> None:
    """A provider response that breaks the contract is not silently coerced into our data."""
    offer = {**CONTRACT["components"]["examples"]["AccommodationOffer"]["value"], **mutation}
    with pytest.raises(ValidationError):
        wire.WireOffer.model_validate(offer)


# --- Classification with a stub transport ----------------------------------------------------


def client_returning(handler) -> ProviderClient:
    settings = Settings(
        provider_base_url="http://provider.test/v1",
        provider_token=SecretStr("t"),
        provider_booking_deadline_s=0.3,
        provider_deadline_s=0.3,
    )
    return ProviderClient(settings, transport=httpx.MockTransport(handler))


def error_body(code: str) -> dict[str, str]:
    return {"code": code, "message": "m", "requestId": "request-1"}


BODY = {
    "clientReference": "tp-1",
    "offerId": "o",
    "expectedOfferRevision": "r",
    "expectedPrice": {"amount": "1.00", "currency": "USD"},
}


@pytest.mark.parametrize(
    "status,code",
    [
        (400, "BAD_REQUEST"),
        (401, "UNAUTHORIZED"),
        (404, "NOT_FOUND"),
        (409, "OFFER_CHANGED"),
        (409, "OFFER_UNAVAILABLE"),
        (409, "IDEMPOTENCY_CONFLICT"),
        (409, "REFERENCE_CONFLICT"),
        (429, "RATE_LIMITED"),
        (503, "PROVIDER_UNAVAILABLE"),
    ],
)
async def test_contract_errors_are_definitive_answers(status: int, code: str) -> None:
    client = client_returning(lambda request: httpx.Response(status, json=error_body(code), headers={"Retry-After": "3"}))
    outcome = await client.create_booking(idempotency_key="k", body=BODY)
    assert isinstance(outcome, Refused) and (outcome.http_status, outcome.code, outcome.request_id) == (
        status,
        code,
        "request-1",
    )
    assert outcome.retry_after_s == (3 if status == 429 else None)
    await client.aclose()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, text="Internal Server Error"),
        httpx.Response(502, text="<html>bad gateway</html>"),
        httpx.Response(503, text="upstream connect error"),  # a 503 that is not the provider's own body
        httpx.Response(503, json=error_body("OFFER_CHANGED")),  # code does not belong to this status
        httpx.Response(409, json={"error": "conflict"}),
        httpx.Response(201, json={"id": "b"}),  # "success" that does not match the contract
        httpx.Response(200, text="not json"),
        httpx.Response(204),
    ],
)
async def test_anything_else_after_a_booking_post_is_uncertain(response: httpx.Response) -> None:
    """Only the provider's own contract body proves "nothing was created". Everything else is uncertainty."""
    client = client_returning(lambda request: response)
    assert isinstance(await client.create_booking(idempotency_key="k", body=BODY), Uncertain)
    await client.aclose()


async def test_timeouts_and_connection_failures_are_uncertain() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    def reset(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("reset by peer")

    def too_slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    for handler in (refuse, reset, too_slow):
        client = client_returning(handler)
        assert isinstance(await client.create_booking(idempotency_key="k", body=BODY), Uncertain)
        with pytest.raises(ProviderUnreachable):
            await client.get_offer("o")
        await client.aclose()


async def test_idempotency_key_and_exact_body_are_sent() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["key"] = request.headers["Idempotency-Key"]
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        raw = CONTRACT["components"]["examples"]["ConfirmedBooking"]["value"]
        return httpx.Response(201, json=raw)

    client = client_returning(handler)
    outcome = await client.create_booking(idempotency_key="key-123", body=BODY)
    assert isinstance(outcome, Accepted) and outcome.replay is False
    assert seen == {"key": "key-123", "auth": "Bearer t", "body": BODY}
    await client.aclose()


# --- Against the real mock -------------------------------------------------------------------


async def test_real_provider_responses_validate_against_the_contract(settings: Settings, provider: MockProvider) -> None:
    """Every body we actually receive from the provider is checked against the unmodified OpenAPI schemas."""
    async with httpx.AsyncClient(
        base_url=settings.provider_base_url, headers={"Authorization": "Bearer travel-demo-token"}
    ) as http:
        search = await http.post(
            "/offers/search",
            json={
                "category": "activity",
                "destination": "Lisbon",
                "startsOn": "2030-06-10",
                "endsOn": "2030-06-13",
                "travelers": 2,
            },
        )
        validate("SearchResponse", search.json())
        offer = (await http.get("/offers/offer-hotel-001")).json()
        validate("Offer", offer)
        body = wire.create_booking_body(
            client_reference="tp-contract", offer_id=offer["id"], revision=offer["revision"], price_cents=42000
        )
        created = await http.post("/bookings", json=body, headers={"Idempotency-Key": "key-contract"})
        assert created.status_code == 201
        validate("Booking", created.json())
        validate("Booking", (await http.get("/bookings/by-reference/tp-contract")).json())
        missing = await http.get("/bookings/by-reference/nope")
        assert missing.status_code == 404
        validate("Error", missing.json())


async def test_wrong_credential_is_reported_as_refused_not_as_data(settings: Settings, provider: MockProvider) -> None:
    client = ProviderClient(settings.model_copy(update={"provider_token": SecretStr("not-a-token")}))
    with pytest.raises(ProviderRefused) as caught:
        await client.get_offer("offer-hotel-001")
    assert caught.value.refused.code == "UNAUTHORIZED"
    outcome = await client.create_booking(idempotency_key="k", body=BODY)
    assert isinstance(outcome, Refused) and outcome.code == "UNAUTHORIZED"
    await client.aclose()
