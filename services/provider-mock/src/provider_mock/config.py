"""Environment configuration for the provider mock."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration; every field is read from the environment."""

    model_config = SettingsConfigDict(extra="ignore")

    provider_tokens: SecretStr = Field(
        default=SecretStr("travel-demo-token,travel-demo-token-2"),
        description="Comma-separated bearer tokens. Each token is one caller identity.",
    )
    mock_db_path: Path = Field(
        default=Path("./var/mock.sqlite"), description="SQLite file holding all mock state."
    )
    mock_fixtures_path: Path | None = Field(
        default=None, description="Optional replacement for the packaged fixtures.json."
    )
    quote_ttl_seconds: int = Field(
        default=900, ge=1, description="Lifetime of a freshly issued or refreshed quote."
    )
    mock_host: str = Field(default="127.0.0.1", description="Bind address for both ports.")
    mock_public_port: int = Field(default=4010, ge=0, le=65535)
    mock_control_port: int = Field(default=4011, ge=0, le=65535)
    mock_busy_timeout_ms: int = Field(default=5000, ge=0, description="SQLite busy_timeout.")
    mock_shutdown_grace_seconds: int = Field(
        default=5, ge=0, description="How long SIGTERM waits for in-flight (stalled) requests."
    )
    mock_log_level: str = Field(default="INFO")

    def tokens(self) -> tuple[str, ...]:
        """Configured bearer tokens, in declaration order, without blanks or duplicates."""
        raw = self.provider_tokens.get_secret_value()
        seen: dict[str, None] = {}
        for part in raw.split(","):
            token = part.strip()
            if token:
                seen.setdefault(token)
        if not seen:
            raise ValueError("PROVIDER_TOKENS must contain at least one token")
        return tuple(seen)
