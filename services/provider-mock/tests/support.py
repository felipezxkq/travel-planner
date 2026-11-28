"""Test support: the unmodified contract as a validator, a live mock, and thin HTTP clients."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

import httpx
from jsonschema import Draft202012Validator
from pydantic import SecretStr
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from provider_mock.auth import caller_id
from provider_mock.config import Settings
from provider_mock.server import MockRunner

CONTRACT_PATH: Final = Path(
    os.environ.get(
        "PROVIDER_CONTRACT_PATH",
        Path(__file__).resolve().parents[3] / "docs" / "assignment" / "openAPI.json",
    )
)
TOKEN_A: Final = "travel-demo-token"
TOKEN_B: Final = "travel-demo-token-2"
CALLER_A: Final = caller_id(TOKEN_A)
CALLER_B: Final = caller_id(TOKEN_B)
MONEY_PATTERN: Final = r"^(0|[1-9][0-9]*)\.[0-9]{2}$"

_CONTRACT_URI: Final = "urn:provider-contract"


def _pointer(*parts: str) -> str:
    return "".join("/" + part.replace("~", "~0").replace("/", "~1") for part in parts)


class Contract:
    """Validates real responses against the schemas of the unmodified openAPI.json."""

    def __init__(self, path: Path = CONTRACT_PATH) -> None:
        self.path = path
        self.text = path.read_text("utf-8")
        self.spec: dict[str, Any] = json.loads(self.text)
        resource: Resource[Any] = Resource(contents=self.spec, specification=DRAFT202012)
        empty: Registry[Any] = Registry()
        self._registry: Registry[Any] = empty.with_resource(_CONTRACT_URI, resource)
        self._operations: dict[str, tuple[str, str]] = {}
        for template, item in self.spec["paths"].items():
            for method, operation in item.items():
                self._operations[operation["operationId"]] = (template, method)

    def _validator(self, pointer: str) -> Any:
        # Returned as Any: the jsonschema stubs type instances too narrowly for ``object``.
        return Draft202012Validator(
            {"$ref": f"{_CONTRACT_URI}#{pointer}"},
            registry=self._registry,
            format_checker=Draft202012Validator.FORMAT_CHECKER,
        )

    def validate(self, schema_name: str, instance: object) -> None:
        """Validate ``instance`` against ``#/components/schemas/<schema_name>``."""
        self._validator(_pointer("components", "schemas", schema_name)).validate(instance)

    def is_valid(self, schema_name: str, instance: object) -> bool:
        validator = self._validator(_pointer("components", "schemas", schema_name))
        return bool(validator.is_valid(instance))

    def check_response(self, operation_id: str, response: httpx.Response) -> None:
        """The status must be documented for the operation and the body and headers must fit."""
        template, method = self._operations[operation_id]
        responses: dict[str, Any] = self.spec["paths"][template][method]["responses"]
        status = str(response.status_code)
        assert status in responses, f"{operation_id} answered undocumented status {status}"
        definition: dict[str, Any] = responses[status]
        base = ("paths", template, method, "responses", status)
        if "$ref" in definition:
            name = str(definition["$ref"]).rsplit("/", 1)[1]
            definition = self.spec["components"]["responses"][name]
            base = ("components", "responses", name)
        assert response.headers["content-type"].split(";")[0] == "application/json"
        pointer = _pointer(*base, "content", "application/json", "schema")
        self._validator(pointer).validate(response.json())
        for header in definition.get("headers", {}):
            assert header in response.headers, f"{status} response lacks the {header} header"
            value: object = response.headers[header]
            if definition["headers"][header]["schema"].get("type") == "integer":
                value = int(str(value))
            self._validator(_pointer(*base, "headers", header, "schema")).validate(value)


@dataclass
class LiveMock:
    """The real mock, served by uvicorn on ephemeral ports in a background thread."""

    public_url: str
    control_url: str
    public_root: str
    db_path: Path
    _runner: MockRunner = field(repr=False)
    _thread: threading.Thread = field(repr=False)

    def stop(self) -> None:
        self._runner.request_shutdown()
        self._thread.join(timeout=15)
        assert not self._thread.is_alive(), "mock did not shut down"


def _listening_socket() -> socket.socket:
    # proto must be explicit: asyncio only sets TCP_NODELAY on sockets whose proto is TCP,
    # and without it every response would wait ~40 ms for a delayed ACK.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    return sock


