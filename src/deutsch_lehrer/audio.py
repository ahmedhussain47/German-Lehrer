"""Free German text-to-speech with a per-text file cache.

edge-tts (Microsoft Edge read-aloud voices, no key) is tried first, then gTTS (Google
Translate voice, no key). Both are free, light, and work on a small Linux VM (x86/ARM).
Neither is an official API, so failures are expected occasionally and reported clearly.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path

logger = logging.getLogger(__name__)
VOICE = "de-DE-KatjaNeural"


class TTSUnavailable(RuntimeError):
    pass


class Pronouncer:
    def __init__(self, cache_dir: Path, enabled: bool = True, timeout: float = 25.0) -> None:
        self.cache_dir = Path(cache_dir)
        self.enabled = enabled
        self.timeout = timeout

    def path_for(self, text: str) -> Path:
        digest = hashlib.sha256(f"{VOICE}|{text}".encode()).hexdigest()[:24]
        return self.cache_dir / f"{digest}.mp3"

    async def audio(self, text: str) -> Path:
        if not self.enabled:
            raise TTSUnavailable("Aussprache ist deaktiviert (TTS_ENABLED=false).")
        path = self.path_for(text)
        if path.is_file() and path.stat().st_size > 500:
            return path
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        errors: list[str] = []
        for name, engine in (("edge-tts", self._edge), ("gTTS", self._gtts)):
            try:
                await asyncio.wait_for(engine(text, tmp), timeout=self.timeout)
                if tmp.is_file() and tmp.stat().st_size > 500:
                    tmp.replace(path)
                    return path
                errors.append(f"{name}: empty audio")
            except Exception as exc:  # noqa: BLE001 - any engine failure falls through
                errors.append(f"{name}: {type(exc).__name__}")
        tmp.unlink(missing_ok=True)
        logger.warning("TTS failed: %s", "; ".join(errors))
        raise TTSUnavailable("Die Aussprache-Dienste sind gerade nicht erreichbar.")

    async def _edge(self, text: str, target: Path) -> None:
        import edge_tts

        await edge_tts.Communicate(text, VOICE, rate="-10%").save(str(target))

    async def _gtts(self, text: str, target: Path) -> None:
        from gtts import gTTS

        def run() -> None:
            gTTS(text=text, lang="de").save(str(target))

        await asyncio.to_thread(run)
