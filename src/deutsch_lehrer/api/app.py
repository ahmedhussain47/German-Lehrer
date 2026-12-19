"""Authenticated FastAPI application factory."""

import ipaddress
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from deutsch_lehrer.agent.orchestrator import RunStatus, TutorOrchestrator
from deutsch_lehrer.api.auth import (
    LocalAuthenticationAlreadyConfiguredError,
    LocalAuthenticationError,
    LocalAuthenticationLockedError,
    LocalPasswordAuthService,
    MiniAppAuthService,
    TelegramInitDataError,
)
from deutsch_lehrer.api.contracts import (
    ActivityResponse,
    AgentAction,
    AnswerRequest,
    CategoryRequest,
    ChatHistoryMessage,
    ChatHistoryResponse,
    ChatRequest,
    ChatResponse,
    DailyGoalRequest,
    DailyGoalResponse,
    EvaluationResponse,
    ExerciseCard,
    InitDataRequest,
    LearnerProfileResponse,
    LocalAuthStatusResponse,
    LocalPasswordRequest,
    LocalPasswordResetRequest,
    ProgressResponse,
    RatingRequest,
    RevealedExercise,
    RevisionRequest,
    SessionResponse,
)
from deutsch_lehrer.config import DevelopmentSettings, MiniAppSettings, TelegramSettings
from deutsch_lehrer.learning.models import LearningMode
from deutsch_lehrer.learning.service import (
    ActivityConflict,
    EvaluationFailed,
    EvaluationInProgress,
    LearningService,
)
from deutsch_lehrer.llm.models import MessageRole
from deutsch_lehrer.memory.sqlite_memory import InitDataReplayError, SQLiteMemory

logger = logging.getLogger(__name__)
_bearer = HTTPBearer(auto_error=False)
_LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}


def _require_loopback_request(request: Request) -> None:
    client = request.client
    try:
        client_is_loopback = (
            client is not None and ipaddress.ip_address(client.host).is_loopback
        )
    except ValueError:
        client_is_loopback = False
    if not client_is_loopback or (request.url.hostname or "").casefold() not in _LOOPBACK_NAMES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Local authentication is only available on this device.",
        )

    if any(
        header in request.headers
        for header in (
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
            "cf-connecting-ip",
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forwarded requests cannot use local authentication.",
        )

    origin = request.headers.get("origin")
    if origin is not None:
        try:
            parsed_origin = urlsplit(origin)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Local authentication origin is invalid.",
            ) from exc
        if (
            parsed_origin.scheme not in {"http", "https"}
            or (parsed_origin.hostname or "").casefold() not in _LOOPBACK_NAMES
            or parsed_origin.username is not None
            or parsed_origin.password is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Local authentication is only available on this device.",
            )


