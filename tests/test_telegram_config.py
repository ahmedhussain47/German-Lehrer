from pathlib import Path

import pytest

from deutsch_lehrer.config import ConfigurationError, TelegramSettings
from deutsch_lehrer.main import _redact_telegram_token


def test_telegram_settings_read_only_the_local_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "123456:test-telegram-token"
    (tmp_path / ".env").write_text(
        f"TELEGRAM_BOT_TOKEN={token}\nTELEGRAM_ALLOWED_USER_ID=12345\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "environment-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "54321")

    settings = TelegramSettings.from_env()

    assert settings.token == token
    assert settings.allowed_user_id == 12345
    assert token not in repr(settings)


@pytest.mark.parametrize("value", ["0", "-1", "not-an-id"])
def test_telegram_settings_reject_invalid_allowed_user_ids(value: str) -> None:
    with pytest.raises(ConfigurationError, match="positive integer"):
        TelegramSettings.from_env(
            {
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_ALLOWED_USER_ID": value,
            }
        )


def test_telegram_settings_reject_empty_allowed_user_id() -> None:
    with pytest.raises(ConfigurationError, match="is required"):
        TelegramSettings.from_env(
            {
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_ALLOWED_USER_ID": "",
            }
        )


def test_telegram_settings_require_a_local_env_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "environment-token")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "12345")

    with pytest.raises(ConfigurationError, match="local .env file"):
        TelegramSettings.from_env()


def test_telegram_settings_accepts_only_https_mini_app_urls() -> None:
    settings = TelegramSettings(
        "test-token",
        12345,
        "https://learn.example.org/mini-app",
    )

    assert settings.mini_app_url == "https://learn.example.org/mini-app"
    with pytest.raises(ConfigurationError, match="HTTPS URL"):
        TelegramSettings("test-token", 12345, "http://localhost:5173")


@pytest.mark.parametrize(
    "url",
    [
        "https://api.telegram.org/bot123456:test_token/getMe",
        "https://api.telegram.org/file/bot123456:test_token/document",
    ],
)
def test_telegram_token_is_redacted_from_http_urls(url: str) -> None:
    redacted = _redact_telegram_token(f"HTTP Request: POST {url}")

    assert "123456:test_token" not in redacted
    assert "[REDACTED]" in redacted
