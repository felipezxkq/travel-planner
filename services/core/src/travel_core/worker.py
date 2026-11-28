"""Background worker role: `python -m travel_core.worker`.

It has no queue of its own. The rows are the work: booking intents that are not resolved and
documents that are not generated. Any number of workers can run; each claims rows with
SKIP LOCKED and a lease, so a worker that dies simply stops renewing nothing and its rows become
claimable again when the lease expires.

Shutdown (SIGTERM/SIGINT): stop claiming, let the step in progress finish within a grace period,
then exit. A step that is cut off leaves its row leased and `inflight`, which the next claim
treats as an uncertain attempt.
"""

import asyncio
import contextlib
import logging
import signal
import time

from travel_core import bookings, documents
from travel_core.config import get_settings
from travel_core.logging_setup import configure_logging, new_correlation_id
from travel_core.runtime import Runtime

log = logging.getLogger("travel_core.worker")


async def run_once(rt: Runtime) -> int:
    """One pass over everything that is due. Used by the loop and directly by tests."""
    new_correlation_id("job")
    processed = await bookings.run_due(rt)
    processed += await documents.run_due(rt)
    return processed


async def run_forever(rt: Runtime, stop: asyncio.Event) -> None:
    settings = rt.settings
    documents.get_storage(rt).prepare()
    last_sweep = 0.0
    log.info("worker started")
    while not stop.is_set():
        try:
            processed = await run_once(rt)
            if time.monotonic() - last_sweep >= settings.sweep_interval_s:
                last_sweep = time.monotonic()
                result = await documents.sweep(rt)
                if result["flagged_missing"] or result["temp_removed"]:
                    log.warning("document sweep found problems", extra=result)
        except Exception:
            # A failing pass must not kill the worker; rows stay claimable and are retried.
            log.exception("worker pass failed")
            processed = 0
        if processed == 0:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_s)
    log.info("worker stopping")


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    rt = Runtime.build(settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)

    task = asyncio.create_task(run_forever(rt, stop))
    await stop.wait()
    try:
        # Let the current step finish; do not start new ones.
        await asyncio.wait_for(asyncio.shield(task), timeout=settings.shutdown_grace_s)
    except TimeoutError:
        log.warning("grace period elapsed; cancelling the step in progress")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    finally:
        await rt.aclose()


if __name__ == "__main__":
    asyncio.run(main())
