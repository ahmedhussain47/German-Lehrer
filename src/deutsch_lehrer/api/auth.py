"""Telegram initData verification and opaque Mini App sessions."""

import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl

from deutsch_lehrer.config import MiniAppSettings
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory


class TelegramInitDataError(ValueError):
    """Telegram initData is malformed, expired, or has an invalid signature."""


class LocalAuthenticationError(ValueError):
    """Local sign-in failed without disclosing whether the password was close."""


class LocalAuthenticationLockedError(LocalAuthenticationError):
    """Local sign-in is temporarily locked after repeated failures."""


class LocalAuthenticationAlreadyConfiguredError(ValueError):
    """Local password setup has already been completed."""


@dataclass(frozen=True, slots=True)
class VerifiedTelegramIdentity:
    user_id: str
    auth_date: int
    init_data_hash: str


@dataclass(frozen=True, slots=True)
class MiniAppSession:
    user_id: str
    session_id: str
    bearer_token: str
    expires_at: str


def verify_telegram_init_data(
    init_data: str,
    *,
    bot_token: str,
    allowed_user_id: int,
    settings: MiniAppSettings,
    now: int | None = None,
) -> VerifiedTelegramIdentity:
    if not isinstance(init_data, str) or not init_data or len(init_data) > 8192:
        raise TelegramInitDataError("initData is missing or too large")
    if not isinstance(bot_token, str) or not bot_token:
        raise ValueError("bot_token must be a non-empty string")
    if (
        isinstance(allowed_user_id, bool)
        or not isinstance(allowed_user_id, int)
        or allowed_user_id <= 0
    ):
        raise ValueError("allowed_user_id must be a positive integer")

    try:
        pairs = parse_qsl(
            init_data,
            keep_blank_values=True,
            strict_parsing=True,
            encoding="utf-8",
            errors="strict",
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise TelegramInitDataError("initData is malformed") from exc
    if not pairs or len({key for key, _ in pairs}) != len(pairs):
        raise TelegramInitDataError("initData has duplicate or missing fields")

    values = dict(pairs)
    supplied_hash = values.pop("hash", None)
    if (
        supplied_hash is None
        or len(supplied_hash) != 64
        or any(character not in "0123456789abcdefABCDEF" for character in supplied_hash)
    ):
        raise TelegramInitDataError("initData signature is missing or malformed")

    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(values.items())
    )
    secret_key = hmac.new(
        b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected_hash, supplied_hash.lower()):
        raise TelegramInitDataError("initData signature is invalid")

    raw_auth_date = values.get("auth_date")
    if raw_auth_date is None or not raw_auth_date.isdecimal():
        raise TelegramInitDataError("initData auth_date is invalid")
    auth_date = int(raw_auth_date)
    current_time = int(time.time()) if now is None else now
    if auth_date > current_time + settings.future_clock_skew_seconds:
        raise TelegramInitDataError("initData auth_date is in the future")
    if current_time - auth_date > settings.init_data_max_age_seconds:
        raise TelegramInitDataError("initData has expired")

    try:
        user = json.loads(values["user"])
    except (KeyError, json.JSONDecodeError) as exc:
        raise TelegramInitDataError("initData user is invalid") from exc
    if (
        not isinstance(user, dict)
        or isinstance(user.get("id"), bool)
        or not isinstance(user.get("id"), int)
        or user["id"] != allowed_user_id
    ):
        raise TelegramInitDataError("Telegram user is not authorized")

    return VerifiedTelegramIdentity(
        user_id=str(user["id"]),
        auth_date=auth_date,
        init_data_hash=hashlib.sha256(data_check_string.encode("utf-8")).hexdigest(),
    )


class MiniAppAuthService:
    def __init__(
        self,
        memory: SQLiteMemory,
        *,
        bot_token: str,
        allowed_user_id: int,
        settings: MiniAppSettings,
    ) -> None:
        self._memory = memory
        self._bot_token = bot_token
        self._allowed_user_id = allowed_user_id
        self._settings = settings

    async def create_session(
        self, init_data: str, *, now: int | None = None
    ) -> MiniAppSession:
        current_time = int(time.time()) if now is None else now
        identity = verify_telegram_init_data(
            init_data,
            bot_token=self._bot_token,
            allowed_user_id=self._allowed_user_id,
            settings=self._settings,
            now=current_time,
        )
        bearer_token = secrets.token_urlsafe(32)
        expires_at = datetime.fromtimestamp(current_time, UTC) + timedelta(
            seconds=self._settings.session_ttl_seconds
        )
        expires_at_text = expires_at.isoformat(timespec="microseconds")
        record = await self._memory.create_mini_app_session(
            identity.user_id,
            init_data_hash=identity.init_data_hash,
            auth_date=identity.auth_date,
            replay_expires_at=(
                identity.auth_date
                + self._settings.init_data_max_age_seconds
                + self._settings.future_clock_skew_seconds
            ),
            token_hash=hashlib.sha256(bearer_token.encode("ascii")).hexdigest(),
            session_expires_at=expires_at_text,
        )
        return MiniAppSession(
            user_id=identity.user_id,
            session_id=str(record["session_id"]),
            bearer_token=bearer_token,
            expires_at=str(record["expires_at"]),
        )

    async def get_session(self, bearer_token: str) -> dict[str, object] | None:
        if not isinstance(bearer_token, str) or not bearer_token:
            return None
        token_hash = hashlib.sha256(bearer_token.encode("utf-8")).hexdigest()
        session = await self._memory.get_mini_app_session(token_hash)
        if session is None or session["user_id"] != str(self._allowed_user_id):
            return None
        return session

    async def revoke_session(self, bearer_token: str) -> bool:
        if not isinstance(bearer_token, str) or not bearer_token:
            return False
        token_hash = hashlib.sha256(bearer_token.encode("utf-8")).hexdigest()
        return await self._memory.revoke_mini_app_session(token_hash)


