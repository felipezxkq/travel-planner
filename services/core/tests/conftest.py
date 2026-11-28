"""Test infrastructure.

Nothing is faked: tests use a real PostgreSQL (schema built by the real migrations) and the real
provider mock running as a separate process, reached over HTTP through the public contract. Tests
(not the application) drive the mock's control API to reproduce failures.
"""

import asyncio
import os
import socket
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
import sqlalchemy
import uvicorn
from alembic import command
from alembic.config import Config
from pydantic import SecretStr
from sqlalchemy import text

from travel_core import clock
from travel_core.api import create_app
from travel_core.config import Settings
from travel_core.runtime import Runtime
from travel_core.seed import seed_users

CORE_DIR = Path(__file__).resolve().parents[1]
MOCK_DIR = CORE_DIR.parent / "provider-mock"
TEST_DB_URL = os.environ.get("TP_TEST_DATABASE_URL", "postgresql+psycopg://travel:travel@localhost:55432/travel_test")
PROVIDER_TOKEN = "travel-demo-token"

Login = Callable[[str], Awaitable[httpx.AsyncClient]]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def migrated_db() -> str:
    """A clean schema built by running the real Alembic migrations."""
    engine = sqlalchemy.create_engine(TEST_DB_URL, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()
    config = Config(str(CORE_DIR / "alembic.ini"))
    config.set_main_option("script_location", str(CORE_DIR / "migrations"))
    config.set_main_option("sqlalchemy.url", TEST_DB_URL)
    command.upgrade(config, "head")
    return TEST_DB_URL


class MockProvider:
    """Handle to the provider mock process. `control` is for tests only; the application never uses it."""

    def __init__(self, public_port: int, control_port: int, db_path: Path, process: subprocess.Popen[bytes]):
        self.base_url = f"http://127.0.0.1:{public_port}/v1"
        self.control_url = f"http://127.0.0.1:{control_port}"
        self.public_port = public_port
        self.control_port = control_port
        self.db_path = db_path
        self.process = process
        self.control = httpx.Client(base_url=self.control_url, timeout=10)

    def reset(self) -> None:
        self.control.post("/control/reset").raise_for_status()

    def state(self) -> dict:
        response = self.control.get("/control/state")
        response.raise_for_status()
        return response.json()

    def bookings(self) -> list[dict]:
        """Every booking the provider holds (all callers), as contract Booking bodies."""
        return [entry["booking"] for entry in self.state()["bookings"]]

    def supplier(self, provider_id: str, mode: str, **extra: int) -> None:
        self.control.put(f"/control/suppliers/{provider_id}", json={"mode": mode, **extra}).raise_for_status()

    def patch_offer(self, offer_id: str, **changes: object) -> None:
        self.control.patch(f"/control/offers/{offer_id}", json=changes).raise_for_status()

    def fault(self, operation: str, kind: str, *, count: int = 1, delay_ms: int = 0) -> None:
        body = {"operation": operation, "kind": kind, "count": count, "delay_ms": delay_ms}
        self.control.post("/control/faults", json=body).raise_for_status()

    def booking_outcome(self, mode: str, **extra: object) -> None:
        self.control.put("/control/booking-outcome", json={"mode": mode, **extra}).raise_for_status()

    def resolve_booking(self, booking_id: str, status: str) -> None:
        self.control.post(f"/control/bookings/{booking_id}/resolve", json={"status": status}).raise_for_status()


def start_mock(db_path: Path, public_port: int, control_port: int) -> subprocess.Popen[bytes]:
    env = {
        **os.environ,
        "MOCK_DB_PATH": str(db_path),
        "MOCK_PUBLIC_PORT": str(public_port),
        "MOCK_CONTROL_PORT": str(control_port),
        "MOCK_LOG_LEVEL": "WARNING",
        "MOCK_SHUTDOWN_GRACE_SECONDS": "0",
    }
    env.pop("VIRTUAL_ENV", None)
    process = subprocess.Popen(
        ["uv", "run", "--project", str(MOCK_DIR), "python", "-m", "provider_mock"],
        cwd=MOCK_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=sys.stderr,
    )
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("provider mock exited during startup")
        try:
            if httpx.get(f"http://127.0.0.1:{control_port}/healthz", timeout=1).status_code == 200:
                return process
        except httpx.HTTPError:
            time.sleep(0.2)
    process.kill()
    raise RuntimeError("provider mock did not become healthy")


@pytest.fixture(scope="session")
def mock_process(tmp_path_factory: pytest.TempPathFactory) -> Iterator[MockProvider]:
    db_path = tmp_path_factory.mktemp("mock") / "mock.sqlite"
    public_port, control_port = _free_port(), _free_port()
    process = start_mock(db_path, public_port, control_port)
    handle = MockProvider(public_port, control_port, db_path, process)
    yield handle
    handle.control.close()
    handle.process.terminate()
    try:
        handle.process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        handle.process.kill()


@pytest.fixture
def provider(mock_process: MockProvider) -> MockProvider:
    """The provider mock, reset to its fixtures before each test."""
    mock_process.reset()
    return mock_process


@pytest.fixture
def settings(migrated_db: str, tmp_path: Path, mock_process: MockProvider) -> Settings:
    return Settings(
        database_url=migrated_db,
        documents_dir=tmp_path / "documents",
        session_secret=SecretStr("test-secret-not-used-anywhere-else-0123456789"),
        provider_base_url=mock_process.base_url,
        provider_token=SecretStr(PROVIDER_TOKEN),
        provider_deadline_s=2.0,
        provider_read_timeout_s=2.0,
        provider_booking_deadline_s=1.0,
        lease_seconds=8,
        booking_backoff_base_s=0.0,
        booking_backoff_max_s=0.0,
        booking_pending_poll_s=0.0,
        booking_finality_margin_s=0.5,
        search_cache_ttl_s=0,
        sse_heartbeat_s=0.3,
        mcp_allowed_hosts="localhost,localhost:*,127.0.0.1,127.0.0.1:*",
        log_level="WARNING",
    )


@pytest_asyncio.fixture
async def rt(settings: Settings) -> AsyncIterator[Runtime]:
    runtime = Runtime.build(settings)
    async with runtime.engine.begin() as conn:
        tables = (
            await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'")
            )
        ).scalars()
        await conn.execute(text("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE"))
    await seed_users(runtime)
    yield runtime
    clock.set_clock(None)
    await runtime.aclose()