def start_mock(db_path: Path, *, quote_ttl_seconds: int = 900) -> LiveMock:
    """Start the mock exactly as ``python -m provider_mock`` would, on free local ports."""
    settings = Settings(
        provider_tokens=SecretStr(f"{TOKEN_A},{TOKEN_B}"),
        mock_db_path=db_path,
        mock_fixtures_path=None,
        quote_ttl_seconds=quote_ttl_seconds,
        mock_host="127.0.0.1",
        mock_busy_timeout_ms=5000,
        mock_shutdown_grace_seconds=1,
    )
    runner = MockRunner(settings)
    public_socket, control_socket = _listening_socket(), _listening_socket()
    public_port = public_socket.getsockname()[1]
    control_port = control_socket.getsockname()[1]

    def serve() -> None:
        asyncio.run(
            runner.serve(
                public_socket=public_socket, control_socket=control_socket, handle_signals=False
            )
        )

    thread = threading.Thread(target=serve, name="provider-mock", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not runner.started:
        assert thread.is_alive(), "mock exited during startup"
        assert time.monotonic() < deadline, "mock did not start"
        time.sleep(0.01)
    return LiveMock(
        public_url=f"http://127.0.0.1:{public_port}/v1",
        control_url=f"http://127.0.0.1:{control_port}",
        public_root=f"http://127.0.0.1:{public_port}",
        db_path=db_path,
        _runner=runner,
        _thread=thread,
    )


class Api:
    """A caller of the public API. Every response is checked against the contract."""

    def __init__(self, mock: LiveMock, contract: Contract, token: str | None = TOKEN_A) -> None:
        headers = {} if token is None else {"Authorization": f"Bearer {token}"}
        self.contract = contract
        self.http = httpx.Client(base_url=mock.public_url, headers=headers, timeout=10)

    def close(self) -> None:
        self.http.close()

    def _checked(self, operation_id: str, response: httpx.Response) -> httpx.Response:
        self.contract.check_response(operation_id, response)
        return response

    def search(self, body: object, **kwargs: Any) -> httpx.Response:
        return self._checked("searchOffers", self.http.post("/offers/search", json=body, **kwargs))

    def search_raw(self, content: bytes | str, **kwargs: Any) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        response = self.http.post("/offers/search", content=content, headers=headers, **kwargs)
        return self._checked("searchOffers", response)

    def get_offer(self, offer_id: str, **kwargs: Any) -> httpx.Response:
        return self._checked("getOffer", self.http.get(f"/offers/{offer_id}", **kwargs))

    def create_booking(
        self, body: object, key: str | None, *, timeout: float | None = None
    ) -> httpx.Response:
        headers = {} if key is None else {"Idempotency-Key": key}
        response = self.http.post(
            "/bookings", json=body, headers=headers, timeout=10 if timeout is None else timeout
        )
        return self._checked("createBooking", response)

    def create_booking_raw(self, content: bytes | str, key: str) -> httpx.Response:
        headers = {"Content-Type": "application/json", "Idempotency-Key": key}
        response = self.http.post("/bookings", content=content, headers=headers)
        return self._checked("createBooking", response)

    def by_reference(self, client_reference: str) -> httpx.Response:
        response = self.http.get(f"/bookings/by-reference/{client_reference}")
        return self._checked("getBookingByReference", response)

    def get_booking(self, booking_id: str) -> httpx.Response:
        return self._checked("getBooking", self.http.get(f"/bookings/{booking_id}"))


class Control:
    """The control API, used only by tests and demo scripts."""

    def __init__(self, mock: LiveMock) -> None:
        self.http = httpx.Client(base_url=mock.control_url, timeout=10)

    def close(self) -> None:
        self.http.close()

    def _ok(self, response: httpx.Response) -> Any:
        assert response.status_code in (200, 201), response.text
        return response.json()

    def reset(self) -> Any:
        return self._ok(self.http.post("/control/reset"))

    def state(self) -> Any:
        return self._ok(self.http.get("/control/state"))

    def bookings(self) -> list[dict[str, Any]]:
        return self.state()["bookings"]

    def set_supplier(self, provider_id: str, mode: str, **extra: int) -> Any:
        body = {"mode": mode, **extra}
        return self._ok(self.http.put(f"/control/suppliers/{provider_id}", json=body))

    def patch_offer(self, offer_id: str, **changes: object) -> Any:
        return self._ok(self.http.patch(f"/control/offers/{offer_id}", json=changes))

    def add_fault(self, operation: str, kind: str, **extra: int) -> Any:
        body = {"operation": operation, "kind": kind, **extra}
        return self._ok(self.http.post("/control/faults", json=body))

    def clear_faults(self) -> Any:
        return self._ok(self.http.delete("/control/faults"))

    def set_outcome(self, mode: str, **extra: object) -> Any:
        return self._ok(self.http.put("/control/booking-outcome", json={"mode": mode, **extra}))

    def resolve(self, booking_id: str, status: str, **extra: str) -> httpx.Response:
        body = {"status": status, **extra}
        return self.http.post(f"/control/bookings/{booking_id}/resolve", json=body)


HOTEL_SEARCH: Final[dict[str, Any]] = {
    "category": "accommodation",
    "destination": "Lisbon",
    "startsOn": "2030-06-10",
    "endsOn": "2030-06-13",
    "travelers": 2,
}


def booking_body(offer: dict[str, Any], client_reference: str) -> dict[str, Any]:
    """A createBooking body that accepts the given offer exactly as it was quoted."""
    return {
        "clientReference": client_reference,
        "offerId": offer["id"],
        "expectedOfferRevision": offer["revision"],
        "expectedPrice": offer["price"],
    }
