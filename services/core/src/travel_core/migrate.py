"""One-shot release step: `python -m travel_core.migrate`.

Applies database migrations, then seeds the test identities (and optionally a demo trip).
Migrations never run at application start: the api and worker only check, in readiness, that the
schema is at the revision they expect. An advisory lock makes concurrent runs of this step safe.
"""

import asyncio
import logging
import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from travel_core.config import get_settings
from travel_core.runtime import Runtime
from travel_core.seed import seed_demo_trip, seed_users

log = logging.getLogger("travel_core.migrate")
_LOCK_KEY = 7_203_118_402  # arbitrary constant identifying "schema migration" in pg_advisory_lock


def upgrade() -> None:
    settings = get_settings()
    root = Path(os.environ.get("TP_MIGRATIONS_DIR", Path.cwd()))
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", settings.database_url)
    engine = create_engine(settings.database_url, isolation_level="AUTOCOMMIT")
    with engine.connect() as lock_connection:
        lock_connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": _LOCK_KEY})
        try:
            command.upgrade(config, "head")
        finally:
            lock_connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _LOCK_KEY})
    engine.dispose()


async def seed() -> None:
    rt = Runtime.build(get_settings())
    try:
        await seed_users(rt)
        if os.environ.get("TP_SEED_DEMO", "false").lower() in ("1", "true", "yes"):
            await seed_demo_trip(rt)
    finally:
        await rt.aclose()


if __name__ == "__main__":
    logging.basicConfig(level="INFO")
    upgrade()
    asyncio.run(seed())
    log.info("migrations applied and test identities seeded")
