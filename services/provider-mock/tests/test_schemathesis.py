"""Schemathesis run against the live public API, driven by the unmodified openAPI.json.

The contract defines no ``links``, so Schemathesis cannot chain operations: this run checks
status codes, content types, headers and response schemas, that schema-invalid requests are
rejected, that authentication is enforced and that undeclared methods are refused. The
booking semantics are covered by the hand-written tests.
"""

# Schemathesis ships partially untyped signatures (bare ``dict``/``PathLike``/``Case``), so
# the "unknown type" reports of strict mode are switched off for this one file only.
# pyright: reportUnknownMemberType=false, reportUnknownParameterType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportMissingTypeArgument=false, reportUntypedFunctionDecorator=false

from __future__ import annotations

from collections import Counter

import pytest
import schemathesis
from schemathesis.checks import positive_data_acceptance
from schemathesis.config import SchemathesisConfig

from tests.support import CONTRACT_PATH, TOKEN_A, Contract, Control, LiveMock

SUPPLIERS = {"supplier-a", "supplier-b", "supplier-c"}
# (operation, HTTP status) -> number of generated requests, filled while the run executes.
SEEN: Counter[tuple[str, int]] = Counter()


@pytest.fixture
def api_schema(mock: LiveMock, control: Control) -> schemathesis.BaseSchema:
    """The contract file, pointed at the live mock, on freshly reset fixtures."""
    config = SchemathesisConfig.from_dict(
        {
            # The credential goes through the security scheme (not a plain header) so the
            # "ignored auth" check knows which requests were sent with valid credentials.
            "auth": {"openapi": {"providerToken": {"bearer": TOKEN_A}}},
            "generation": {"mode": "all", "max-examples": 200, "deterministic": True},
        }
    )
    loaded = schemathesis.openapi.from_path(CONTRACT_PATH, config=config)
    loaded.config.update(base_url=mock.public_url)
    return loaded


schema = schemathesis.pytest.from_fixture("api_schema")


def _contract_mandated_400(case: schemathesis.Case, status: int, contract: Contract) -> bool:
    """Schema-valid searches that the contract's prose still requires to be rejected.

    "startsOn must be on or before endsOn." and "an unknown supplier returns 400" are not
    expressible in the SearchRequest JSON Schema, so Schemathesis would otherwise report
    these documented 400 answers as "schema-valid request rejected".
    """
    body: object = case.body
    if case.operation.label != "POST /offers/search" or status != 400:
        return False
    if not isinstance(body, dict) or not contract.is_valid("SearchRequest", body):
        return False
    provider_id: object = body.get("providerId")
    starts_on = str(body["startsOn"])
    ends_on = str(body["endsOn"])
    return (provider_id is not None and provider_id not in SUPPLIERS) or starts_on > ends_on


@schema.parametrize()
def test_public_api_conforms_to_the_contract(case: schemathesis.Case, contract: Contract) -> None:
    """Contract, info: "Implement this provider as a mock and integrate the application
    through HTTP."

    Every generated request (contract examples, boundary values, random valid and invalid
    data) must get a documented status with a body and headers that fit the contract.
    """
    response = case.call()
    SEEN[(case.operation.label, response.status_code)] += 1
    excluded = []
    if _contract_mandated_400(case, response.status_code, contract):
        excluded.append(positive_data_acceptance)
    case.validate_response(response, excluded_checks=excluded)


def test_schemathesis_run_reached_real_behaviour() -> None:
    """Guards against a vacuous run: the generated requests must have reached successful
    answers and each documented error class, not only "not found"."""
    if not SEEN:
        pytest.skip("the Schemathesis run was not selected")
    by_operation: dict[str, set[int]] = {}
    for (operation, status), _count in SEEN.items():
        by_operation.setdefault(operation, set()).add(status)

    assert set(by_operation) == {
        "POST /offers/search",
        "GET /offers/{offerId}",
        "POST /bookings",
        "GET /bookings/by-reference/{clientReference}",
        "GET /bookings/{bookingId}",
    }
    assert {200, 400, 401} <= by_operation["POST /offers/search"]
    assert {200, 401, 404} <= by_operation["GET /offers/{offerId}"]
    assert {200, 201, 400, 401, 404, 409} <= by_operation["POST /bookings"]
    assert {200, 401, 404} <= by_operation["GET /bookings/by-reference/{clientReference}"]
    assert {401, 404} <= by_operation["GET /bookings/{bookingId}"]
    assert all(status < 500 for statuses in by_operation.values() for status in statuses)
    assert sum(SEEN.values()) >= 500
