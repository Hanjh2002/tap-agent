"""Test Settings — verify loading from environment variables."""

from __future__ import annotations

import pytest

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
