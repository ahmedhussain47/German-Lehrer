"""Environment-backed configuration for the LLM gateway."""

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

DEFAULT_LLM_BASE_URL = "http://localhost:20128/v1"


class ConfigurationError(ValueError):
    """Raised when required environment configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class LLMSettings:
    base_url: str
    api_key: str
    model: str
    timeout_seconds: float = 45.0

    def __post_init__(self) -> None:
        for field_name in ("base_url", "api_key", "model"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip():
                raise ConfigurationError(f"{field_name} must be a non-empty string")
        if not self.base_url.startswith(("http://", "https://")):
            raise ConfigurationError("base_url must use HTTP or HTTPS")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ConfigurationError("timeout_seconds must be a positive finite number")
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "LLMSettings":
        if environ is None:
            load_dotenv()
            environ = os.environ

        base_url = environ.get("LLM_BASE_URL", DEFAULT_LLM_BASE_URL).strip()
        api_key = environ.get("LLM_API_KEY", "").strip()
        model = environ.get("LLM_MODEL", "").strip()
        timeout_value = environ.get("LLM_TIMEOUT_SECONDS", "45").strip()

        if not api_key:
            raise ConfigurationError(
                "LLM_API_KEY is required; set the API key issued by your OmniRoute gateway"
            )
        if not model:
            raise ConfigurationError("LLM_MODEL is required")
        try:
            timeout_seconds = float(timeout_value)
        except ValueError as exc:
            raise ConfigurationError("LLM_TIMEOUT_SECONDS must be a number") from exc

        return cls(base_url, api_key, model, timeout_seconds)


@dataclass(frozen=True, slots=True)
class TelegramSettings:
    token: str = field(repr=False)
    allowed_user_id: int

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not self.token.strip():
            raise ConfigurationError("TELEGRAM_BOT_TOKEN must be a non-empty string")
        if (
            isinstance(self.allowed_user_id, bool)
            or not isinstance(self.allowed_user_id, int)
            or self.allowed_user_id <= 0
        ):
            raise ConfigurationError(
                "TELEGRAM_ALLOWED_USER_ID must be a positive integer"
            )
        object.__setattr__(self, "token", self.token.strip())

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "TelegramSettings":
        if environ is None:
            local_env = Path.cwd() / ".env"
            if not local_env.is_file():
                raise ConfigurationError(
                    "Telegram configuration must be set in the local .env file"
                )
            values = dotenv_values(local_env)
        else:
            values = environ

        token = values.get("TELEGRAM_BOT_TOKEN")
        raw_user_id = values.get("TELEGRAM_ALLOWED_USER_ID")
        if not isinstance(token, str) or not token.strip():
            raise ConfigurationError(
                "TELEGRAM_BOT_TOKEN is required in the local .env file"
            )
        if not isinstance(raw_user_id, str) or not raw_user_id.strip():
            raise ConfigurationError(
                "TELEGRAM_ALLOWED_USER_ID is required in the local .env file"
            )
        try:
            allowed_user_id = int(raw_user_id)
        except ValueError as exc:
            raise ConfigurationError(
                "TELEGRAM_ALLOWED_USER_ID must be a positive integer"
            ) from exc
        return cls(token=token, allowed_user_id=allowed_user_id)
