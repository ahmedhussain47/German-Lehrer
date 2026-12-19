"""Exclusive per-bot process lock, so only one process polls a bot on this machine."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import IO


class AlreadyRunningError(RuntimeError):
    """Another process already owns this bot."""


class InstanceLock:
    def __init__(self, directory: Path, bot_token: str) -> None:
        # Name the lock after the bot id (public part of the token), hashed anyway.
        bot_id = bot_token.split(":", 1)[0]
        digest = hashlib.sha256(bot_id.encode()).hexdigest()[:12]
        self.path = Path(directory) / f"bot-{digest}.lock"
        self._handle: IO[str] | None = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+", encoding="utf-8")  # noqa: SIM115
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            msg = (
                "Another Deutsch-Lehrer process is already polling this bot "
                f"(lock {self.path.name}). Stop it first."
            )
            raise AlreadyRunningError(msg) from exc
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self._handle.seek(0)
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._handle.fileno(), fcntl.LOCK_UN)
        finally:
            self._handle.close()
            self._handle = None

    def __enter__(self) -> InstanceLock:  # noqa: PYI034
        self.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()
