"""Telegram bot application startup."""

import hashlib
import inspect
import json
import logging
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

from telegram.error import TelegramError
from telegram.ext import Application

from deutsch_lehrer.agent.orchestrator import TutorOrchestrator
from deutsch_lehrer.bot.handlers import create_application
from deutsch_lehrer.config import (
    ConfigurationError,
    LLMSettings,
    TelegramSettings,
)
from deutsch_lehrer.llm.openai_compatible import OpenAICompatibleProvider
from deutsch_lehrer.memory.sqlite_memory import CURRENT_SCHEMA_VERSION, SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)
_TELEGRAM_TOKEN_URL = re.compile(
    r"(?i)(https?://api\.telegram\.org/(?:file/)?bot)[^/\s\"']+"
)
_TELEGRAM_TOKEN = re.compile(r"(?i)\bbot\d{5,}:[A-Za-z0-9_-]+")
_STRUCTURED_FIELDS = (
    "event_name",
    "run_id",
    "trigger",
    "step",
    "step_limit",
    "tool_call_limit",
    "token_limit",
    "remaining_token_budget",
    "max_output_tokens",
    "message_count",
    "available_tool_count",
    "model",
    "finish_reason",
    "prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "cumulative_tokens",
    "total_tokens",
    "tool_call_count",
    "tool_calls",
    "tool_name",
    "tool_call_id",
    "succeeded",
    "error_code",
    "error_type",
    "http_status",
    "latency_ms",
    "duration_ms",
    "elapsed_ms",
    "status",
    "termination_reason",
    "discarded_history_messages",
    "source_files",
    "database_schema_version",
    "gateway_base_url",
)


class _StructuredLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": _redact_telegram_token(record.getMessage()),
        }
        for field in _STRUCTURED_FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        return json.dumps(
            payload, ensure_ascii=True, separators=(",", ":"), default=str
        )


def _redact_telegram_token(message: str) -> str:
    message = _TELEGRAM_TOKEN_URL.sub(r"\1[REDACTED]", message)
    return _TELEGRAM_TOKEN.sub("bot[REDACTED]", message)


def _configure_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_StructuredLogFormatter())
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def _source_fingerprint(label: str, module: object) -> dict[str, str]:
    source_path = Path(inspect.getsourcefile(module) or __file__).resolve()
    source_bytes = source_path.read_bytes()
    modified = datetime.fromtimestamp(source_path.stat().st_mtime, UTC).isoformat()
    return {
        "component": label,
        "path": str(source_path),
        "modified_utc": modified,
        "sha256": hashlib.sha256(source_bytes).hexdigest(),
    }


def build_bot_application() -> Application:
    telegram_settings = TelegramSettings.from_env()
    llm_settings = LLMSettings.from_env()
    provider = OpenAICompatibleProvider(llm_settings)
    memory = SQLiteMemory()
    user_id = str(telegram_settings.allowed_user_id)
    tools = ToolRegistry()
    register_learning_tools(tools, memory, user_id)
    tutor = TutorOrchestrator(provider, tools, memory)
    application = create_application(
        telegram_settings,
        tutor=tutor,
        memory=memory,
        tools=tools,
    )
    application.bot_data["provider"] = provider

    source_files = [
        _source_fingerprint("orchestrator", TutorOrchestrator),
        _source_fingerprint("telegram_handlers", create_application),
    ]
    logger.info(
        "tutor_runtime_loaded",
        extra={
            "event_name": "tutor_runtime_loaded",
            "source_files": source_files,
            "database_schema_version": CURRENT_SCHEMA_VERSION,
            "model": llm_settings.model,
            "gateway_base_url": llm_settings.base_url,
        },
    )

    async def log_runtime_ready(_: Application) -> None:
        logger.info(
            "telegram_runtime_ready",
            extra={"event_name": "telegram_runtime_ready"},
        )

    async def close_provider(_: Application) -> None:
        await provider.aclose()

    application.post_init = log_runtime_ready
    application.post_shutdown = close_provider
    return application


def main() -> None:
    _configure_logging()
    try:
        application = build_bot_application()
        application.run_polling()
    except ConfigurationError as exc:
        logger.error(
            "tutor_configuration_failed",
            extra={
                "event_name": "tutor_configuration_failed",
                "error_type": type(exc).__name__,
            },
        )
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    except TelegramError as exc:
        logger.error(
            "telegram_startup_failed",
            extra={
                "event_name": "telegram_startup_failed",
                "error_type": type(exc).__name__,
            },
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
