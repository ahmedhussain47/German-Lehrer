"""Environment settings for the Telegram tutor (Phase 1).

Secrets are ``SecretStr`` so they never appear in ``repr`` or logs. Learner-facing
preferences (daily target, interval, hours ...) live in SQLite and are editable in
Telegram; the values here are only their first-run defaults.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel, Field, SecretStr, field_validator

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
DEFAULT_FALLBACK_MODELS = (
    "google/gemma-4-31b-it:free",
    "z-ai/glm-5.3:free",
    "recursive/flint-v1.1:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
)
_AUTO_ROUTERS = {"openrouter/auto", "openrouter/free", "auto"}

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
# Stable Flash-class models listed as "Free of charge" on Google's pricing page (Dec 2026).
DEFAULT_GEMINI_MODELS = ("gemini-3.8-flash", "gemini-3.5-flash-lite")
GITHUB_MODELS_BASE_URL = "https://models.github.ai/inference"
DEFAULT_GITHUB_MODELS = ("openai/gpt-4.1-mini",)
PROVIDERS = ("gemini", "github", "openrouter")
DEFAULT_PROVIDER_CHAIN = PROVIDERS


@dataclass(frozen=True)
class ProviderConfig:
    """One entry of the provider chain: an OpenAI-compatible endpoint plus its models."""

    name: str
    base_url: str
    api_key: str = field(repr=False)
    models: tuple[str, ...]
    request_timeout: float
    interactive_timeout: float
    daily_budget: int
    generation_reserve: int
    max_attempts: int
    # Where a "per day" 429 applies: Gemini counts per project and model, OpenRouter
    # counts all free models together.
    daily_cap_scope: str = "provider"
    headers: tuple[tuple[str, str], ...] = ()


class SettingsError(ValueError):
    """Configuration is missing, invalid or unsafe."""


class AppSettings(BaseModel):
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_dev_bot_token: SecretStr = SecretStr("")
    telegram_allowed_user_id: int = 0

    llm_base_url: str = OPENROUTER_BASE_URL
    llm_api_key: SecretStr = SecretStr("")
    llm_model: str = DEFAULT_MODEL
    llm_fallback_models: list[str] = Field(default_factory=lambda: list(DEFAULT_FALLBACK_MODELS))
    allow_paid_models: bool = False
    openrouter_app_name: str = "Deutsch-Lehrer"
    openrouter_site_url: str = "https://github.com/ahmedhussain47/Deutsch-Lehrer"
    llm_timeout_seconds: float = Field(default=150, ge=5)
    llm_interactive_timeout_seconds: float = Field(default=45, ge=5)
    llm_batch_size: int = Field(default=6, ge=1, le=20)
    llm_daily_request_budget: int = Field(default=40, ge=0)
    llm_generation_reserve: int = Field(default=12, ge=0)

    llm_provider_chain: list[str] = Field(default_factory=lambda: list(DEFAULT_PROVIDER_CHAIN))
    llm_max_attempts: int = Field(default=3, ge=1, le=5)

    gemini_api_key: SecretStr = SecretStr("")
    gemini_base_url: str = GEMINI_BASE_URL
    gemini_models: list[str] = Field(default_factory=lambda: list(DEFAULT_GEMINI_MODELS))
    gemini_timeout_seconds: float = Field(default=90, ge=5)
    gemini_interactive_timeout_seconds: float = Field(default=40, ge=5)
    gemini_daily_request_budget: int = Field(default=200, ge=0)
    gemini_generation_reserve: int = Field(default=40, ge=0)
    gemini_max_attempts: int = Field(default=2, ge=1, le=5)

    github_models_token: SecretStr = SecretStr("")
    github_models_base_url: str = GITHUB_MODELS_BASE_URL
    github_models_models: list[str] = Field(default_factory=lambda: list(DEFAULT_GITHUB_MODELS))
    github_models_timeout_seconds: float = Field(default=90, ge=5)
    github_models_interactive_timeout_seconds: float = Field(default=40, ge=5)
    github_models_daily_request_budget: int = Field(default=40, ge=0)
    github_models_generation_reserve: int = Field(default=10, ge=0)
    github_models_max_attempts: int = Field(default=2, ge=1, le=5)

    # Mini App API (FastAPI behind Caddy) and the bot's menu button
    miniapp_url: str = ""
    miniapp_origin: str = ""
    miniapp_dev_mode: bool = False
    miniapp_init_data_max_age_seconds: int = Field(default=86400, ge=60, le=7 * 86400)
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_rate_limit_per_minute: int = Field(default=180, ge=10)
    api_ai_rate_limit_per_minute: int = Field(default=12, ge=1)

    database_path: Path = Path("data") / "learner_memory.sqlite3"
    audio_cache_dir: Path = Path("data") / "audio"
    backup_dir: Path = Path("data") / "backups"

    default_timezone: str = "Europe/Berlin"
    default_daily_target: int = 20
    default_interval_minutes: int = 30
    default_start_time: str = "08:00"
    default_end_time: str = "17:30"
    tts_enabled: bool = True

    @field_validator("llm_base_url", "gemini_base_url", "github_models_base_url")
    @classmethod
    def _base_url(cls, v: str) -> str:
        v = v.strip().rstrip("/")
        if not v.startswith("https://"):
            msg = "LLM base URLs must be https:// URLs"
            raise ValueError(msg)
        return v

    @field_validator("miniapp_url")
    @classmethod
    def _miniapp_url(cls, v: str) -> str:
        v = v.strip()
        if v and not v.startswith("https://"):
            msg = "TELEGRAM_MINI_APP_URL must be an https:// URL (Telegram requires it)"
            raise ValueError(msg)
        return v

    @field_validator("miniapp_origin")
    @classmethod
    def _origin(cls, v: str) -> str:
        from urllib.parse import urlsplit

        v = v.strip().rstrip("/")
        if not v:
            return v
        parts = urlsplit(v)
        if parts.scheme not in {"https", "http"} or not parts.hostname or parts.path or \
                parts.query or parts.username:
            msg = "MINIAPP_ORIGIN must be an exact origin like https://user.github.io"
            raise ValueError(msg)
        if parts.scheme == "http" and parts.hostname not in {"localhost", "127.0.0.1"}:
            msg = "MINIAPP_ORIGIN must use https (http only for localhost)"
            raise ValueError(msg)
        return v

    @field_validator("llm_provider_chain")
    @classmethod
    def _chain(cls, v: list[str]) -> list[str]:
        chain: list[str] = []
        for name in (n.strip().lower() for n in v):
            if name not in PROVIDERS:
                msg = f"LLM_PROVIDER_CHAIN contains unknown provider {name!r} ({', '.join(PROVIDERS)})"
                raise ValueError(msg)
            if name not in chain:
                chain.append(name)
        if not chain:
            msg = "LLM_PROVIDER_CHAIN is empty"
            raise ValueError(msg)
        return chain

    # ---- derived --------------------------------------------------------
    @property
    def model_chain(self) -> list[str]:
        chain: list[str] = []
        for model in [self.llm_model, *self.llm_fallback_models]:
            model = model.strip()
            if model and model not in chain:
                chain.append(model)
        return chain

    def bot_token(self, *, dev: bool = False) -> str:
        if dev:
            token = self.telegram_dev_bot_token.get_secret_value()
            if not token:
                msg = "--dev needs TELEGRAM_DEV_BOT_TOKEN in .env"
                raise SettingsError(msg)
            return token
        return self.telegram_bot_token.get_secret_value()

    def secrets(self) -> list[str]:
        values = (
            self.telegram_bot_token.get_secret_value(),
            self.telegram_dev_bot_token.get_secret_value(),
            self.llm_api_key.get_secret_value(),
            self.gemini_api_key.get_secret_value(),
            self.github_models_token.get_secret_value(),
        )
        return [v for v in values if v]

    # ---- guards ---------------------------------------------------------
    def check_free_model_guard(self) -> None:
        """Refuse paid, alias and router models before anything is sent."""
        if not self.model_chain:
            msg = "LLM_MODEL is empty"
            raise SettingsError(msg)
        for name, models in (
            ("LLM_MODEL", [self.llm_model]),
            ("LLM_FALLBACK_MODELS", self.llm_fallback_models),
        ):
            for model in (m.strip() for m in models):
                if not model:
                    continue
                if model.startswith("~"):
                    msg = f"{name} contains alias model {model!r}; '~' aliases are never allowed"
                    raise SettingsError(msg)
                if model.split(":")[0] in _AUTO_ROUTERS or model.startswith("openrouter/"):
                    msg = f"{name} contains router model {model!r}; routers are never allowed"
                    raise SettingsError(msg)
                if "," in model or " " in model:
                    msg = f"{name} entry {model!r} is not a single model id"
                    raise SettingsError(msg)
                if not self.allow_paid_models and not model.endswith(":free"):
                    msg = (
                        f"{name} contains {model!r}, which is not a free model (must end in "
                        "':free'). Set ALLOW_PAID_MODELS=true to override."
                    )
                    raise SettingsError(msg)

    def check_provider_guards(self) -> None:
        """Model and key checks for every provider that is configured (has a key)."""
        for model in [*self.gemini_models, *self.github_models_models]:
            _check_single_model("GEMINI_MODELS/GITHUB_MODELS_MODELS", model.strip())
        gemini = self.gemini_api_key.get_secret_value()
        if gemini and (gemini.startswith(("sk-or-", "github_pat_", "ghp_")) or " " in gemini):
            msg = "GEMINI_API_KEY does not look like a Google AI Studio key"
            raise SettingsError(msg)
        token = self.github_models_token.get_secret_value()
        if token and not token.startswith("github_pat_"):
            msg = (
                "GITHUB_MODELS_TOKEN must be a fine-grained personal access token "
                "(github_pat_...) with only the 'models: read' permission"
            )
            raise SettingsError(msg)
        if "openrouter" in self.llm_provider_chain and self.llm_api_key.get_secret_value():
            self.check_free_model_guard()
            self.check_llm_key()
        for name, budget, reserve in (
            ("GEMINI", self.gemini_daily_request_budget, self.gemini_generation_reserve),
            ("GITHUB_MODELS", self.github_models_daily_request_budget,
             self.github_models_generation_reserve),
        ):
            if reserve > budget:
                msg = f"{name}_GENERATION_RESERVE cannot exceed {name}_DAILY_REQUEST_BUDGET"
                raise SettingsError(msg)

    def providers(self) -> tuple[list[ProviderConfig], list[str]]:
        """The configured provider chain, plus one line per provider that is skipped."""
        configs: list[ProviderConfig] = []
        skipped: list[str] = []
        for name in self.llm_provider_chain:
            if name == "gemini":
                key = self.gemini_api_key.get_secret_value()
                if not key:
                    skipped.append("gemini skipped: GEMINI_API_KEY is not set")
                    continue
                configs.append(ProviderConfig(
                    "gemini", self.gemini_base_url, key, _models(self.gemini_models),
                    self.gemini_timeout_seconds, self.gemini_interactive_timeout_seconds,
                    self.gemini_daily_request_budget, self.gemini_generation_reserve,
                    self.gemini_max_attempts, daily_cap_scope="model",
                ))
            elif name == "github":
                key = self.github_models_token.get_secret_value()
                if not key:
                    skipped.append("github skipped: GITHUB_MODELS_TOKEN is not set")
                    continue
                configs.append(ProviderConfig(
                    "github", self.github_models_base_url, key, _models(self.github_models_models),
                    self.github_models_timeout_seconds,
                    self.github_models_interactive_timeout_seconds,
                    self.github_models_daily_request_budget,
                    self.github_models_generation_reserve, self.github_models_max_attempts,
                    daily_cap_scope="model",
                    headers=(("X-GitHub-Api-Version", "2022-11-28"),),
                ))
            else:
                key = self.llm_api_key.get_secret_value()
                if not key:
                    skipped.append("openrouter skipped: LLM_API_KEY is not set")
                    continue
                configs.append(ProviderConfig(
                    "openrouter", self.llm_base_url, key, tuple(self.model_chain),
                    self.llm_timeout_seconds, self.llm_interactive_timeout_seconds,
                    self.llm_daily_request_budget, self.llm_generation_reserve,
                    self.llm_max_attempts,
                    headers=(("HTTP-Referer", self.openrouter_site_url),
                             ("X-Title", self.openrouter_app_name)),
                ))
        return configs, skipped

    def check_llm_key(self) -> None:
        key = self.llm_api_key.get_secret_value()
        if not key:
            msg = "LLM_API_KEY is missing"
            raise SettingsError(msg)
        if not key.startswith("sk-or-"):
            msg = "LLM_API_KEY is not an OpenRouter key (it must start with 'sk-or-')"
            raise SettingsError(msg)

    def check_telegram(self, *, dev: bool = False) -> None:
        if not self.bot_token(dev=dev):
            msg = "TELEGRAM_BOT_TOKEN is missing"
            raise SettingsError(msg)
        if self.telegram_allowed_user_id <= 0:
            msg = "TELEGRAM_ALLOWED_USER_ID must be a positive integer"
            raise SettingsError(msg)

    def api_is_loopback(self) -> bool:
        from ipaddress import ip_address

        host = self.api_host.strip().lower()
        if host == "localhost":
            return True
        try:
            return ip_address(host).is_loopback
        except ValueError:
            return False

    def check_api(self) -> None:
        """Dev mode (mocked initData) can never run where anyone else could reach it."""
        if self.telegram_allowed_user_id <= 0:
            msg = "TELEGRAM_ALLOWED_USER_ID must be a positive integer"
            raise SettingsError(msg)
        if self.miniapp_dev_mode:
            if not self.api_is_loopback():
                msg = (f"MINIAPP_DEV_MODE=true refuses to run on the non-loopback address "
                       f"{self.api_host!r}; dev mode is only for 127.0.0.1")
                raise SettingsError(msg)
            from urllib.parse import urlsplit

            if self.miniapp_origin and urlsplit(self.miniapp_origin).hostname not in {
                    "localhost", "127.0.0.1"}:
                msg = "MINIAPP_DEV_MODE=true cannot be combined with a public MINIAPP_ORIGIN"
                raise SettingsError(msg)
        elif not self.telegram_bot_token.get_secret_value():
            msg = "TELEGRAM_BOT_TOKEN is needed to validate Telegram initData"
            raise SettingsError(msg)

    def check_budget(self) -> None:
        if self.llm_generation_reserve > self.llm_daily_request_budget:
            msg = "LLM_GENERATION_RESERVE cannot exceed LLM_DAILY_REQUEST_BUDGET"
            raise SettingsError(msg)


def _check_single_model(name: str, model: str) -> None:
    if not model:
        return
    if model.startswith("~"):
        msg = f"{name} contains alias model {model!r}; '~' aliases are never allowed"
        raise SettingsError(msg)
    if model.split(":")[0] in _AUTO_ROUTERS or model.startswith("openrouter/"):
        msg = f"{name} contains router model {model!r}; routers are never allowed"
        raise SettingsError(msg)
    if "," in model or " " in model:
        msg = f"{name} entry {model!r} is not a single model id"
        raise SettingsError(msg)


def _models(models: list[str]) -> tuple[str, ...]:
    out: list[str] = []
    for model in (m.strip() for m in models):
        if model and model not in out:
            out.append(model)
    return tuple(out)


def _bool(value: str | None, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _list(value: str | None, default: tuple[str, ...]) -> list[str]:
    if value is None:
        return list(default)
    return [v.strip() for v in value.split(",") if v.strip()]


def load_settings(
    env_file: str | os.PathLike[str] | None = ".env",
    environ: Mapping[str, str] | None = None,
) -> AppSettings:
    """Read ``.env`` then the process environment (process env wins)."""
    from dotenv import dotenv_values

    values: dict[str, str] = {}
    if env_file is not None and Path(env_file).is_file():
        values.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
    source = os.environ if environ is None else environ
    values.update({k: v for k, v in source.items() if v})

    def get(key: str, default: str = "") -> str:
        value = values.get(key)
        return value.strip() if value and value.strip() else default

    raw_user = get("TELEGRAM_ALLOWED_USER_ID", "0")
    try:
        user_id = int(raw_user)
    except ValueError as exc:
        msg = "TELEGRAM_ALLOWED_USER_ID must be an integer"
        raise SettingsError(msg) from exc
    try:
        return AppSettings(
            telegram_bot_token=SecretStr(get("TELEGRAM_BOT_TOKEN")),
            telegram_dev_bot_token=SecretStr(get("TELEGRAM_DEV_BOT_TOKEN")),
            telegram_allowed_user_id=user_id,
            llm_base_url=get("LLM_BASE_URL", OPENROUTER_BASE_URL),
            llm_api_key=SecretStr(get("LLM_API_KEY")),
            llm_model=get("LLM_MODEL", DEFAULT_MODEL),
            llm_fallback_models=_list(values.get("LLM_FALLBACK_MODELS"), DEFAULT_FALLBACK_MODELS),
            allow_paid_models=_bool(values.get("ALLOW_PAID_MODELS"), False),
            openrouter_app_name=get("OPENROUTER_APP_NAME", "Deutsch-Lehrer"),
            openrouter_site_url=get(
                "OPENROUTER_SITE_URL", "https://github.com/ahmedhussain47/Deutsch-Lehrer"
            ),
            llm_timeout_seconds=float(get("LLM_TIMEOUT_SECONDS", "150")),
            llm_interactive_timeout_seconds=float(get("LLM_INTERACTIVE_TIMEOUT_SECONDS", "45")),
            llm_batch_size=int(get("LLM_BATCH_SIZE", "6")),
            llm_daily_request_budget=int(get("LLM_DAILY_REQUEST_BUDGET", "40")),
            llm_generation_reserve=int(get("LLM_GENERATION_RESERVE", "12")),
            llm_provider_chain=_list(values.get("LLM_PROVIDER_CHAIN"), DEFAULT_PROVIDER_CHAIN),
            llm_max_attempts=int(get("LLM_MAX_ATTEMPTS", "3")),
            gemini_api_key=SecretStr(get("GEMINI_API_KEY")),
            gemini_base_url=get("GEMINI_BASE_URL", GEMINI_BASE_URL),
            gemini_models=_list(values.get("GEMINI_MODELS"), DEFAULT_GEMINI_MODELS),
            gemini_timeout_seconds=float(get("GEMINI_TIMEOUT_SECONDS", "90")),
            gemini_interactive_timeout_seconds=float(
                get("GEMINI_INTERACTIVE_TIMEOUT_SECONDS", "40")),
            gemini_daily_request_budget=int(get("GEMINI_DAILY_REQUEST_BUDGET", "200")),
            gemini_generation_reserve=int(get("GEMINI_GENERATION_RESERVE", "40")),
            gemini_max_attempts=int(get("GEMINI_MAX_ATTEMPTS", "2")),
            github_models_token=SecretStr(get("GITHUB_MODELS_TOKEN")),
            github_models_base_url=get("GITHUB_MODELS_BASE_URL", GITHUB_MODELS_BASE_URL),
            github_models_models=_list(values.get("GITHUB_MODELS_MODELS"), DEFAULT_GITHUB_MODELS),
            github_models_timeout_seconds=float(get("GITHUB_MODELS_TIMEOUT_SECONDS", "90")),
            github_models_interactive_timeout_seconds=float(
                get("GITHUB_MODELS_INTERACTIVE_TIMEOUT_SECONDS", "40")),
            github_models_daily_request_budget=int(
                get("GITHUB_MODELS_DAILY_REQUEST_BUDGET", "40")),
            github_models_generation_reserve=int(get("GITHUB_MODELS_GENERATION_RESERVE", "10")),
            github_models_max_attempts=int(get("GITHUB_MODELS_MAX_ATTEMPTS", "2")),
            miniapp_url=get("TELEGRAM_MINI_APP_URL"),
            miniapp_origin=get("MINIAPP_ORIGIN"),
            miniapp_dev_mode=_bool(values.get("MINIAPP_DEV_MODE"), False),
            miniapp_init_data_max_age_seconds=int(
                get("MINIAPP_INIT_DATA_MAX_AGE_SECONDS", "86400")),
            api_host=get("API_HOST", "127.0.0.1"),
            api_port=int(get("API_PORT", "8000")),
            api_rate_limit_per_minute=int(get("API_RATE_LIMIT_PER_MINUTE", "180")),
            api_ai_rate_limit_per_minute=int(get("API_AI_RATE_LIMIT_PER_MINUTE", "12")),
            database_path=Path(get("DATABASE_PATH", str(Path("data") / "learner_memory.sqlite3"))),
            audio_cache_dir=Path(get("AUDIO_CACHE_DIR", str(Path("data") / "audio"))),
            backup_dir=Path(get("BACKUP_DIR", str(Path("data") / "backups"))),
            default_timezone=get("TIMEZONE", "Europe/Berlin"),
            default_daily_target=int(get("DAILY_WORD_LIMIT", "20")),
            default_interval_minutes=int(get("NOTIFICATION_INTERVAL_MINUTES", "30")),
            default_start_time=get("DAILY_START_TIME", "08:00"),
            default_end_time=get("DAILY_END_TIME", "17:30"),
            tts_enabled=_bool(values.get("TTS_ENABLED"), True),
        )
    except ValueError as exc:
        raise SettingsError(str(exc)) from exc
