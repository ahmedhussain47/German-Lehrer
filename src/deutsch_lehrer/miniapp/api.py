"""FastAPI backend of the Mini App, on the same runtime (engine + database) as the bot."""

from __future__ import annotations

import html
import logging
import re
from datetime import date
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from deutsch_lehrer.audio import TTSUnavailable
from deutsch_lehrer.learning.content import CONNECTORS
from deutsch_lehrer.learning.lessons import (
    LessonConflict,
    LessonError,
    LessonService,
    ReviewService,
    profile,
    vocab_view,
)
from deutsch_lehrer.llm.budget import BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMError
from deutsch_lehrer.miniapp.security import (
    InitDataError,
    RateLimiter,
    TelegramUser,
    client_key,
    is_direct_loopback,
    verify_init_data,
)
from deutsch_lehrer.notify.schedule import local_today
from deutsch_lehrer.runtime import Runtime
from deutsch_lehrer.settings import AppSettings
from deutsch_lehrer.storage.db import utcnow
from deutsch_lehrer.storage.repo import STAGE_NAMES, TOPICS

logger = logging.getLogger(__name__)

AI_PATHS = re.compile(r"^/api/words/\d+/explain$")
EDITABLE_SETTINGS = {
    "daily_xp_goal", "hearts_enabled", "animations", "audio_on_flip", "daily_target",
    "interval_minutes", "start_time", "end_time", "level", "topics", "explanation_language",
    "focus", "paused", "review_reminders", "review_reminder_time",
}


class StartLesson(BaseModel):
    unit: str = Field(max_length=40)
    lesson: int = Field(ge=0, le=10000)


class AnswerBody(BaseModel):
    item_id: str = Field(max_length=40)
    answer: dict[str, Any] = Field(default_factory=dict)


class RateBody(BaseModel):
    vocab_id: int = Field(ge=1)
    rating: str = Field(max_length=10)


class UndoBody(BaseModel):
    token: str = Field(max_length=64)


