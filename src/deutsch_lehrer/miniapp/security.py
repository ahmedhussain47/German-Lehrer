"""Telegram ``initData`` validation, dev-mode guard and rate limiting for the Mini App API.

Every request carries ``Authorization: tma <initData>``. The signature is checked with
HMAC-SHA256 exactly as Telegram documents it (secret = HMAC_SHA256("WebAppData",
bot_token)), ``auth_date`` must be recent, and the user must be the one authorized
Telegram user. The user id always comes from the validated initData, never from the
frontend.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import time
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import parse_qsl

FUTURE_SKEW_SECONDS = 60
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}
_FORWARDED_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")


class InitDataError(ValueError):
    """initData is missing, malformed, tampered, expired or not the authorized user."""


@dataclass(frozen=True)
class TelegramUser:
    id: int
    first_name: str
    language_code: str
    auth_date: int
    dev: bool = False


def sign_init_data(fields: dict[str, str], bot_token: str) -> str:
    """Build a correctly signed initData string (tests and local tooling only)."""
    from urllib.parse import urlencode

    check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def verify_init_data(init_data: str, *, bot_token: str, allowed_user_id: int, max_age: int,
                     now: float | None = None) -> TelegramUser:
    if not init_data or len(init_data) > 8192:
        msg = "initData is missing or too large"
        raise InitDataError(msg)
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True,
                          errors="strict")
    except (UnicodeDecodeError, ValueError) as exc:
        msg = "initData is malformed"
        raise InitDataError(msg) from exc
    if len({k for k, _ in pairs}) != len(pairs):
        msg = "initData has duplicate fields"
        raise InitDataError(msg)
    values = dict(pairs)
    supplied = values.pop("hash", "")
    if len(supplied) != 64 or any(c not in "0123456789abcdef" for c in supplied.lower()):
        msg = "initData signature is missing"
        raise InitDataError(msg)
    check = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, supplied.lower()):
        msg = "initData signature is invalid"
        raise InitDataError(msg)
    raw_date = values.get("auth_date", "")
    if not raw_date.isdecimal():
        msg = "initData auth_date is invalid"
        raise InitDataError(msg)
    auth_date = int(raw_date)
    current = time.time() if now is None else now
    if auth_date > current + FUTURE_SKEW_SECONDS:
        msg = "initData auth_date is in the future"
        raise InitDataError(msg)
    if current - auth_date > max_age:
        msg = "initData has expired; reopen the Mini App"
        raise InitDataError(msg)
    try:
        user = json.loads(values["user"])
    except (KeyError, json.JSONDecodeError) as exc:
        msg = "initData user is invalid"
        raise InitDataError(msg) from exc
    user_id = user.get("id") if isinstance(user, dict) else None
    if isinstance(user_id, bool) or not isinstance(user_id, int) or user_id != allowed_user_id:
        msg = "Telegram user is not authorized"
        raise InitDataError(msg)
    return TelegramUser(user_id, str(user.get("first_name", ""))[:64],
                        str(user.get("language_code", ""))[:8], auth_date)


def is_direct_loopback(client_host: str | None, host_header: str | None,
                       headers: dict[str, str]) -> bool:
    """True only for a request made on this machine without any proxy in between.

    Caddy (production) connects from 127.0.0.1 too, but it adds forwarding headers and
    keeps the public Host: such requests are never treated as local."""
    try:
        peer_ok = client_host is not None and ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        peer_ok = False
    host = (host_header or "").lower()
    if host.startswith("["):
        host = host.split("]")[0] + "]"
    else:
        host = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    if any(h in headers for h in _FORWARDED_HEADERS):
        return False
    return peer_ok and host in _LOOPBACK_HOSTS


def client_key(client_host: str | None, headers: dict[str, str]) -> str:
    """Rate-limit key: the real client behind Caddy (trusted only from loopback)."""
    host = client_host or "unknown"
    try:
        trusted_proxy = ipaddress.ip_address(host).is_loopback
    except ValueError:
        trusted_proxy = False
    forwarded = headers.get("x-forwarded-for", "")
    if trusted_proxy and forwarded:
        return forwarded.split(",")[0].strip()[:64] or host
    return host


class RateLimiter:
    """Sliding-window limit per key (single process; one learner)."""

    def __init__(self, per_minute: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.per_minute = per_minute
        self._clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> float | None:
        """None if allowed, else seconds until the next request is allowed."""
        now = self._clock()
        hits = self._hits[key]
        while hits and now - hits[0] >= 60:
            hits.popleft()
        if len(hits) >= self.per_minute:
            return max(1.0, 60 - (now - hits[0]))
        hits.append(now)
        if len(self._hits) > 1000:  # forget idle keys
            for k in [k for k, v in self._hits.items() if not v]:
                del self._hits[k]
        return None