class LocalPasswordAuthService:
    _PASSWORD_MIN_LENGTH = 14
    _PASSWORD_MAX_LENGTH = 128
    _MAX_FAILED_ATTEMPTS = 5
    _LOCK_SECONDS = 300

    def __init__(
        self,
        memory: SQLiteMemory,
        *,
        user_id: str,
        session_ttl_seconds: int,
    ) -> None:
        self._memory = memory
        self._user_id = user_id
        self._session_ttl_seconds = session_ttl_seconds

    async def setup_required(self) -> bool:
        return await self._memory.get_local_auth_credentials(self._user_id) is None

    async def setup(self, password: str) -> MiniAppSession:
        _validate_local_password(password)
        salt = secrets.token_bytes(16)
        password_hash = _scrypt_password(password, salt)
        created = await self._memory.create_local_auth_credentials(
            self._user_id,
            password_salt=salt,
            password_hash=password_hash,
        )
        if not created:
            raise LocalAuthenticationAlreadyConfiguredError(
                "Local password setup has already been completed."
            )
        return await self._create_session()

    async def login(self, password: str) -> MiniAppSession:
        if (
            not isinstance(password, str)
            or not self._PASSWORD_MIN_LENGTH <= len(password) <= self._PASSWORD_MAX_LENGTH
        ):
            raise LocalAuthenticationError("Sign-in failed.")
        credentials = await self._memory.get_local_auth_credentials(self._user_id)
        if credentials is None:
            raise LocalAuthenticationError("Local sign-in is not configured.")
        now = int(time.time())
        locked_until = credentials["locked_until"]
        if isinstance(locked_until, int) and locked_until > now:
            raise LocalAuthenticationLockedError(
                "Too many sign-in attempts. Try again in a few minutes."
            )

        salt = credentials["password_salt"]
        expected = credentials["password_hash"]
        if not isinstance(salt, bytes) or not isinstance(expected, bytes):
            raise TypeError("Stored local authentication data is invalid.")
        supplied = _scrypt_password(password, salt)
        if not hmac.compare_digest(supplied, expected):
            locked = await self._memory.record_local_auth_failure(
                self._user_id,
                maximum_attempts=self._MAX_FAILED_ATTEMPTS,
                lock_seconds=self._LOCK_SECONDS,
            )
            if locked:
                raise LocalAuthenticationLockedError(
                    "Too many sign-in attempts. Try again in a few minutes."
                )
            raise LocalAuthenticationError("Sign-in failed.")

        await self._memory.reset_local_auth_failures(self._user_id)
        return await self._create_session()

    async def reset(self, old_password: str, new_password: str) -> MiniAppSession:
        """Reset password with old password verification."""
        _validate_local_password(old_password)
        _validate_local_password(new_password)

        # Verify old password first
        credentials = await self._memory.get_local_auth_credentials(self._user_id)
        if credentials is None:
            raise LocalAuthenticationError("Local sign-in is not configured.")

        salt = credentials["password_salt"]
        expected = credentials["password_hash"]
        if not isinstance(salt, bytes) or not isinstance(expected, bytes):
            raise TypeError("Stored local authentication data is invalid.")

        supplied = _scrypt_password(old_password, salt)
        if not hmac.compare_digest(supplied, expected):
            raise LocalAuthenticationError("Current password is incorrect.")

        # Create new credentials
        new_salt = secrets.token_bytes(16)
        new_hash = _scrypt_password(new_password, new_salt)

        # Update in database
        await self._memory.reset_local_password(
            self._user_id,
            password_salt=new_salt,
            password_hash=new_hash,
        )

        # Create new session
        return await self._create_session()

    async def _create_session(self) -> MiniAppSession:
        bearer_token = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + timedelta(
            seconds=self._session_ttl_seconds
        )
        expires_at_text = expires_at.isoformat(timespec="microseconds")
        record = await self._memory.create_local_mini_app_session(
            self._user_id,
            token_hash=hashlib.sha256(bearer_token.encode("ascii")).hexdigest(),
            session_expires_at=expires_at_text,
        )
        return MiniAppSession(
            user_id=self._user_id,
            session_id=str(record["session_id"]),
            bearer_token=bearer_token,
            expires_at=str(record["expires_at"]),
        )


def _validate_local_password(password: str) -> None:
    if (
        not isinstance(password, str)
        or not LocalPasswordAuthService._PASSWORD_MIN_LENGTH
        <= len(password)
        <= LocalPasswordAuthService._PASSWORD_MAX_LENGTH
    ):
        raise ValueError("Password must contain 14 to 128 characters.")


def _scrypt_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=1 << 14,
        r=8,
        p=1,
        dklen=32,
        maxmem=64 * 1024 * 1024,
    )
