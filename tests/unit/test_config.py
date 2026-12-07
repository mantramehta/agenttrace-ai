"""Configuration: explicit validation, secrets never shown, no real environment needed."""

import pytest
from pydantic import SecretStr

from agenttrace.config import ENV_VARS, AnthropicSettings, LLMConfigurationError

CANARY_KEY = "sk-ant-test-CANARY-0123456789abcdef"


def env(**overrides: str) -> dict[str, str]:
    return {"ANTHROPIC_API_KEY": CANARY_KEY, **overrides}


def test_from_env_reads_injected_mapping_with_defaults() -> None:
    settings = AnthropicSettings.from_env(env())
    assert settings.api_key.get_secret_value() == CANARY_KEY
    assert settings.base_url == "https://api.anthropic.com"
    assert (settings.timeout_seconds, settings.max_attempts) == (60.0, 3)
    assert settings.max_output_tokens_limit == 16_000


def test_overrides_are_parsed() -> None:
    settings = AnthropicSettings.from_env(
        env(AGENTTRACE_LLM_TIMEOUT_SECONDS=" 12.5 ", AGENTTRACE_LLM_MAX_ATTEMPTS="5")
    )
    assert (settings.timeout_seconds, settings.max_attempts) == (12.5, 5)


@pytest.mark.parametrize("value", [None, "", "   "])
def test_missing_or_empty_key_is_a_configuration_error(value: str | None) -> None:
    environ = {} if value is None else {"ANTHROPIC_API_KEY": value}
    with pytest.raises(LLMConfigurationError, match="ANTHROPIC_API_KEY"):
        AnthropicSettings.from_env(environ)


def test_empty_overrides_count_as_not_set() -> None:
    settings = AnthropicSettings.from_env(env(AGENTTRACE_LLM_TIMEOUT_SECONDS=""))
    assert settings.timeout_seconds == 60.0


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("AGENTTRACE_LLM_TIMEOUT_SECONDS", "0"),
        ("AGENTTRACE_LLM_TIMEOUT_SECONDS", "-1"),
        ("AGENTTRACE_LLM_TIMEOUT_SECONDS", "601"),
        ("AGENTTRACE_LLM_TIMEOUT_SECONDS", "fast"),
        ("AGENTTRACE_LLM_MAX_ATTEMPTS", "0"),
        ("AGENTTRACE_LLM_MAX_ATTEMPTS", "6"),
        ("AGENTTRACE_LLM_RETRY_BASE_DELAY_SECONDS", "0"),
        ("AGENTTRACE_LLM_RETRY_MAX_DELAY_SECONDS", "31"),
        ("AGENTTRACE_LLM_MAX_RETRY_AFTER_SECONDS", "61"),
        ("AGENTTRACE_LLM_MAX_OUTPUT_TOKENS_LIMIT", "0"),
        ("AGENTTRACE_LLM_BASE_URL", "ftp://example.invalid"),
    ],
)
def test_invalid_values_name_the_variable_but_not_the_value(var: str, value: str) -> None:
    with pytest.raises(LLMConfigurationError) as caught:
        AnthropicSettings.from_env(env(**{var: value}))
    message = str(caught.value)
    assert "invalid configuration" in message
    assert var in message and value not in message  # names the variable, never echoes the value
    assert CANARY_KEY not in message
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_max_delay_below_base_delay_is_rejected() -> None:
    with pytest.raises(LLMConfigurationError, match="AGENTTRACE_LLM_RETRY_MAX_DELAY_SECONDS"):
        AnthropicSettings.from_env(
            env(
                AGENTTRACE_LLM_RETRY_BASE_DELAY_SECONDS="5",
                AGENTTRACE_LLM_RETRY_MAX_DELAY_SECONDS="2",
            )
        )


def test_secret_never_appears_in_repr_str_or_json() -> None:
    settings = AnthropicSettings.from_env(env())
    for rendered in (repr(settings), str(settings), settings.model_dump_json()):
        assert CANARY_KEY not in rendered
        assert "**********" in rendered


def test_direct_construction_with_secretstr_needs_no_environment() -> None:
    settings = AnthropicSettings(api_key=SecretStr(CANARY_KEY))
    assert settings.api_key.get_secret_value() == CANARY_KEY


def test_every_setting_has_an_environment_variable() -> None:
    assert set(ENV_VARS) == set(AnthropicSettings.model_fields)
