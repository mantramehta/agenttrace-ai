"""Validated PostgreSQL connection settings, read from the environment only.

The connection is described by separate settings (host, port, name, user, password), never by
one URL string. Two reasons: Docker Compose reads the same variables, and the driver URL is built
with `sqlalchemy.engine.URL.create`, which percent-encodes the password itself. A password such
as `p@ss/w:rd#1` therefore needs no manual escaping.

The password is a `SecretStr` (it prints as `**********`) and is unwrapped in exactly one place,
`DatabaseSettings.sqlalchemy_url`. Error messages name the environment variable, never its value.
Nothing here connects to anything.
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
    field_validator,
)
from sqlalchemy.engine import URL

DRIVER = "postgresql+psycopg"  # SQLAlchemy dialect + Psycopg 3, synchronous


class DatabaseConfigurationError(RuntimeError):
    """Missing or invalid database configuration, detected before any connection is attempted.

    Messages name the environment variable, never its value.
    """


# Setting name -> environment variable. Empty values count as "not set".
ENV_VARS: Mapping[str, str] = {
    "host": "AGENTTRACE_DB_HOST",
    "port": "AGENTTRACE_DB_PORT",
    "name": "AGENTTRACE_DB_NAME",
    "user": "AGENTTRACE_DB_USER",
    "password": "AGENTTRACE_DB_PASSWORD",
}
REQUIRED = ("name", "user", "password")


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    name: str
    user: str
    password: SecretStr

    @field_validator("host", "name", "user")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be empty")
        return value

    @field_validator("host")
    @classmethod
    def _host_is_a_bare_host(cls, value: str) -> str:
        # Catches a pasted URL or "host:port" early, with a message that names the variable.
        if any(ch in value for ch in "/@?#") or any(ch.isspace() for ch in value):
            raise ValueError("must be a host name or address, not a URL")
        return value

    @field_validator("password")
    @classmethod
    def _password_not_empty(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("must not be empty")
        return value

    @property
    def sqlalchemy_url(self) -> URL:
        """The driver URL. Its `str()`/`repr()` hide the password; only `render_as_string(
        hide_password=False)` would reveal it, and nothing in this package calls that."""
        return URL.create(
            DRIVER,
            username=self.user,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.name,
        )

    @property
    def location(self) -> str:
        """`host:port/name`, with no credentials: safe for messages and logs."""
        return f"{self.host}:{self.port}/{self.name}"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Self:
        """Build settings from environment variables (or an injected mapping, for tests)."""
        env = os.environ if environ is None else environ
        values: dict[str, Any] = {}
        for field, var in ENV_VARS.items():
            raw = env.get(var)
            if raw is None or not raw.strip():
                continue
            # The password is kept exactly as given (spaces can be part of it).
            values[field] = raw if field == "password" else raw.strip()
        missing = [ENV_VARS[f] for f in REQUIRED if f not in values]
        if missing:
            raise DatabaseConfigurationError(
                f"missing required environment variable(s): {', '.join(missing)}"
            )
        try:
            return cls.model_validate(values)
        except ValidationError as exc:
            # `from None`: pydantic errors include input values, which may be secrets.
            fields = sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]} or {"settings"})
            names = ", ".join(ENV_VARS.get(f, f) for f in fields)
            raise DatabaseConfigurationError(f"invalid database configuration: {names}") from None
