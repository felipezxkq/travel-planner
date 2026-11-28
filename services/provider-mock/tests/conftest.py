"""Shared fixtures: one live mock per session, reset through the control API before each test."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.support import TOKEN_A, TOKEN_B, Api, Contract, Control, LiveMock, start_mock


@pytest.fixture(scope="session")
def contract() -> Contract:
    return Contract()


@pytest.fixture(scope="session")
def mock(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveMock]:
    db_path: Path = tmp_path_factory.mktemp("mock") / "mock.sqlite"
    live = start_mock(db_path)
    yield live
    live.stop()


@pytest.fixture
def control(mock: LiveMock) -> Iterator[Control]:
    """The control client; the mock is reset to fixtures first, so tests are independent."""
    client = Control(mock)
    client.reset()
    yield client
    client.close()


@pytest.fixture
def api(mock: LiveMock, contract: Contract, control: Control) -> Iterator[Api]:
    """The first caller (travel-demo-token)."""
    client = Api(mock, contract, TOKEN_A)
    yield client
    client.close()


@pytest.fixture
def api_b(mock: LiveMock, contract: Contract, control: Control) -> Iterator[Api]:
    """A second, independent caller (travel-demo-token-2)."""
    client = Api(mock, contract, TOKEN_B)
    yield client
    client.close()


@pytest.fixture
def hotel(api: Api) -> dict[str, Any]:
    """The current terms of offer-hotel-001."""
    offer: dict[str, Any] = api.get_offer("offer-hotel-001").json()
    return offer
