"""Validated configuration for talking to the LLM provider.

Only *how we talk to the provider* lives here (credentials, endpoint, timeout, retry policy,
output-token limit). *What an agent version asks for* (model, max output tokens, effort) is a
per-request parameter on `agenttrace.llm.LLMRequest`, with no defaults.

Secrets come from the environment only. The API key is a `SecretStr`: it prints as
`**********` and is unwrapped in exactly one place, where the SDK client is constructed.
"""

import os
from collections.abc import Mapping
from typing import Any, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
)


class LLMConfigurationError(RuntimeError):
    """Missing or invalid configuration, detected before any request is made.

    Messages name the setting or environment variable, never its value.
    """


# Setting name -> environment variable. Empty values count as "not set".
ENV_VARS: Mapping[str, str] = {
    "api_key": "ANTHROPIC_API_KEY",
    "base_url": "AGENTTRACE_LLM_BASE_URL",
    "timeout_seconds": "AGENTTRACE_LLM_TIMEOUT_SECONDS",
    "max_attempts": "AGENTTRACE_LLM_MAX_ATTEMPTS",
    "retry_base_delay_seconds": "AGENTTRACE_LLM_RETRY_BASE_DELAY_SECONDS",
    "retry_max_delay_seconds": "AGENTTRACE_LLM_RETRY_MAX_DELAY_SECONDS",
    "max_retry_after_seconds": "AGENTTRACE_LLM_MAX_RETRY_AFTER_SECONDS",
    "max_output_tokens_limit": "AGENTTRACE_LLM_MAX_OUTPUT_TOKENS_LIMIT",
}


class AnthropicSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    api_key: SecretStr
    base_url: str = "https://api.anthropic.com"
    timeout_seconds: float = Field(default=60.0, gt=0, le=600)  # per attempt
    max_attempts: int = Field(default=3, ge=1, le=5)  # total attempts, not retries
    retry_base_delay_seconds: float = Field(default=1.0, gt=0, le=10)
    retry_max_delay_seconds: float = Field(default=8.0, gt=0, le=30)
    max_retry_after_seconds: float = Field(default=20.0, gt=0, le=60)
    # Project limit for cost and latency; configurable. It is NOT a guarantee that a
    # non-streaming request finishes in time (the per-attempt timeout bounds that).
    max_output_tokens_limit: int = Field(default=16_000, ge=1, le=128_000)

    # Per-field validators, so error locations (and therefore messages) name the setting.
    @field_validator("api_key")
    @classmethod
    def _api_key_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("must not be empty")
        return value

    @field_validator("base_url")
    @classmethod
    def _http_url(cls, value: str) -> str:
        if not value.startswith(("https://", "http://")):
            raise ValueError("must be an http(s) URL")
        return value

    @field_validator("retry_max_delay_seconds")
    @classmethod
    def _max_delay_not_below_base(cls, value: float, info: ValidationInfo) -> float:
        base = info.data.get("retry_base_delay_seconds")
        if base is not None and value < base:
            raise ValueError("must be >= retry_base_delay_seconds")
        return value

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        """Build settings from environment variables (or an injected mapping, for tests)."""
        env = os.environ if environ is None else environ
        values: dict[str, Any] = {}
        for field, var in ENV_VARS.items():
            raw = env.get(var)
            if raw is None or not raw.strip():
                continue
            values[field] = raw if field == "api_key" else raw.strip()
        if "api_key" not in values:
            raise LLMConfigurationError(
                f"missing required environment variable {ENV_VARS['api_key']}"
            )
        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            # `from None`: pydantic errors include input values, which may be secrets.
            fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]} or {"settings"})
            names = ", ".join(ENV_VARS.get(f, f) for f in fields)
            raise LLMConfigurationError(f"invalid configuration: {names}") from None
