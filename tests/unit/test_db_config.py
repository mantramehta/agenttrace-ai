"""Database settings: validation, safe URL construction, and no secret in any message."""

import pytest
from pydantic import SecretStr

from agenttrace.db import config
from agenttrace.db.config import ENV_VARS, DatabaseConfigurationError, DatabaseSettings

SECRET = "s3cr3t-P@ss/w:rd#1%?&=ZZ"  # every character that is special in a URL
VALID = {
    "AGENTTRACE_DB_NAME": "agenttrace_test",
    "AGENTTRACE_DB_USER": "tester",
    "AGENTTRACE_DB_PASSWORD": SECRET,
}


def env(**overrides: str | None) -> dict[str, str]:
    merged: dict[str, str | None] = {**VALID, **overrides}
    return {k: v for k, v in merged.items() if v is not None}


def test_valid_settings_use_documented_defaults() -> None:
    settings = DatabaseSettings.from_env(env())
    assert (settings.host, settings.port) == ("localhost", 5432)
    assert (settings.name, settings.user) == ("agenttrace_test", "tester")
    assert settings.password.get_secret_value() == SECRET  # kept exactly as given


def test_explicit_host_and_port_are_read_and_stripped() -> None:
    settings = DatabaseSettings.from_env(
        env(AGENTTRACE_DB_HOST=" db.internal ", AGENTTRACE_DB_PORT=" 6543 ")
    )
    assert (settings.host, settings.port) == ("db.internal", 6543)


def test_sslmode_is_optional_validated_and_reaches_the_driver_url() -> None:
    assert DatabaseSettings.from_env(env()).sslmode is None
    assert "sslmode" not in DatabaseSettings.from_env(env()).sqlalchemy_url.query
    tls = DatabaseSettings.from_env(env(AGENTTRACE_DB_SSLMODE="verify-full"))
    assert tls.sqlalchemy_url.query["sslmode"] == "verify-full"
    assert tls.sqlalchemy_url.query["sslrootcert"] in (config.SYSTEM_CA_BUNDLE, "system")
    assert tls.uses_verified_tls
    assert not DatabaseSettings.from_env(env(AGENTTRACE_DB_SSLMODE="require")).uses_verified_tls
    with pytest.raises(DatabaseConfigurationError, match="AGENTTRACE_DB_SSLMODE") as caught:
        DatabaseSettings.from_env(env(AGENTTRACE_DB_SSLMODE="sometimes"))
    assert SECRET not in str(caught.value)


def test_verified_tls_names_the_ca_file_when_present_else_system(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tls = DatabaseSettings.from_env(env(AGENTTRACE_DB_SSLMODE="verify-full"))
    monkeypatch.setattr(config.os.path, "exists", lambda _p: True)
    assert tls.sqlalchemy_url.query["sslrootcert"] == config.SYSTEM_CA_BUNDLE
    monkeypatch.setattr(config.os.path, "exists", lambda _p: False)
    assert tls.sqlalchemy_url.query["sslrootcert"] == "system"


@pytest.mark.parametrize(
    "var", ["AGENTTRACE_DB_NAME", "AGENTTRACE_DB_USER", "AGENTTRACE_DB_PASSWORD"]
)
@pytest.mark.parametrize("blank", [None, "", "   "])
def test_each_required_setting_is_required(var: str, blank: str | None) -> None:
    with pytest.raises(DatabaseConfigurationError, match=var):
        DatabaseSettings.from_env(env(**{var: blank}))


def test_all_missing_settings_are_named_at_once() -> None:
    with pytest.raises(DatabaseConfigurationError) as info:
        DatabaseSettings.from_env({})
    for var in ("AGENTTRACE_DB_NAME", "AGENTTRACE_DB_USER", "AGENTTRACE_DB_PASSWORD"):
        assert var in str(info.value)


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("AGENTTRACE_DB_PORT", "not-a-number"),
        ("AGENTTRACE_DB_PORT", "0"),
        ("AGENTTRACE_DB_PORT", "70000"),
        ("AGENTTRACE_DB_HOST", "postgres://u:p@host/db"),
        ("AGENTTRACE_DB_HOST", "host:5432/db"),
        ("AGENTTRACE_DB_HOST", "two words"),
    ],
)
def test_invalid_values_are_rejected_naming_only_the_variable(var: str, value: str) -> None:
    with pytest.raises(DatabaseConfigurationError) as info:
        DatabaseSettings.from_env(env(**{var: value}))
    assert var in str(info.value)
    assert value not in str(info.value)
    assert info.value.__cause__ is None and info.value.__suppress_context__


def test_exceptions_never_contain_the_password() -> None:
    cases = [
        env(AGENTTRACE_DB_PORT="nope"),  # invalid port with a password present
        env(AGENTTRACE_DB_NAME=None),  # missing name with a password present
        env(AGENTTRACE_DB_USER="   "),
    ]
    for case in cases:
        with pytest.raises(DatabaseConfigurationError) as info:
            DatabaseSettings.from_env(case)
        assert SECRET not in str(info.value) and SECRET not in repr(info.value)
        assert "s3cr3t" not in str(info.value)


def test_url_round_trips_a_password_full_of_special_characters() -> None:
    url = DatabaseSettings.from_env(env(AGENTTRACE_DB_USER="us er@x")).sqlalchemy_url
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database) == ("localhost", 5432, "agenttrace_test")
    assert url.username == "us er@x"
    assert url.password == SECRET  # decoded value is exact
    rendered = url.render_as_string(hide_password=False)
    # The raw password never appears in the URL text: every special character is percent-encoded.
    assert SECRET not in rendered
    assert "P%40ss%2Fw%3Ard%231%25%3F%26%3DZZ" in rendered


def test_url_and_settings_hide_the_password_when_printed() -> None:
    settings = DatabaseSettings.from_env(env())
    for text in (
        str(settings),
        repr(settings),
        str(settings.sqlalchemy_url),
        repr(settings.sqlalchemy_url),
    ):
        assert SECRET not in text and "s3cr3t" not in text
    assert isinstance(settings.password, SecretStr)
    assert settings.model_dump_json().count(SECRET) == 0


def test_location_has_no_credentials() -> None:
    settings = DatabaseSettings.from_env(env(AGENTTRACE_DB_HOST="db.internal"))
    assert settings.location == "db.internal:5432/agenttrace_test"


def test_settings_are_frozen_and_reject_unknown_fields() -> None:
    settings = DatabaseSettings.from_env(env())
    with pytest.raises(ValueError):
        settings.host = "elsewhere"  # type: ignore[misc]
    with pytest.raises(ValueError):
        DatabaseSettings.model_validate({**settings.model_dump(), "extra": 1})


def test_from_env_reads_the_process_environment_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in env().items():
        monkeypatch.setenv(var, value)
    assert DatabaseSettings.from_env().name == "agenttrace_test"
    for var in ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(DatabaseConfigurationError):
        DatabaseSettings.from_env()
