"""Status subscriptions and the read-only MCP layer, exercised over real sockets
(PRD US-02 "status subscriptions, and assistant tools", US-11, US-12; cross-cutting recovery)."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import httpx2
import pytest
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from tests.conftest import Login, MockProvider, shared_trip, trip_view, user_id
from tests.test_bookings import add_item
from travel_core.identity import SESSION_COOKIE
from travel_core.runtime import Runtime

EXPECTED_TOOLS = {"list_trips", "get_trip", "get_budget", "search_offers", "get_offer"}


def session_cookie(client: httpx.AsyncClient) -> dict[str, str]:
    return {SESSION_COOKIE: client.cookies[SESSION_COOKIE]}


class EventReader:
    """Reads server-sent events from one open response, a few at a time."""

    def __init__(self, response: httpx.Response):
        self._lines = response.aiter_lines()
        self._name = "message"

    async def next(self, count: int = 1, timeout: float = 5.0) -> list[tuple[str, dict]]:
        events: list[tuple[str, dict]] = []

        async def consume() -> None:
            async for line in self._lines:
                if line.startswith("event:"):
                    self._name = line.split(":", 1)[1].strip()
                elif line.startswith("data:") and self._name != "ping":  # heartbeats are not events of interest
                    events.append((self._name, json.loads(line.split(":", 1)[1])))
                    if len(events) >= count:
                        return

        await asyncio.wait_for(consume(), timeout)
        return events

    async def rest(self, timeout: float = 5.0) -> list[str]:
        async def consume() -> list[str]:
            return [line async for line in self._lines if line.strip() and "ping" not in line and line != "data: {}"]

        return await asyncio.wait_for(consume(), timeout)


# --- SSE -------------------------------------------------------------------------------------


async def test_participants_get_change_hints_and_refetch_gives_the_truth(live_url: str, login: Login) -> None:
    """Hints say that something changed; the state itself always comes from REST."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    async with httpx.AsyncClient(base_url=live_url, cookies=session_cookie(c["carol"]), timeout=10) as carol:
        async with carol.stream("GET", f"/api/trips/{trip_id}/events") as stream:
            assert stream.status_code == 200 and stream.headers["content-type"].startswith("text/event-stream")
            events = EventReader(stream)
            ((hello, data),) = await events.next()
            assert hello == "hello" and data["seq"] == (await trip_view(c["carol"], trip_id))["seq"]

            seq = (await trip_view(c["bob"], trip_id))["seq"]
            await c["bob"].patch(f"/api/trips/{trip_id}", json={"base_seq": seq, "budget": "1800.00"})
            ((event, payload),) = await events.next()
            assert event == "change" and payload == {"kind": "trip"}  # a hint: no trip data travels in it
            assert (await trip_view(c["carol"], trip_id))["budget"] == "1800.00"


