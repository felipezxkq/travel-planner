"""Engine and session factory.

Sessions are created per request and per worker job, never shared across tasks. Server-side
timeouts are a safety net against a connection left idle inside a transaction.
"""

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from travel_core.config import Settings

SessionFactory = async_sessionmaker[AsyncSession]


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=5,
        pool_pre_ping=True,
        connect_args={
            "options": "-c idle_in_transaction_session_timeout=20000 -c statement_timeout=30000 -c timezone=UTC",
            # Safe behind a transaction-mode pooler without extra configuration.
            "prepare_threshold": None,
        },
    )


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


def sync_database_url(url: str) -> str:
    """Alembic and one-off scripts use the same psycopg driver in sync mode."""
    return url
