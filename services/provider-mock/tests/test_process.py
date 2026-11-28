"""The real process: ``python -m provider_mock`` serves both ports and stops on SIGTERM."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx

from tests.support import HOTEL_SEARCH, Contract


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _wait_healthy(process: subprocess.Popen[bytes], urls: list[str]) -> None:
    deadline = time.monotonic() + 20
    while True:
        assert process.poll() is None, "process exited during startup"
        try:
            if all(httpx.get(url, timeout=1).status_code == 200 for url in urls):
                return
        except httpx.TransportError:
            pass
        assert time.monotonic() < deadline, "process did not become healthy"
        time.sleep(0.05)


def test_module_entry_point_serves_both_ports_and_handles_sigterm(
    tmp_path: Path, contract: Contract
) -> None:
    """Contract, servers: "Example local mock URL; configure the application provider URL
    rather than relying on this port."

    Ports, tokens, database path and quote lifetime all come from the environment; state
    written before SIGTERM is there when the process starts again.
    """
    public_port, control_port = _free_port(), _free_port()
    env = {
        **os.environ,
        "PROVIDER_TOKENS": "token-from-env, second-token",
        "MOCK_DB_PATH": str(tmp_path / "var" / "mock.sqlite"),
        "QUOTE_TTL_SECONDS": "120",
        "MOCK_HOST": "127.0.0.1",
        "MOCK_PUBLIC_PORT": str(public_port),
        "MOCK_CONTROL_PORT": str(control_port),
        "MOCK_SHUTDOWN_GRACE_SECONDS": "1",
    }
    public = f"http://127.0.0.1:{public_port}"
    control = f"http://127.0.0.1:{control_port}"
    auth = {"Authorization": "Bearer token-from-env"}

    def launch() -> subprocess.Popen[bytes]:
        process = subprocess.Popen([sys.executable, "-m", "provider_mock"], env=env)
        _wait_healthy(process, [f"{public}/healthz", f"{control}/healthz"])
        return process

    process = launch()
    try:
        search = httpx.post(f"{public}/v1/offers/search", json=HOTEL_SEARCH, headers=auth)
        contract.check_response("searchOffers", search)
        offer = search.json()["offers"][0]
        body = {
            "clientReference": "trip-1-hotel",
            "offerId": offer["id"],
            "expectedOfferRevision": offer["revision"],
            "expectedPrice": offer["price"],
        }
        created = httpx.post(
            f"{public}/v1/bookings", json=body, headers={**auth, "Idempotency-Key": "key-1"}
        )
        assert created.status_code == 201
        default_token = {"Authorization": "Bearer travel-demo-token"}
        assert (
            httpx.get(f"{public}/v1/offers/{offer['id']}", headers=default_token).status_code == 401
        )
        assert httpx.get(f"{control}/control/state").json()["counts"]["bookings"] == 1
        assert httpx.get(f"{public}/control/state", headers=auth).status_code == 404

        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=15) == 0
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)

    process = launch()
    try:
        again = httpx.get(f"{public}/v1/bookings/by-reference/trip-1-hotel", headers=auth)
        contract.check_response("getBookingByReference", again)
        assert again.json() == created.json()
    finally:
        process.send_signal(signal.SIGTERM)
        try:
            assert process.wait(timeout=15) == 0
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)


def test_sigterm_does_not_wait_forever_for_a_stalled_request(tmp_path: Path) -> None:
    """Control API only: a stalled answer must not keep the process alive after SIGTERM."""
    public_port, control_port = _free_port(), _free_port()
    env = {
        **os.environ,
        "PROVIDER_TOKENS": "travel-demo-token",
        "MOCK_DB_PATH": str(tmp_path / "mock.sqlite"),
        "MOCK_HOST": "127.0.0.1",
        "MOCK_PUBLIC_PORT": str(public_port),
        "MOCK_CONTROL_PORT": str(control_port),
        "MOCK_SHUTDOWN_GRACE_SECONDS": "1",
    }
    public = f"http://127.0.0.1:{public_port}"
    control = f"http://127.0.0.1:{control_port}"
    process = subprocess.Popen([sys.executable, "-m", "provider_mock"], env=env)
    try:
        _wait_healthy(process, [f"{public}/healthz", f"{control}/healthz"])
        fault = {"operation": "getOffer", "kind": "stall_after_commit", "delay_ms": 60_000}
        assert httpx.post(f"{control}/control/faults", json=fault).status_code == 201
        with httpx.Client(timeout=0.5) as client:
            try:
                client.get(
                    f"{public}/v1/offers/offer-hotel-001",
                    headers={"Authorization": "Bearer travel-demo-token"},
                )
            except httpx.ReadTimeout:
                pass
            else:
                raise AssertionError("the request should have stalled")

            started = time.monotonic()
            process.send_signal(signal.SIGTERM)
            process.wait(timeout=15)
        assert time.monotonic() - started < 10
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