def plain(text: str) -> str:
    """Telegram HTML -> plain text (the frontend never renders HTML from the server)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def create_app(rt: Runtime, settings: AppSettings) -> FastAPI:
    settings.check_api()
    app = FastAPI(title="Deutsch-Lehrer Mini App API", version="2", docs_url=None,
                  redoc_url=None, openapi_url=None)
    lessons = LessonService(rt.repo, rt.engine, rt.services)
    reviews = ReviewService(rt.repo, rt.engine)
    limiter = RateLimiter(settings.api_rate_limit_per_minute)
    ai_limiter = RateLimiter(settings.api_ai_rate_limit_per_minute)
    auth_failures = RateLimiter(30)
    bot_token = settings.telegram_bot_token.get_secret_value()
    app.state.rt = rt

    if settings.miniapp_origin:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=[settings.miniapp_origin],
            allow_credentials=False,
            allow_methods=["GET", "POST", "PATCH"],
            allow_headers=["Authorization", "Content-Type"],
            max_age=600,
        )

    @app.middleware("http")
    async def guard(request: Request, call_next: Any) -> Response:
        path = request.url.path
        if request.method == "OPTIONS" or path == "/api/health":
            return await call_next(request)
        headers = {k.lower(): v for k, v in request.headers.items()}
        key = client_key(request.client.host if request.client else None, headers)
        wait = limiter.check(key)
        if wait is None and AI_PATHS.match(path):
            wait = ai_limiter.check(key)
        if wait is not None:
            return JSONResponse({"detail": "Too many requests"}, status_code=429,
                                headers={"Retry-After": str(int(wait))})
        try:
            request.state.user = authenticate(request, headers)
        except InitDataError as exc:
            if auth_failures.check(key) is not None:
                return JSONResponse({"detail": "Too many requests"}, status_code=429,
                                    headers={"Retry-After": "60"})
            logger.info("Rejected Mini App request: %s", exc)
            return JSONResponse({"detail": str(exc)}, status_code=401)
        response = await call_next(request)
        response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def authenticate(request: Request, headers: dict[str, str]) -> TelegramUser:
        scheme, _, value = headers.get("authorization", "").partition(" ")
        scheme = scheme.lower()
        if scheme == "dev":
            if not settings.miniapp_dev_mode:
                msg = "dev mode is off"
                raise InitDataError(msg)
            if not is_direct_loopback(request.client.host if request.client else None,
                                      headers.get("host"), headers):
                msg = "dev mode only accepts direct requests from this machine"
                raise InitDataError(msg)
            return TelegramUser(settings.telegram_allowed_user_id, "Dev", "de", 0, dev=True)
        if scheme != "tma":
            msg = "missing Telegram initData"
            raise InitDataError(msg)
        return verify_init_data(
            value.strip(), bot_token=bot_token,
            allowed_user_id=settings.telegram_allowed_user_id,
            max_age=settings.miniapp_init_data_max_age_seconds,
        )

    def today() -> date:
        return local_today(utcnow(), rt.repo.settings())

    def ai_available() -> bool:
        return bool(rt.llm.providers) and rt.llm_available("correction")

    def settings_view() -> dict[str, Any]:
        data = rt.repo.settings().model_dump()
        return {k: v for k, v in data.items() if k in EDITABLE_SETTINGS | {"timezone"}}

    # ---- endpoints ---------------------------------------------------------------------
    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/bootstrap")
    async def bootstrap(request: Request) -> dict[str, Any]:
        user: TelegramUser = request.state.user
        d = today()
        return {
            "user": {"first_name": user.first_name, "dev": user.dev},
            "settings": settings_view(),
            "topics": list(TOPICS),
            "xp": {"today": rt.repo.xp_on(d), "goal": rt.repo.settings().daily_xp_goal},
            "streak": rt.repo.streak_info(d),
            "due": reviews.queue(limit=50)["due_count"],
            "ai_available": ai_available(),
            "stage_names": STAGE_NAMES,
        }

    @app.get("/api/path")
    async def path() -> dict[str, Any]:
        return {"units": lessons.path()}

    @app.post("/api/lessons")
    async def start_lesson(body: StartLesson) -> dict[str, Any]:
        try:
            return lessons.start(body.unit, body.lesson, today(), allow_llm=ai_available())
        except LessonError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/lessons/{run_id}")
    async def lesson_state(run_id: str) -> dict[str, Any]:
        try:
            return lessons.state(run_id[:40])
        except LessonError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/lessons/{run_id}/answer")
    async def answer(run_id: str, body: AnswerBody, request: Request) -> Any:
        run = rt.repo.lesson_run(run_id[:40])
        if run and run["queue"] and run["queue"][0]["type"] == "sentence":
            headers = {k.lower(): v for k, v in request.headers.items()}
            wait = ai_limiter.check(client_key(request.client.host if request.client else None,
                                               headers))
            if wait is not None:
                return JSONResponse({"detail": "Too many AI requests"}, status_code=429,
                                    headers={"Retry-After": str(int(wait))})
        try:
            return await lessons.answer(run_id[:40], body.item_id, body.answer, today())
        except LessonConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except LessonError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/api/review")
    async def review_queue() -> dict[str, Any]:
        return reviews.queue()

    @app.post("/api/review/rate")
    async def rate(body: RateBody) -> dict[str, Any]:
        try:
            return reviews.rate(body.vocab_id, body.rating, today())
        except LessonError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/api/review/undo")
    async def undo(body: UndoBody) -> dict[str, Any]:
        vocab_id = reviews.undo(body.token)
        if vocab_id is None:
            raise HTTPException(410, "too late to undo")
        return {"vocab_id": vocab_id}

    @app.get("/api/words")
    async def words(q: str = "", saved: bool = False) -> dict[str, Any]:
        rows = rt.repo.word_list(q[:60], saved_only=saved)
        return {"words": [{**vocab_view(r["vocab"]), "stage": r["stage"],
                           "stage_name": STAGE_NAMES[r["stage"]], "saved": r["saved"],
                           "due": r["due"]} for r in rows]}

    @app.post("/api/words/{vocab_id}/save")
    async def save_word(vocab_id: int) -> dict[str, Any]:
        if rt.repo.vocab(vocab_id) is None:
            raise HTTPException(404, "unknown word")
        return {"saved": rt.repo.toggle_saved(vocab_id)}

    @app.get("/api/words/{vocab_id}/explain")
    async def explain(vocab_id: int) -> dict[str, Any]:
        v = rt.repo.vocab(vocab_id)
        if v is None:
            raise HTTPException(404, "unknown word")
        try:
            text, source = await rt.services.explain(v)
        except (BudgetExhausted, LLMError) as exc:
            logger.info("Explanation unavailable: %s", exc)
            from deutsch_lehrer.tutor.services import offline_details

            return {"text": plain(offline_details(v)), "source": "offline"}
        return {"text": plain(text), "source": source}

    async def audio_file(text: str) -> FileResponse:
        try:
            path = await rt.pronouncer.audio(text)
        except TTSUnavailable as exc:
            raise HTTPException(503, "audio unavailable") from exc
        return FileResponse(path, media_type="audio/mpeg",
                            headers={"Cache-Control": "private, max-age=604800"})

    @app.get("/api/audio/vocab/{vocab_id}")
    async def vocab_audio(vocab_id: int) -> FileResponse:
        v = rt.repo.vocab(vocab_id)
        if v is None:
            raise HTTPException(404, "unknown word")
        return await audio_file(v.headword)

    @app.get("/api/audio/example/{vocab_id}")
    async def example_audio(vocab_id: int) -> FileResponse:
        v = rt.repo.vocab(vocab_id)
        if v is None:
            raise HTTPException(404, "unknown word")
        return await audio_file(v.example)

    @app.get("/api/audio/connector/{index}")
    async def connector_audio(index: int) -> FileResponse:
        if not 0 <= index < len(CONNECTORS):
            raise HTTPException(404, "unknown connector")
        return await audio_file(CONNECTORS[index].example)

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return settings_view()

    @app.patch("/api/settings")
    async def patch_settings(body: dict[str, Any]) -> dict[str, Any]:
        unknown = set(body) - EDITABLE_SETTINGS
        if unknown or not body:
            raise HTTPException(400, f"not editable: {sorted(unknown)}")
        try:
            from deutsch_lehrer.storage.repo import UserSettings

            merged = UserSettings.model_validate({**rt.repo.settings().model_dump(), **body})
            if merged.start >= merged.end:
                msg = "start time must be before end time"
                raise ValueError(msg)
            for key in body:
                rt.repo.update_setting(key, getattr(merged, key))
        except (KeyError, ValueError) as exc:
            raise HTTPException(400, str(exc).splitlines()[0][:200]) from exc
        return settings_view()

    @app.get("/api/profile")
    async def get_profile() -> dict[str, Any]:
        return profile(rt.repo, today(), ai_remaining=rt.budget.remaining("correction"))

    return app
