"""Environment configuration. Nothing here is hard-coded into application logic."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TP_", extra="ignore")

    # Persistence
    database_url: str = "postgresql+psycopg://travel:travel@localhost:55432/travel"
    db_pool_size: int = 10
    documents_dir: Path = Path("./var/documents")

    # Identity. Only the core service holds this secret.
    session_secret: SecretStr = SecretStr("dev-only-change-me")
    session_ttl_s: int = 12 * 3600
    assistant_token_ttl_s: int = 600
    cookie_secure: bool = False

    # External provider (HTTP, per docs/assignment/openAPI.json)
    provider_base_url: str = "http://localhost:4010/v1"
    provider_token: SecretStr = SecretStr("travel-demo-token")
    provider_connect_timeout_s: float = 2.0
    provider_read_timeout_s: float = 6.0
    provider_deadline_s: float = 8.0
    provider_booking_deadline_s: float = 10.0
    provider_interactive_concurrency: int = 8
    provider_booking_concurrency: int = 4
    provider_assistant_concurrency: int = 2

    # Search reuse
    search_cache_ttl_s: int = 60
    search_cache_max_entries: int = 256
    # After a combined search times out, how long each known supplier gets to answer on its own.
    search_fallback_wait_s: float = 4.0

    # Worker
    worker_poll_interval_s: float = 0.5
    worker_batch_size: int = 5
    lease_seconds: int = 45
    booking_backoff_base_s: float = 1.0
    booking_backoff_max_s: float = 30.0
    booking_pending_poll_s: float = 2.0
    # After the accepted quote's validUntil plus this margin, no in-flight create can still be accepted.
    booking_finality_margin_s: float = 30.0
    document_max_attempts: int = 3
    sweep_interval_s: float = 60.0
    shutdown_grace_s: float = 20.0

    # Realtime
    sse_heartbeat_s: float = 15.0
    sse_queue_size: int = 64

    # MCP
    mcp_allowed_hosts: str = "localhost,localhost:*,127.0.0.1,127.0.0.1:*,core-api:*"

    log_level: str = "INFO"

    def validate_invariants(self) -> None:
        """The lease must outlive the hard deadline of the work it protects (see docs/architecture.md)."""
        if self.provider_booking_deadline_s + 5 >= self.lease_seconds:
            raise ValueError("TP_LEASE_SECONDS must exceed TP_PROVIDER_BOOKING_DEADLINE_S by a safe margin")


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_invariants()
    return settings
