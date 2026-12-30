"""Test Settings: values load from environment variables and .env, missing
values fall back to their defaults, and out-of-range values are rejected."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tap.config import Settings

def test_settings_loads_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings loads from dummy environment variables, not .env file."""
    # Override environment variables
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-api-key")
    monkeypatch.setenv("TAP_MODEL", "gemini-dummy-model")
    monkeypatch.setenv("TAP_MAX_ITERATIONS", "5")
    monkeypatch.setenv("TAP_THINKING", "off")

    # Re-initialize Settings to pick up the new environment variables
    # Pydantic's BaseSettings might cache, but for testing it should be fine
    # if we force a fresh load.
    settings = Settings()
    
    assert settings.gemini_api_key == "dummy-api-key"
    assert settings.tap_model == "gemini-dummy-model"
    assert settings.tap_max_iterations == 5
    assert settings.tap_thinking == "off"


def test_settings_ignores_removed_tap_language_in_env_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """A .env written for an older version may still set TAP_LANGUAGE, which is no
    longer a setting. Settings must load anyway (extra="ignore"), not refuse to
    start; the stale value is simply dropped."""
    monkeypatch.chdir(tmp_path)  # Settings reads .env from the current directory
    (tmp_path / ".env").write_text(
        "GEMINI_API_KEY=key-from-dotenv\nTAP_LANGUAGE=vi\n", encoding="utf-8"
    )
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    settings = Settings()

    assert settings.gemini_api_key == "key-from-dotenv"
    assert "tap_language" not in Settings.model_fields


def test_settings_default_requests_per_minute_is_10(monkeypatch, tmp_path) -> None:
    """With TAP_REQUESTS_PER_MINUTE unset, Settings uses 10.

    The test runs in an empty tmp_path and removes the env var, so a value set
    in the developer's real .env or shell cannot reach Settings and make the
    default look wrong.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.delenv("TAP_REQUESTS_PER_MINUTE", raising=False)

    settings = Settings()

    assert settings.tap_requests_per_minute == 10


def test_settings_rejects_negative_requests_per_minute(monkeypatch, tmp_path) -> None:
    """TAP_REQUESTS_PER_MINUTE=-1 is rejected when Settings loads.

    GEMINI_API_KEY is set so a missing key cannot be the cause of the
    ValidationError; the assert on `loc` checks that the error is about this
    field.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.setenv("TAP_REQUESTS_PER_MINUTE", "-1")

    with pytest.raises(ValidationError) as exc_info:
        Settings()

    assert exc_info.value.errors()[0]["loc"] == ("tap_requests_per_minute",)


def test_settings_accepts_fractional_requests_per_minute(monkeypatch, tmp_path) -> None:
    """TAP_REQUESTS_PER_MINUTE=0.5 is kept as 0.5 (one call every 2 minutes):
    the setting is a float, so it can go below one call per minute."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy")
    monkeypatch.setenv("TAP_REQUESTS_PER_MINUTE", "0.5")

    settings = Settings()

    assert settings.tap_requests_per_minute == 0.5
