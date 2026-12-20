"""Logging that never prints credentials."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable

_PATTERNS = (
    re.compile(r"(?i)(api\.telegram\.org/(?:file/)?bot)[^/\s\"']+"),
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}\b"),  # Telegram bot token
    re.compile(r"\bsk-or-[A-Za-z0-9_-]{10,}\b"),  # OpenRouter key
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),  # Google AI Studio (Gemini) key
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),  # GitHub fine-grained token
    re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?(?:bearer|tma)\s+)[^\s\"']+"),
)


def redact(text: str, secrets: Iterable[str] = ()) -> str:
    for secret in secrets:
        if secret and len(secret) >= 8:
            text = text.replace(secret, "[REDACTED]")
    for pattern in _PATTERNS:
        if pattern.groups:
            text = pattern.sub(lambda m: m.group(1) + "[REDACTED]", text)
        else:
            text = pattern.sub("[REDACTED]", text)
    return text


class RedactingFilter(logging.Filter):
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = [s for s in secrets if s]

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if record.exc_info:
            message += "\n" + logging.Formatter().formatException(record.exc_info)
            record.exc_info = None
            record.exc_text = None
        record.msg = redact(message, self._secrets)
        record.args = None
        return True


def configure_logging(secrets: Iterable[str] = (), level: int = logging.INFO) -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(RedactingFilter(secrets))
    logging.basicConfig(level=level, handlers=[handler], force=True)
    # httpx logs full request URLs, which contain the Telegram bot token.
    for noisy in ("httpx", "httpx2", "httpcore", "httpcore2", "openai", "telegram.ext.ExtBot",
                  "apscheduler"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