async def test_subscription_requires_membership_and_ends_when_access_is_revoked(live_url: str, login: Login) -> None:
    """US-02: "Permissions apply to direct application requests, status subscriptions, and assistant tools"."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    async with httpx.AsyncClient(base_url=live_url, timeout=10) as anonymous:
        assert (await anonymous.get(f"/api/trips/{trip_id}/events")).status_code == 401
    async with httpx.AsyncClient(base_url=live_url, cookies=session_cookie(c["dave"]), timeout=10) as dave:
        assert (await dave.get(f"/api/trips/{trip_id}/events")).status_code == 404

    async with httpx.AsyncClient(base_url=live_url, cookies=session_cookie(c["carol"]), timeout=10) as carol:
        async with carol.stream("GET", f"/api/trips/{trip_id}/events") as stream:
            events = EventReader(stream)
            await events.next()  # hello
            carol_id = await user_id(c["alice"], "carol")
            seq = (await trip_view(c["alice"], trip_id))["seq"]
            await c["alice"].delete(f"/api/trips/{trip_id}/members/{carol_id}", params={"base_seq": seq})
            assert (await events.next())[0][0] == "revoked"
            assert await events.rest() == []  # and the server closed the stream


async def test_a_failed_notification_never_fails_the_saved_change(rt: Runtime, login: Login, monkeypatch) -> None:
    """Cross-cutting: "recover its view of state after disconnections without depending on every notification arriving".

    The notification channel is broken on purpose. The edit is still saved and visible over REST.
    """
    trip, c = await shared_trip(login)

    def broken_connect(*args: object, **kwargs: object) -> None:
        raise ConnectionError("notification channel is down")

    monkeypatch.setattr(type(rt.engine), "connect", broken_connect)  # only notifications use this path
    seq = (await trip_view(c["bob"], trip["id"]))["seq"]
    response = await c["bob"].patch(f"/api/trips/{trip['id']}", json={"base_seq": seq, "name": "Saved anyway"})
    assert response.status_code == 200 and response.json()["saved"] is True
    assert (await trip_view(c["carol"], trip["id"]))["name"] == "Saved anyway"


async def test_slow_subscriber_is_told_to_resync_instead_of_growing_memory(app, rt: Runtime, login: Login) -> None:
    trip, _ = await shared_trip(login)
    import uuid

    hub = app.state.hub
    queue = hub.subscribe(uuid.UUID(trip["id"]))
    for _ in range(rt.settings.sse_queue_size + 10):
        hub.publish_local(uuid.UUID(trip["id"]), "trip")
    assert queue.qsize() <= rt.settings.sse_queue_size
    drained = [queue.get_nowait() for _ in range(queue.qsize())]
    assert "resync" in drained


# --- MCP -------------------------------------------------------------------------------------


async def assistant_token(client: httpx.AsyncClient) -> str:
    response = await client.post("/api/assistant-token")
    assert response.status_code == 200
    return response.json()["token"]


@contextlib.asynccontextmanager
async def mcp(live_url: str, token: str | None) -> AsyncIterator[Client]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx2.AsyncClient(headers=headers, timeout=15) as http:
        async with Client(streamable_http_client(f"{live_url}/mcp", http_client=http)) as client:
            yield client


def tool_payload(result) -> Any:
    assert not result.is_error, result.content
    if result.structured_content is not None:
        data = result.structured_content
        return data.get("result", data) if isinstance(data, dict) and set(data) == {"result"} else data
    return json.loads(result.content[0].text)


def tool_error(result) -> str:
    assert result.is_error, "expected the tool to report an error"
    text = result.content[0].text
    prefix, separator, rest = text.partition(": ")
    return rest if separator and prefix.startswith("Error executing tool") else text


async def test_mcp_exposes_exactly_the_read_only_tools(live_url: str, login: Login) -> None:
    """US-12: "The MCP layer does not expose itinerary modification or booking actions."

    This list is pinned. Adding a tool, in particular one that writes, fails this test on purpose.
    """
    carol = await login("carol")
    async with mcp(live_url, await assistant_token(carol)) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == EXPECTED_TOOLS
    for tool in tools:
        assert tool.annotations is not None and tool.annotations.read_only_hint is True, tool.name
        assert tool.annotations.destructive_hint is False
        assert tool.description
    forbidden = ("book", "add", "remove", "update", "delete", "create", "set", "reorder", "generate", "request")
    assert not [t.name for t in tools if any(word in t.name for word in forbidden)]


async def test_mcp_tools_return_authorized_trip_information(live_url: str, login: Login, provider: MockProvider) -> None:
    """US-11/US-12: the assistant can inspect the authorized trip and search options through MCP tools."""
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    await add_item(c["bob"], trip_id, "offer-hotel-001")
    async with mcp(live_url, await assistant_token(c["carol"])) as client:  # a viewer may use read-only tools
        trips = tool_payload(await client.call_tool("list_trips", {}))
        assert [t["id"] for t in trips] == [trip_id] and trips[0]["role"] == "viewer"

        view = tool_payload(await client.call_tool("get_trip", {"trip_id": trip_id}))
        assert view["items"][0]["price"] == "420.00" and view["items"][0]["price_kind"] == "estimate"
        assert any(f["code"] == "MISSING_TRANSPORT" for f in view["findings"])

        budget = tool_payload(await client.call_tool("get_budget", {"trip_id": trip_id}))
        assert budget["estimated"] == "420.00" and budget["budget"] == "1500.00" and budget["currency"] == "USD"

        found = tool_payload(
            await client.call_tool("search_offers", {"trip_id": trip_id, "category": "activity", "destination": "Lisbon"})
        )
        assert found["status"] == "complete" and found["offers"]
        assert all(o["price_kind"] == "estimate" for o in found["offers"])

        offer = tool_payload(await client.call_tool("get_offer", {"trip_id": trip_id, "offer_id": "offer-hotel-001"}))
        assert offer["price"] == "420.00" and offer["available"] is True


async def test_a_trip_identifier_alone_grants_nothing_through_mcp(
    live_url: str, login: Login, provider: MockProvider
) -> None:
    """US-12: "Tool access is tied to the acting user's permissions; a trip identifier alone does not grant access." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    async with mcp(live_url, await assistant_token(c["dave"])) as client:  # authenticated, but not a participant
        assert tool_payload(await client.call_tool("list_trips", {})) == []
        for name, arguments in (
            ("get_trip", {"trip_id": trip_id}),
            ("get_budget", {"trip_id": trip_id}),
            ("search_offers", {"trip_id": trip_id, "category": "activity", "destination": "Lisbon"}),
            ("get_offer", {"trip_id": trip_id, "offer_id": "offer-hotel-001"}),
        ):
            assert tool_error(await client.call_tool(name, arguments)).startswith("NOT_FOUND"), name

    # Access is re-checked on every call: revoking Carol applies to her still-valid token at once.
    async with mcp(live_url, await assistant_token(c["carol"])) as client:
        assert tool_payload(await client.call_tool("get_trip", {"trip_id": trip_id}))["id"] == trip_id
        carol_id = await user_id(c["alice"], "carol")
        seq = (await trip_view(c["alice"], trip_id))["seq"]
        await c["alice"].delete(f"/api/trips/{trip_id}/members/{carol_id}", params={"base_seq": seq})
        assert tool_error(await client.call_tool("get_trip", {"trip_id": trip_id})).startswith("NOT_FOUND")


