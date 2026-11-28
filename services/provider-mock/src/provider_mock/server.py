"""Runs the public and the control ASGI apps as two uvicorn servers in one asyncio program."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import socket
from collections.abc import Generator

import uvicorn
from fastapi import FastAPI

from provider_mock.config import Settings
from provider_mock.control_api import create_control_app
from provider_mock.public_api import create_public_app
from provider_mock.store import Store

logger = logging.getLogger("provider_mock")


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signal handling to :class:`MockRunner`.

    Two servers share the process, so neither may install its own handlers.
    """

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None]:
        yield


def build_store(settings: Settings) -> Store:
    """Open (and if needed create and seed) the SQLite store described by ``settings``."""
    store = Store(
        settings.mock_db_path,
        quote_ttl_seconds=settings.quote_ttl_seconds,
        busy_timeout_ms=settings.mock_busy_timeout_ms,
        fixtures_path=settings.mock_fixtures_path,
    )
    store.initialize()
    return store


def build_apps(settings: Settings) -> tuple[FastAPI, FastAPI]:
    """The (public, control) ASGI apps over one shared store."""
    store = build_store(settings)
    return create_public_app(store, settings.tokens()), create_control_app(store)


class MockRunner:
    """Owns both servers; stops both on SIGTERM/SIGINT or when either one exits."""

    def __init__(self, settings: Settings) -> None:
        public_app, control_app = build_apps(settings)
        self._settings = settings
        self._public = self._server(public_app, settings.mock_public_port)
        self._control = self._server(control_app, settings.mock_control_port)

    def _server(self, app: FastAPI, port: int) -> _Server:
        config = uvicorn.Config(
            app,
            host=self._settings.mock_host,
            port=port,
            log_config=None,
            lifespan="off",
            timeout_graceful_shutdown=self._settings.mock_shutdown_grace_seconds,
        )
        return _Server(config)

    @property
    def started(self) -> bool:
        return self._public.started and self._control.started

    def request_shutdown(self) -> None:
        """Ask both servers to finish; a second request stops waiting for open connections."""
        for server in (self._public, self._control):
            if server.should_exit:
                server.force_exit = True
            server.should_exit = True

    async def serve(
        self,
        *,
        public_socket: socket.socket | None = None,
        control_socket: socket.socket | None = None,
        handle_signals: bool = True,
    ) -> None:
        """Serve until shutdown is requested. Pre-bound sockets are for tests (port 0)."""
        loop = asyncio.get_running_loop()
        handled: list[signal.Signals] = []
        if handle_signals:
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, self.request_shutdown)
                handled.append(sig)
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._serve_one(self._public, public_socket))
                group.create_task(self._serve_one(self._control, control_socket))
        finally:
            for sig in handled:
                loop.remove_signal_handler(sig)
        logger.info("provider mock stopped")

    async def _serve_one(self, server: _Server, sock: socket.socket | None) -> None:
        try:
            await server.serve(sockets=None if sock is None else [sock])
        finally:
            # One port without the other is not a working mock: stop both together.
            self.request_shutdown()