def create_app(
    *,
    telegram_settings: TelegramSettings,
    mini_app_settings: MiniAppSettings,
    memory: SQLiteMemory,
    tutor: TutorOrchestrator,
    learning_service: LearningService | None = None,
    frontend_dist: str | Path | None = None,
    dev_settings: DevelopmentSettings | None = None,
) -> FastAPI:
    auth = MiniAppAuthService(
        memory,
        bot_token=telegram_settings.token,
        allowed_user_id=telegram_settings.allowed_user_id,
        settings=mini_app_settings,
    )
    local_auth = LocalPasswordAuthService(
        memory,
        user_id=str(telegram_settings.allowed_user_id),
        session_ttl_seconds=mini_app_settings.session_ttl_seconds,
    )
    learning = learning_service or LearningService(memory, tutor)

    # Development settings with LOCAL_AUTH_BYPASS
    if dev_settings is None:
        dev_settings = DevelopmentSettings()

    app = FastAPI(title="Deutsch-Lehrer API", version="1")
    app.state.memory = memory
    app.state.tutor = tutor
    app.state.auth = auth
    app.state.local_auth = local_auth
    app.state.learning = learning
    app.state.dev_settings = dev_settings
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(mini_app_settings.allowed_origins),
        allow_credentials=False,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

    async def current_user(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
        request: Request,
    ) -> str:
        # LOCAL_AUTH_BYPASS: Development-only feature for local testing
        # Automatically allow requests from localhost without authentication
        if dev_settings.local_auth_bypass:
            client = request.client
            try:
                client_is_loopback = (
                    client is not None and ipaddress.ip_address(client.host).is_loopback
                )
            except ValueError:
                client_is_loopback = False

            # Only allow bypass from localhost/127.0.0.1
            if client_is_loopback and (request.url.hostname or "").casefold() in _LOOPBACK_NAMES:
                # Return the configured user_id for local development
                logger.info("LOCAL_AUTH_BYPASS active: allowing request from localhost without authentication")
                return str(telegram_settings.allowed_user_id)

        # Normal authentication path
        if credentials is None or credentials.scheme.casefold() != "bearer":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
                headers={"WWW-Authenticate": "Bearer"},
            )
        session = await auth.get_session(credentials.credentials)
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session is invalid or expired",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return str(session["user_id"])

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/auth/session", response_model=SessionResponse)
    async def create_session(body: InitDataRequest) -> SessionResponse:
        try:
            session = await auth.create_session(body.init_data)
        except InitDataReplayError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Telegram authentication data has already been used",
            ) from exc
        except TelegramInitDataError as exc:
            logger.info("mini_app_auth_rejected (%s)", type(exc).__name__)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Telegram authentication failed",
            ) from exc
        return SessionResponse(
            access_token=session.bearer_token,
            user_id=session.user_id,
            expires_at=session.expires_at,
        )

    @app.get(
        "/v1/auth/local/status", response_model=LocalAuthStatusResponse
    )
    async def local_auth_status(request: Request) -> LocalAuthStatusResponse:
        _require_loopback_request(request)
        return LocalAuthStatusResponse(
            setup_required=await local_auth.setup_required()
        )

    @app.post(
        "/v1/auth/local/setup",
        response_model=SessionResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def setup_local_password(
        body: LocalPasswordRequest, request: Request
    ) -> SessionResponse:
        _require_loopback_request(request)
        try:
            session = await local_auth.setup(body.password)
        except LocalAuthenticationAlreadyConfiguredError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Local password setup has already been completed.",
            ) from exc
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=str(exc),
            ) from exc
        return SessionResponse(
            access_token=session.bearer_token,
            user_id=session.user_id,
            expires_at=session.expires_at,
        )

    @app.post("/v1/auth/local/session", response_model=SessionResponse)
    async def create_local_session(
        body: LocalPasswordRequest, request: Request
    ) -> SessionResponse:
        _require_loopback_request(request)
        try:
            session = await local_auth.login(body.password)
        except LocalAuthenticationLockedError as exc:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=str(exc),
                headers={"Retry-After": str(LocalPasswordAuthService._LOCK_SECONDS)},
            ) from exc
        except LocalAuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        return SessionResponse(
            access_token=session.bearer_token,
            user_id=session.user_id,
            expires_at=session.expires_at,
        )

    @app.post("/v1/auth/local/reset", response_model=SessionResponse)
    async def reset_local_password(
        body: LocalPasswordResetRequest, request: Request
    ) -> SessionResponse:
        _require_loopback_request(request)
        try:
            session = await local_auth.reset(body.old_password, body.new_password)
        except LocalAuthenticationError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
                headers={"WWW-Authenticate": "Bearer"},
            ) from exc
        return SessionResponse(
            access_token=session.bearer_token,
            user_id=session.user_id,
            expires_at=session.expires_at,
        )

    @app.delete("/v1/auth/session", status_code=status.HTTP_204_NO_CONTENT)
    async def revoke_session(
        user_id: Annotated[str, Depends(current_user)],
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    ) -> Response:
        del user_id
        if credentials is not None:
            await auth.revoke_session(credentials.credentials)
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    @app.get("/v1/me", response_model=LearnerProfileResponse)
    async def get_profile(
        user_id: Annotated[str, Depends(current_user)],
    ) -> LearnerProfileResponse:
        profile = await memory.get_profile(user_id)
        return LearnerProfileResponse(user_id=user_id, **profile)

    @app.get("/v1/progress", response_model=ProgressResponse)
    async def get_progress(
        user_id: Annotated[str, Depends(current_user)],
    ) -> ProgressResponse:
        stats = await memory.get_learning_statistics(user_id)
        return ProgressResponse(**stats)

    @app.put("/v1/me/daily-goal", response_model=DailyGoalResponse)
    async def set_daily_goal(
        body: DailyGoalRequest,
        user_id: Annotated[str, Depends(current_user)],
    ) -> DailyGoalResponse:
        await memory.set_preference(
            user_id, "daily_goal_exercises", body.daily_goal_exercises
        )
        return DailyGoalResponse(daily_goal_exercises=body.daily_goal_exercises)

    @app.get("/v1/activity", response_model=ActivityResponse)
    async def get_activity(
        user_id: Annotated[str, Depends(current_user)],
    ) -> ActivityResponse:
        activity = await learning.get_activity(user_id)
        if activity is None:
            return ActivityResponse(
                action=AgentAction.CONVERSATION,
                message="There is no active exercise.",
            )
        exercise = await memory.get_exercise(user_id, str(activity["exercise_id"]))
        if exercise is None:
            raise HTTPException(status_code=404, detail="Exercise not found")
        base = _exercise_card(exercise)
        revealed = None
        evaluation = None
        if (
            activity["mode"] == LearningMode.FLASHCARD_REVEAL.value
            and activity["state"] == "revealed"
        ):
            revealed = _revealed_exercise(exercise)
        if activity["state"] == "evaluated":
            saved_evaluation = activity.get("evaluation_result")
            if isinstance(saved_evaluation, dict):
                evaluation = EvaluationResponse(
                    action=AgentAction.EXERCISE,
                    event_id=str(saved_evaluation["event_id"]),
                    learner_answer=str(saved_evaluation["learner_answer"]),
                    correction=str(saved_evaluation["correction"]),
                    score=float(saved_evaluation["score"]),
                    message=str(saved_evaluation["message"]),
                    revision=int(activity["revision"]),
                    state=str(activity["state"]),
                    follow_up=_optional_card(saved_evaluation.get("follow_up")),
                )
        return ActivityResponse(
            action=AgentAction.EXERCISE,
            message="Active learning activity.",
            activity_id=str(activity["session_id"]),
            presentation_id=str(activity["presentation_id"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            mode=LearningMode(str(activity["mode"])),
            exercise=base,
            revealed_exercise=revealed,
            evaluation=evaluation,
        )

    @app.post("/v1/activity/next", response_model=ActivityResponse)
    async def next_activity(
        body: CategoryRequest, user_id: Annotated[str, Depends(current_user)]
    ) -> ActivityResponse:
        active = await learning.get_activity(user_id)
        if active is not None and active["state"] in {
            "awaiting_answer",
            "awaiting_reveal",
            "evaluating",
        }:
            raise HTTPException(
                status_code=409,
                detail="Finish or reveal the current activity before starting another",
            )
        decision = await learning.select_lesson(
            user_id,
            category=body.category,
            force_agent=body.force_agent,
        )
        if decision.action != "exercise" or decision.exercise is None:
            action = (
                AgentAction.CONVERSATION
                if decision.action == "conversation"
                else AgentAction.TECHNICAL_FAILURE
            )
            return ActivityResponse(
                action=action,
                message=decision.message,
                run_status=(
                    decision.run_result.status.value
                    if decision.run_result is not None
                    else None
                ),
            )
        try:
            activity = await learning.start_activity(
                user_id, str(decision.exercise["id"]), body.mode
            )
        except ActivityConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return ActivityResponse(
            action=AgentAction.EXERCISE,
            message="A personalized exercise is ready.",
            activity_id=str(activity["session_id"]),
            presentation_id=str(activity["presentation_id"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            mode=LearningMode(str(activity["mode"])),
            exercise=_exercise_card(decision.exercise),
        )

    @app.post("/v1/reviews/next", response_model=ActivityResponse)
    async def next_review(
        user_id: Annotated[str, Depends(current_user)],
    ) -> ActivityResponse:
        active = await learning.get_activity(user_id)
        if active is not None and active["state"] in {
            "awaiting_answer",
            "awaiting_reveal",
            "evaluating",
        }:
            raise HTTPException(
                status_code=409,
                detail="Finish the current activity before starting a review",
            )
        due_reviews = await memory.get_due_reviews(user_id, limit=1)
        if not due_reviews:
            return ActivityResponse(
                action=AgentAction.CONVERSATION,
                message="There are no reviews due right now.",
            )
        exercise_id = due_reviews[0].get("id")
        if not isinstance(exercise_id, str) or not exercise_id:
            raise HTTPException(status_code=500, detail="Due review data is invalid")
        exercise = await memory.get_exercise(user_id, exercise_id)
        if exercise is None:
            raise HTTPException(status_code=404, detail="Review exercise not found")
        try:
            activity = await learning.start_activity(
                user_id, exercise_id, LearningMode.FLASHCARD_REVEAL
            )
        except ActivityConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return ActivityResponse(
            action=AgentAction.EXERCISE,
            message="A due review is ready.",
            activity_id=str(activity["session_id"]),
            presentation_id=str(activity["presentation_id"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            mode=LearningMode(str(activity["mode"])),
            exercise=_exercise_card(exercise),
        )

    @app.post("/v1/activity/{session_id}/reveal", response_model=ActivityResponse)
    async def reveal(
        session_id: str,
        body: RevisionRequest,
        user_id: Annotated[str, Depends(current_user)],
    ) -> ActivityResponse:
        try:
            activity, exercise = await learning.reveal_flashcard(
                user_id, session_id, body.revision
            )
        except ActivityConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return ActivityResponse(
            action=AgentAction.EXERCISE,
            message="Answer revealed.",
            activity_id=str(activity["session_id"]),
            presentation_id=str(activity["presentation_id"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            mode=LearningMode(str(activity["mode"])),
            exercise=_exercise_card(exercise),
            revealed_exercise=_revealed_exercise(exercise),
        )

    @app.post("/v1/activity/{session_id}/answer", response_model=EvaluationResponse)
    async def answer(
        session_id: str,
        body: AnswerRequest,
        user_id: Annotated[str, Depends(current_user)],
    ) -> EvaluationResponse:
        try:
            activity, result, follow_up = await learning.submit_answer(
                user_id,
                session_id,
                expected_revision=body.revision,
                learner_answer=body.answer,
            )
        except EvaluationInProgress as exc:
            raise HTTPException(
                status_code=409, detail="Answer is being evaluated"
            ) from exc
        except ActivityConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except EvaluationFailed as exc:
            logger.warning(
                "mini_app_evaluation_failed (%s)",
                exc.run_result.status.value,
            )
            raise HTTPException(
                status_code=502,
                detail="The answer could not be evaluated; it remains available to retry.",
            ) from exc
        return EvaluationResponse(
            action=AgentAction.EXERCISE,
            message=str(result["message"]),
            event_id=str(result["event_id"]),
            learner_answer=str(result["learner_answer"]),
            correction=str(result["correction"]),
            score=float(result["score"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            follow_up=_exercise_card(follow_up) if follow_up is not None else None,
        )

    @app.post("/v1/activity/{session_id}/rating", response_model=ActivityResponse)
    async def rate(
        session_id: str,
        body: RatingRequest,
        user_id: Annotated[str, Depends(current_user)],
    ) -> ActivityResponse:
        try:
            activity = await learning.record_rating(
                user_id,
                session_id,
                expected_revision=body.revision,
                rating=body.rating,
            )
        except ActivityConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        exercise = await memory.get_exercise(user_id, str(activity["exercise_id"]))
        if exercise is None:
            raise HTTPException(status_code=404, detail="Exercise not found")
        return ActivityResponse(
            action=AgentAction.EXERCISE,
            message="Review rating saved.",
            activity_id=str(activity["session_id"]),
            presentation_id=str(activity["presentation_id"]),
            revision=int(activity["revision"]),
            state=str(activity["state"]),
            mode=LearningMode(str(activity["mode"])),
            exercise=_exercise_card(exercise),
            revealed_exercise=(
                _revealed_exercise(exercise)
                if activity["mode"] == LearningMode.FLASHCARD_REVEAL.value
                else None
            ),
        )

    @app.post("/v1/chat", response_model=ChatResponse)
    async def chat(
        body: ChatRequest, user_id: Annotated[str, Depends(current_user)]
    ) -> ChatResponse:
        result = await learning.chat(user_id, body.message)
        completed = result.status is RunStatus.COMPLETED
        return ChatResponse(
            action=(
                AgentAction.CONVERSATION if completed else AgentAction.TECHNICAL_FAILURE
            ),
            message=(
                result.answer
                if completed
                else "The tutor could not complete this request. Please try again."
            ),
            run_status=result.status.value,
        )

    @app.get("/v1/chat/history", response_model=ChatHistoryResponse)
    async def chat_history(
        user_id: Annotated[str, Depends(current_user)],
    ) -> ChatHistoryResponse:
        snapshot = await memory.load_context(user_id, max_messages=50)
        messages = [
            ChatHistoryMessage(role=message.role.value, content=message.content)
            for message in snapshot.recent_messages
            if message.role in {MessageRole.USER, MessageRole.ASSISTANT}
            and message.content.strip()
        ]
        return ChatHistoryResponse(messages=messages)

    static_dir = (
        Path(frontend_dist)
        if frontend_dist is not None
        else Path(__file__).with_name("static")
    )
    if (static_dir / "index.html").is_file():
        app.mount(
            "/",
            StaticFiles(directory=str(static_dir), html=True),
            name="mini-app-frontend",
        )
    return app


def _exercise_card(exercise: Mapping[str, object]) -> ExerciseCard:
    return ExerciseCard(
        id=str(exercise.get("id", exercise.get("exercise_id", ""))),
        category=str(exercise["category"]),
        exercise_type=str(exercise["exercise_type"]),
        cefr_level=str(exercise["cefr_level"]),
        topic=str(exercise["topic"]),
        question=str(exercise["question"]),
        multiple_choice_options=_string_list(exercise.get("multiple_choice_options")),
        tags=_string_list(exercise.get("tags")),
        sentence_builder_tokens=_string_list(exercise.get("sentence_builder_tokens")),
    )


def _revealed_exercise(exercise: Mapping[str, object]) -> RevealedExercise:
    return RevealedExercise(
        **_exercise_card(exercise).model_dump(),
        correct_answer=str(exercise["correct_answer"]),
        accepted_answers=_string_list(exercise.get("accepted_answers")),
        english_translation=(
            str(exercise["english_translation"])
            if exercise.get("english_translation") is not None
            else None
        ),
        german_example_sentence=str(exercise["german_example_sentence"]),
        english_example_translation=str(exercise["english_example_translation"]),
        explanation=str(exercise["explanation"]),
        article=(
            str(exercise["article"]) if exercise.get("article") is not None else None
        ),
        plural=str(exercise["plural"]) if exercise.get("plural") is not None else None,
        grammatical_details=_string_list(exercise.get("grammatical_details")),
        synonyms=_string_list(exercise.get("synonyms")),
        collocations=_string_list(exercise.get("collocations")),
        pronunciation=(
            str(exercise["pronunciation"])
            if exercise.get("pronunciation") is not None
            else None
        ),
    )


def _optional_card(value: object) -> ExerciseCard | None:
    return _exercise_card(value) if isinstance(value, Mapping) else None


def _string_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, str)]
