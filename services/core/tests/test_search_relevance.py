"""Retrieval evaluation, deterministic part (guide: "reproducible evaluations of retrieval").

The golden cases live in evals/search_cases.json and are shared with the evaluation runner
(`make evals`), which runs the same cases against the full running stack. Each case states the
complete expected result in order, so precision and recall are both required to be 1.0.
"""

import json
from pathlib import Path

import pytest

from tests.conftest import Login, MockProvider, shared_trip

CASES = json.loads((Path(__file__).resolve().parents[3] / "evals" / "search_cases.json").read_text())["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
async def test_search_returns_the_expected_options_in_order(login: Login, provider: MockProvider, case: dict) -> None:
    trip, clients = await shared_trip(login)
    for supplier in case.get("suppliers_down", []):
        provider.supplier(supplier, "unavailable")
    response = await clients["carol"].post(f"/api/trips/{trip['id']}/search", json=case["query"])
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == case["status"], result["message"]
    assert [offer["id"] for offer in result["offers"]] == case["expected"]
