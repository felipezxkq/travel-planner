"""Process-wide dependencies, built once at startup and passed explicitly (no hidden globals)."""

import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from travel_core.config import Settings
from travel_core.db import SessionFactory, create_engine, create_session_factory
from travel_core.provider.client import ProviderClient

log = logging.getLogger(__name__)

TRIP_CHANNEL = "trip_events"


@dataclass
class Runtime:
    settings: Settings
    engine: AsyncEngine
    sessions: SessionFactory
    provider: ProviderClient
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def build(cls, settings: Settings, *, provider: ProviderClient | None = None) -> "Runtime":
        engine = create_engine(settings)
        return cls(
            settings=settings,
            engine=engine,
            sessions=create_session_factory(engine),
            provider=provider or ProviderClient(settings),
        )

    async def aclose(self) -> None:
        await self.provider.aclose()
        await self.engine.dispose()

    async def notify_trip(self, trip_id: uuid.UUID, kind: str) -> None:
        """Tell connected clients that something about a trip changed.

        Called after the business transaction has committed, on its own connection in autocommit.
        It is a hint, not a record: if it fails, nothing is lost because clients refetch state
        over REST on reconnect and periodically. It must never fail or delay a business commit.
        """
        payload = json.dumps({"trip_id": str(trip_id), "kind": kind})
        try:
            async with self.engine.connect() as conn:
                conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(
                    text("SELECT pg_notify(:channel, :payload)"), {"channel": TRIP_CHANNEL, "payload": payload}
                )
        except Exception:
            log.warning("change notification could not be sent", extra={"trip_id": str(trip_id), "kind": kind})