@pytest_asyncio.fixture
async def app(rt: Runtime):
    application = create_app(rt)
    ready, stop = asyncio.Event(), asyncio.Event()

    async def run_lifespan() -> None:
        # Entered and exited in one task: the MCP session manager uses an anyio task group,
        # which must be closed by the task that opened it.
        async with application.router.lifespan_context(application):
            await application.state.hub.connected.wait()
            ready.set()
            await stop.wait()

    task = asyncio.create_task(run_lifespan())
    waiter = asyncio.create_task(ready.wait())
    await asyncio.wait({task, waiter}, timeout=15, return_when=asyncio.FIRST_COMPLETED)
    if not ready.is_set():
        waiter.cancel()
        task.cancel()
        raise RuntimeError("application did not start") from (task.exception() if task.done() else None)
    yield application
    stop.set()
    await asyncio.wait_for(task, timeout=15)


@pytest_asyncio.fixture
async def login(app) -> AsyncIterator[Login]:
    """Sign in as a test identity and get an HTTP client holding that session."""
    clients: list[httpx.AsyncClient] = []

    async def _login(handle: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost")
        response = await client.post("/api/session", json={"handle": handle})
        assert response.status_code == 200, response.text
        clients.append(client)
        return client

    yield _login
    for client in clients:
        await client.aclose()


@pytest_asyncio.fixture
async def live_url(app) -> AsyncIterator[str]:
    """The same app served on a real socket, for streaming (SSE) and MCP client tests."""
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    for _ in range(200):
        if server.started:
            break
        await asyncio.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    server.force_exit = True
    await asyncio.wait_for(task, timeout=10)


TRIP = {
    "name": "Lisbon in June",
    "destinations": ["Lisbon"],
    "starts_on": "2030-06-10",
    "ends_on": "2030-06-13",
    "travelers": 2,
    "budget": "1500.00",
}


async def make_trip(client: httpx.AsyncClient, **overrides: object) -> dict:
    response = await client.post("/api/trips", json={**TRIP, **overrides})
    assert response.status_code == 201, response.text
    return response.json()


async def user_id(client: httpx.AsyncClient, handle: str) -> str:
    users = (await client.get("/api/users")).json()
    return next(u["id"] for u in users if u["handle"] == handle)


async def share(owner: httpx.AsyncClient, trip_id: str, handle: str, role: str) -> None:
    trip = (await owner.get(f"/api/trips/{trip_id}")).json()
    target = await user_id(owner, handle)
    response = await owner.put(f"/api/trips/{trip_id}/members/{target}", json={"role": role, "base_seq": trip["seq"]})
    assert response.status_code == 200, response.text


async def shared_trip(login: Login) -> tuple[dict, dict[str, httpx.AsyncClient]]:
    """Alice organizes; Bob edits; Carol views; Dave is not a participant."""
    clients = {name: await login(name) for name in ("alice", "bob", "carol", "dave")}
    trip = await make_trip(clients["alice"])
    await share(clients["alice"], trip["id"], "bob", "editor")
    await share(clients["alice"], trip["id"], "carol", "viewer")
    return trip, clients


async def trip_view(client: httpx.AsyncClient, trip_id: str) -> dict:
    response = await client.get(f"/api/trips/{trip_id}")
    assert response.status_code == 200, response.text
    return response.json()