async def test_mcp_requires_its_own_token_and_that_token_cannot_write(live_url: str, login: Login) -> None:
    """The assistant's credential opens only the read-only MCP endpoint; the REST API refuses it."""
    trip, c = await shared_trip(login)
    initialize = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Accept": "application/json, text/event-stream"}
    async with httpx.AsyncClient(base_url=live_url, timeout=10) as raw:
        assert (await raw.post("/mcp", json=initialize, headers=headers)).status_code == 401  # no token
        session_token = c["bob"].cookies[SESSION_COOKIE]  # a browser session token is not an MCP token
        refused = await raw.post("/mcp", json=initialize, headers={**headers, "Authorization": f"Bearer {session_token}"})
        assert refused.status_code == 401

        token = await assistant_token(c["bob"])  # Bob is an editor, yet this token cannot edit anything
        as_cookie = await raw.patch(
            f"/api/trips/{trip['id']}", json={"base_seq": 1, "name": "x"}, cookies={SESSION_COOKIE: token}
        )
        as_bearer = await raw.patch(
            f"/api/trips/{trip['id']}", json={"base_seq": 1, "name": "x"}, headers={"Authorization": f"Bearer {token}"}
        )
        assert as_cookie.status_code == 401 and as_bearer.status_code == 401


async def test_concurrent_users_never_see_each_others_data_through_mcp(live_url: str, login: Login) -> None:
    """Identity is read from each request's own token, so concurrent calls cannot cross identities."""
    from tests.conftest import make_trip

    alice, dave = await login("alice"), await login("dave")
    alice_trip = await make_trip(alice, name="Alice only")
    dave_trip = await make_trip(dave, name="Dave only")
    async with (
        mcp(live_url, await assistant_token(alice)) as as_alice,
        mcp(live_url, await assistant_token(dave)) as as_dave,
    ):
        calls = [
            as_alice.call_tool("list_trips", {}) if i % 2 == 0 else as_dave.call_tool("list_trips", {}) for i in range(40)
        ]
        results = await asyncio.gather(*calls)
    for index, result in enumerate(results):
        ids = [t["id"] for t in tool_payload(result)]
        assert ids == [alice_trip["id"] if index % 2 == 0 else dave_trip["id"]]


async def test_tool_failures_are_reported_as_failures_without_internals(
    live_url: str, login: Login, provider: MockProvider
) -> None:
    """US-11: "Tool failures and insufficient information are made clear rather than presented as successful results." """
    trip, c = await shared_trip(login)
    trip_id = trip["id"]
    async with mcp(live_url, await assistant_token(c["carol"])) as client:
        provider.supplier("supplier-a", "unavailable")
        provider.supplier("supplier-c", "unavailable")
        search = tool_payload(
            await client.call_tool("search_offers", {"trip_id": trip_id, "category": "activity", "destination": "Lisbon"})
        )
        assert search["status"] == "failed" and search["offers"] == []  # an explicit failed status, not an empty success

        provider.supplier("supplier-a", "ok")
        provider.fault("getOffer", "error_503")
        message = tool_error(await client.call_tool("get_offer", {"trip_id": trip_id, "offer_id": "offer-hotel-001"}))
        assert message.startswith("PROVIDER_UNAVAILABLE")

        bad = tool_error(await client.call_tool("get_trip", {"trip_id": "not-a-uuid"}))
        assert bad.startswith("INVALID_ARGUMENTS")
        missing_origin = tool_error(
            await client.call_tool("search_offers", {"trip_id": trip_id, "category": "transport", "destination": "Lisbon"})
        )
        assert "origin is required" in missing_origin
        for text in (message, bad, missing_origin):
            assert "Traceback" not in text and "sqlalchemy" not in text.lower()


@pytest.mark.parametrize("host", ["evil.example"])
async def test_mcp_rejects_unexpected_host_headers(live_url: str, login: Login, host: str) -> None:
    """DNS-rebinding protection is configured explicitly (the SDK only enables it by default on localhost binds)."""
    token = await assistant_token(await login("carol"))
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream", "Host": host}
    async with httpx.AsyncClient(base_url=live_url, timeout=10) as raw:
        response = await raw.post(
            "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, headers=headers
        )
    assert response.status_code in (403, 421)
