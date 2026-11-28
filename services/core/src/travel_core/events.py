"""Change hints for connected clients (SSE fan-out).

One dedicated PostgreSQL connection per api process LISTENs on a channel and hands each
notification to the in-process subscribers of that trip. Hints carry no data: a client that gets
"trip X changed" refetches the trip over REST. Therefore a lost hint costs only latency:

- queues are bounded; when one overflows, its content is replaced by a single "resync" hint;
- when the LISTEN connection drops and comes back, every subscriber gets "resync";
- clients also refetch when they (re)connect and on a timer.
"""

import asyncio
import contextlib
import json
import logging
import uuid
from collections import defaultdict

import psycopg

from travel_core.runtime import TRIP_CHANNEL, Runtime

log = logging.getLogger(__name__)

RESYNC = "resync"


class EventHub:
    def __init__(self, rt: Runtime):
        self._rt = rt
        self._subscribers: dict[uuid.UUID, set[asyncio.Queue[str]]] = defaultdict(set)
        self._task: asyncio.Task[None] | None = None
        self.connected = asyncio.Event()

    def start(self) -> None:
        self._task = asyncio.create_task(self._listen_forever(), name="event-hub")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def subscribe(self, trip_id: uuid.UUID) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._rt.settings.sse_queue_size)
        self._subscribers[trip_id].add(queue)
        return queue

    def unsubscribe(self, trip_id: uuid.UUID, queue: asyncio.Queue[str]) -> None:
        subscribers = self._subscribers.get(trip_id)
        if subscribers is not None:
            subscribers.discard(queue)
            if not subscribers:
                del self._subscribers[trip_id]

    @staticmethod
    def _offer(queue: asyncio.Queue[str], kind: str) -> None:
        try:
            queue.put_nowait(kind)
        except asyncio.QueueFull:
            # A slow client does not grow memory; it is told to refetch everything instead.
            while not queue.empty():
                queue.get_nowait()
            queue.put_nowait(RESYNC)

    def publish_local(self, trip_id: uuid.UUID, kind: str) -> None:
        for queue in self._subscribers.get(trip_id, ()):
            self._offer(queue, kind)

    def _resync_all(self) -> None:
        for queues in self._subscribers.values():
            for queue in queues:
                self._offer(queue, RESYNC)

    async def _listen_forever(self) -> None:
        dsn = self._rt.settings.database_url.replace("postgresql+psycopg://", "postgresql://")
        delay = 0.5
        while True:
            try:
                # Autocommit: notifications are only delivered between transactions.
                async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as conn:
                    await conn.execute(f"LISTEN {TRIP_CHANNEL}")
                    self.connected.set()
                    delay = 0.5
                    self._resync_all()  # anything published while we were away was missed
                    async for notification in conn.notifies():
                        try:
                            payload = json.loads(notification.payload)
                            self.publish_local(uuid.UUID(payload["trip_id"]), str(payload["kind"]))
                        except (ValueError, KeyError):
                            log.warning("ignored malformed change notification")
            except asyncio.CancelledError:
                raise
            except Exception:
                self.connected.clear()
                log.warning("change-notification listener disconnected; retrying", exc_info=True)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 10.0)
