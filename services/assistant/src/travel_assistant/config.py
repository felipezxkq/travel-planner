"""Environment configuration of the assistant service.

This service holds the model credential (Anthropic or Azure AI Foundry) and nothing else: no
database URL, no provider token and no signing secret exist in its configuration. With
TA_AZURE_AUTH=managed_identity it holds no stored credential at all.
"""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Models for which the server-side refusal fallback is offered (see README, "Assistant").
_FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2")


def _present(secret: SecretStr | None) -> bool:
    return secret is not None and bool(secret.get_secret_value().strip())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TA_", extra="ignore", populate_by_name=True)

    # Which model provider to use: "anthropic" (Claude, Anthropic API) or "azure_openai"
    # (a chat deployment in Azure AI Foundry, OpenAI-compatible v1 endpoint).
    provider: Literal["anthropic", "azure_openai"] = "anthropic"

    anthropic_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY", "TA_ANTHROPIC_API_KEY")
    )
    # Azure AI Foundry. The credential is an API key or a Microsoft Entra ID access token; both are
    # sent as a bearer credential to the resource's /openai/v1 endpoint.
    azure_endpoint: str | None = Field(default=None, validation_alias=AliasChoices("AZURE_FOUNDRY_ENDPOINT"))
    azure_api_key: SecretStr | None = Field(default=None, validation_alias=AliasChoices("AZURE_FOUNDRY_API_KEY"))
    # "key": use AZURE_FOUNDRY_API_KEY. "managed_identity": no stored credential; the platform's
    # managed identity (Azure Container Apps, App Service, a VM) obtains short-lived Entra ID tokens,
    # and the identity needs the "Cognitive Services OpenAI User" role on the resource.
    azure_auth: Literal["key", "managed_identity"] = "key"
    azure_deployment: str = Field(default="gpt-6-luna", validation_alias=AliasChoices("AZURE_FOUNDRY_CHAT_DEPLOYMENT"))
    # Chat Completions on this endpoint rejects function tools unless reasoning is off for some
    # deployments ("Function tools with reasoning_effort are not supported ... set reasoning_effort
    # to 'none'"), so "none" is the default. Set it to an empty string to omit the parameter.
    azure_reasoning_effort: str = "none"

    model: str = "claude-opus-5-5"
    effort: str = "medium"
    max_tokens: int = 16000
    refusal_fallback: bool = True
    model_timeout_s: float = 180.0

    # Where the application's read-only MCP endpoint lives.
    mcp_url: str = "http://localhost:8000/mcp"
    mcp_timeout_s: float = 20.0

    max_tool_rounds: int = 8
    max_messages: int = 40
    max_message_chars: int = 8000
    max_tool_result_chars: int = 60_000
    log_level: str = "INFO"

    @property
    def model_configured(self) -> bool:
        if self.provider == "azure_openai":
            if self.azure_auth == "managed_identity":
                return bool(self.azure_endpoint)
            return bool(self.azure_endpoint) and _present(self.azure_api_key)
        return _present(self.anthropic_api_key)

    @property
    def model_name(self) -> str:
        """What answers the questions: the Azure deployment name, or the Claude model id."""
        return self.azure_deployment if self.provider == "azure_openai" else self.model

    @property
    def use_refusal_fallback(self) -> bool:
        return self.refusal_fallback and self.model in _FALLBACK_MODELS


@lru_cache
def get_settings() -> Settings:
    return Settings()
