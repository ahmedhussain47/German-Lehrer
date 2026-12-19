import asyncio
import hashlib
import hmac
import json
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest

from deutsch_lehrer.agent.orchestrator import TutorOrchestrator
from deutsch_lehrer.api.app import create_app
from deutsch_lehrer.api.auth import (
    TelegramInitDataError,
    verify_telegram_init_data,
)
from deutsch_lehrer.config import MiniAppSettings, TelegramSettings
from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
    LearningMode,
    ReviewRating,
)
from deutsch_lehrer.learning.service import LearningService
from deutsch_lehrer.llm.models import (
    LLMResponse,
    Message,
    MessageRole,
    TokenUsage,
    ToolCall,
)
from deutsch_lehrer.llm.provider import MockLLMProvider
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry

USER_ID = 145678
BOT_TOKEN = "123456:test-token"
NOW = int(time.time())
API_SETTINGS = MiniAppSettings(300, 30, 3600, ("http://localhost:5173",))


def signed_init_data(
    *,
    user_id: int = USER_ID,
    auth_date: int = NOW,
    include_duplicate: bool = False,
) -> str:
    values = {
        "auth_date": str(auth_date),
        "query_id": "AAEAA_test-query",
        "user": json.dumps(
            {"id": user_id, "first_name": "Learner"},
            ensure_ascii=False,
            separators=(",", ":"),
        ),
    }
    data_check_string = "\n".join(
        f"{key}={value}" for key, value in sorted(values.items())
    )
    secret_key = hmac.new(
        b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256
    ).digest()
    values["hash"] = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    if include_duplicate:
        return f"{urlencode(values)}&auth_date={auth_date}"
    return urlencode(values)


def make_exercise() -> Flashcard:
    return Flashcard(
        category=Category.VOCABULARY,
        exercise_type=ExerciseType.GERMAN_TO_ENGLISH,
        cefr_level=CEFRLevel.B2,
        topic="Umwelt und Nachhaltigkeit",
        question="Übersetze „umweltfreundlich“ ins Englische.",
        correct_answer="environmentally friendly",
        accepted_answers=("eco-friendly",),
        english_translation="environmentally friendly",
        german_example_sentence="Er fährt ein umweltfreundliches Auto.",
        english_example_translation="He drives an environmentally friendly car.",
        explanation="Umweltfreundlich describes something that protects the environment.",
        content_source="test",
    )


def build_app(
    tmp_path: Path,
    provider: MockLLMProvider | None = None,
    frontend_dist: Path | None = None,
) -> tuple[SQLiteMemory, object]:
    memory = SQLiteMemory(tmp_path / "mini-app.sqlite3")
    tools = ToolRegistry()
    register_learning_tools(tools, memory, str(USER_ID))
    tutor = TutorOrchestrator(provider or MockLLMProvider([]), tools, memory)
    app = create_app(
        telegram_settings=TelegramSettings(BOT_TOKEN, USER_ID),
        mini_app_settings=API_SETTINGS,
        memory=memory,
        tutor=tutor,
        learning_service=LearningService(memory, tutor),
        frontend_dist=frontend_dist,
    )
    return memory, app


async def authenticate(client: httpx.AsyncClient) -> str:
    response = await client.post(
        "/v1/auth/session", json={"init_data": signed_init_data()}
    )
    assert response.status_code == 200
    return response.json()["access_token"]


@pytest.mark.parametrize(
    ("init_data", "now", "message"),
    [
        (signed_init_data(auth_date=NOW - 301), NOW, "expired"),
        (signed_init_data(auth_date=NOW + 31), NOW, "future"),
        (signed_init_data(user_id=USER_ID + 1), NOW, "authorized"),
        (signed_init_data(include_duplicate=True), NOW, "duplicate"),
    ],
)
def test_telegram_init_data_rejects_expired_future_unauthorized_and_duplicate_fields(
    init_data: str, now: int, message: str
) -> None:
    with pytest.raises(TelegramInitDataError, match=message):
        verify_telegram_init_data(
            init_data,
            bot_token=BOT_TOKEN,
            allowed_user_id=USER_ID,
            settings=API_SETTINGS,
            now=now,
        )


def test_telegram_init_data_rejects_tampered_signature() -> None:
    init_data = signed_init_data().replace("Learner", "Other")
    with pytest.raises(TelegramInitDataError, match="signature"):
        verify_telegram_init_data(
            init_data,
            bot_token=BOT_TOKEN,
            allowed_user_id=USER_ID,
            settings=API_SETTINGS,
            now=NOW,
        )


@pytest.mark.asyncio
async def test_auth_session_is_single_use_hashed_and_required_for_api(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/v1/me")).status_code == 401
        init_data = signed_init_data()
        response = await client.post("/v1/auth/session", json={"init_data": init_data})
        assert response.status_code == 200
        token = response.json()["access_token"]
        second = await client.post("/v1/auth/session", json={"init_data": init_data})
        assert second.status_code == 409
        profile = await client.get(
            "/v1/me", headers={"Authorization": f"Bearer {token}"}
        )
        assert profile.status_code == 200
        assert profile.json()["user_id"] == str(USER_ID)
        assert profile.json()["goals"] == []
        progress = await client.get(
            "/v1/progress", headers={"Authorization": f"Bearer {token}"}
        )
        assert progress.status_code == 200
        assert progress.json()["exercise_count"] == 0
        revoked = await client.delete(
            "/v1/auth/session", headers={"Authorization": f"Bearer {token}"}
        )
        assert revoked.status_code == 204
        assert (
            await client.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
        ).status_code == 401

    with sqlite3.connect(memory.database_path) as connection:
        stored = connection.execute(
            "SELECT token_hash FROM mini_app_sessions"
        ).fetchone()[0]
    assert stored == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert stored != token


@pytest.mark.asyncio
async def test_loopback_local_password_setup_login_and_telegram_auth_remain_independent(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
    password = "correct horse battery staple"
    async with httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1"
    ) as client:
        status_response = await client.get("/v1/auth/local/status")
        assert status_response.status_code == 200
        assert status_response.json() == {"setup_required": True}

        setup = await client.post(
            "/v1/auth/local/setup", json={"password": password}
        )
        assert setup.status_code == 201
        local_token = setup.json()["access_token"]
        profile = await client.get(
            "/v1/me", headers={"Authorization": f"Bearer {local_token}"}
        )
        assert profile.status_code == 200
        assert profile.json()["user_id"] == str(USER_ID)

        duplicate_setup = await client.post(
            "/v1/auth/local/setup", json={"password": password}
        )
        assert duplicate_setup.status_code == 409

        signed_out = await client.delete(
            "/v1/auth/session",
            headers={"Authorization": f"Bearer {local_token}"},
        )
        assert signed_out.status_code == 204
        assert (
            await client.get(
                "/v1/me", headers={"Authorization": f"Bearer {local_token}"}
            )
        ).status_code == 401

        wrong_password = await client.post(
            "/v1/auth/local/session", json={"password": "incorrect password!"}
        )
        assert wrong_password.status_code == 401
        login = await client.post(
            "/v1/auth/local/session", json={"password": password}
        )
        assert login.status_code == 200

        telegram = await client.post(
            "/v1/auth/session", json={"init_data": signed_init_data()}
        )
        assert telegram.status_code == 200
        assert telegram.json()["user_id"] == str(USER_ID)

    with sqlite3.connect(memory.database_path) as connection:
        salt, password_hash = connection.execute(
            "SELECT password_salt, password_hash FROM local_auth_credentials"
        ).fetchone()
        telegram_replay_count = connection.execute(
            "SELECT count(*) FROM telegram_init_data_replays"
        ).fetchone()[0]
        token_hashes = {
            row[0]
            for row in connection.execute(
                "SELECT token_hash FROM mini_app_sessions"
            ).fetchall()
        }
    assert salt != password.encode("utf-8")
    assert password_hash != password.encode("utf-8")
    assert telegram_replay_count == 1
    assert hashlib.sha256(login.json()["access_token"].encode()).hexdigest() in token_hashes


@pytest.mark.asyncio
async def test_local_auth_rejects_forwarded_requests_and_locks_repeated_failures(
    tmp_path: Path,
) -> None:
    _, app = build_app(tmp_path)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
    async with httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1"
    ) as client:
        forwarded = await client.get(
            "/v1/auth/local/status", headers={"X-Forwarded-For": "127.0.0.1"}
        )
        assert forwarded.status_code == 403

        setup = await client.post(
            "/v1/auth/local/setup",
            json={"password": "correct horse battery staple"},
        )
        assert setup.status_code == 201
        results = [
            await client.post(
                "/v1/auth/local/session",
                json={"password": "wrong password attempt"},
            )
            for _ in range(5)
        ]
        assert [response.status_code for response in results] == [
            401,
            401,
            401,
            401,
            429,
        ]
        locked_login = await client.post(
            "/v1/auth/local/session",
            json={"password": "correct horse battery staple"},
        )
        assert locked_login.status_code == 429
        assert locked_login.headers["Retry-After"] == "300"


@pytest.mark.asyncio
async def test_daily_goal_and_today_progress_use_persisted_learning_evidence(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    await memory.record_learning_event(
        str(USER_ID),
        event_id="today-event",
        exercise_id="saved-exercise",
        topic="Nebensätze",
        exercise={"question": "Complete the sentence."},
        learner_answer="Ich bleibe, obwohl es regnet.",
        correction="Correct.",
        evaluation_result={"score": 0.8},
        score=0.8,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        headers = {"Authorization": f"Bearer {token}"}
        goal = await client.put(
            "/v1/me/daily-goal",
            json={"daily_goal_exercises": 4},
            headers=headers,
        )
        profile = await client.get("/v1/me", headers=headers)
        progress = await client.get("/v1/progress", headers=headers)
        invalid_goal = await client.put(
            "/v1/me/daily-goal",
            json={"daily_goal_exercises": 51},
            headers=headers,
        )

    assert goal.status_code == 200
    assert goal.json()["daily_goal_exercises"] == 4
    assert profile.json()["preferences"]["daily_goal_exercises"] == 4
    assert progress.json()["today_exercise_count"] == 1
    assert invalid_goal.status_code == 422


@pytest.mark.asyncio
async def test_due_review_endpoint_returns_only_due_cards_and_reveals_details(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    exercise = make_exercise()
    await memory.save_exercise(str(USER_ID), exercise)
    await memory.record_learning_event(
        str(USER_ID),
        event_id="mini-app-review-event",
        topic=exercise.topic,
        exercise={"question": exercise.question},
        learner_answer="environment friendly",
        correction=exercise.correct_answer,
        evaluation_result={"correct": False},
        score=0.0,
        exercise_id=exercise.id,
    )
    await memory.schedule_review(str(USER_ID), exercise.id, ReviewRating.GOOD)
    with sqlite3.connect(memory.database_path) as connection:
        connection.execute(
            """
            UPDATE review_states SET due = ?
            WHERE user_id = ? AND exercise_pk = (
                SELECT exercise_pk FROM learning_exercises
                WHERE user_id = ? AND exercise_id = ?
            )
            """,
            ("2000-01-01T00:00:00+00:00", str(USER_ID), str(USER_ID), exercise.id),
        )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        headers = {"Authorization": f"Bearer {token}"}
        started = await client.post("/v1/reviews/next", headers=headers)
        activity = started.json()
        revealed = await client.post(
            f"/v1/activity/{activity['activity_id']}/reveal",
            json={"revision": activity["revision"]},
            headers=headers,
        )

    assert started.status_code == 200
    assert activity["mode"] == LearningMode.FLASHCARD_REVEAL.value
    assert "correct_answer" not in json.dumps(activity)
    assert revealed.status_code == 200
    assert (
        revealed.json()["revealed_exercise"]["correct_answer"]
        == "environmentally friendly"
    )


@pytest.mark.asyncio
async def test_due_review_endpoint_does_not_fall_back_to_new_agent_content(
    tmp_path: Path,
) -> None:
    _, app = build_app(tmp_path, MockLLMProvider([]))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        response = await client.post(
            "/v1/reviews/next",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert response.json()["action"] == "conversation"
    assert response.json()["activity_id"] is None
    assert "no reviews due" in response.json()["message"].lower()


@pytest.mark.asyncio
async def test_chat_history_returns_only_user_and_assistant_messages(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    await memory.append_messages(
        str(USER_ID),
        [
            Message(MessageRole.USER, "Warum steht das Verb am Ende?"),
            Message(MessageRole.ASSISTANT, "Weil es ein Nebensatz ist."),
            Message(MessageRole.TOOL, "private tool output"),
        ],
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        response = await client.get(
            "/v1/chat/history",
            headers={"Authorization": f"Bearer {token}"},
        )

    assert response.status_code == 200
    assert response.json()["messages"] == [
        {"role": "user", "content": "Warum steht das Verb am Ende?"},
        {"role": "assistant", "content": "Weil es ein Nebensatz ist."},
    ]


@pytest.mark.asyncio
async def test_fastapi_serves_built_frontend_from_injected_directory(
    tmp_path: Path,
) -> None:
    static_dir = tmp_path / "dist"
    static_dir.mkdir()
    (static_dir / "index.html").write_text(
        "<!doctype html><title>Lernwerk test</title>",
        encoding="utf-8",
    )
    _, app = build_app(tmp_path, frontend_dist=static_dir)
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/")

    assert response.status_code == 200
    assert "Lernwerk test" in response.text


@pytest.mark.asyncio
async def test_parallel_replay_requests_only_create_one_session(
    tmp_path: Path,
) -> None:
    _, app = build_app(tmp_path)
    transport = httpx.ASGITransport(app=app)
    init_data = signed_init_data()
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await asyncio.gather(
            client.post("/v1/auth/session", json={"init_data": init_data}),
            client.post("/v1/auth/session", json={"init_data": init_data}),
        )
    assert sorted(response.status_code for response in responses) == [200, 409]


@pytest.mark.asyncio
async def test_graded_exercise_does_not_expose_answer_before_attempt(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    await memory.save_exercise(str(USER_ID), make_exercise())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        response = await client.post(
            "/v1/activity/next",
            json={"mode": "graded_recall"},
            headers={"Authorization": f"Bearer {token}"},
        )
    assert response.status_code == 200
    data = response.json()
    assert data["exercise"]["question"].startswith("Übersetze")
    assert "correct_answer" not in json.dumps(data)
    assert "accepted_answers" not in json.dumps(data)
    assert "environmentally friendly" not in json.dumps(data)


@pytest.mark.asyncio
async def test_flashcard_reveal_is_explicit_and_stale_reveal_is_rejected(
    tmp_path: Path,
) -> None:
    memory, app = build_app(tmp_path)
    await memory.save_exercise(str(USER_ID), make_exercise())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        headers = {"Authorization": f"Bearer {token}"}
        started = await client.post(
            "/v1/activity/next",
            json={"mode": "flashcard_reveal"},
            headers=headers,
        )
        activity = started.json()
        assert started.status_code == 200
        assert "correct_answer" not in json.dumps(activity)
        revealed = await client.post(
            f"/v1/activity/{activity['activity_id']}/reveal",
            json={"revision": activity["revision"]},
            headers=headers,
        )
        assert revealed.status_code == 200
        assert (
            revealed.json()["revealed_exercise"]["correct_answer"]
            == "environmentally friendly"
        )
        rated = await client.post(
            f"/v1/activity/{activity['activity_id']}/rating",
            json={"revision": revealed.json()["revision"], "rating": "good"},
            headers=headers,
        )
        duplicate_rating = await client.post(
            f"/v1/activity/{activity['activity_id']}/rating",
            json={"revision": revealed.json()["revision"], "rating": "good"},
            headers=headers,
        )
        assert rated.status_code == 200
        assert duplicate_rating.status_code == 200
        assert duplicate_rating.json()["revision"] == rated.json()["revision"]
        stale = await client.post(
            f"/v1/activity/{activity['activity_id']}/reveal",
            json={"revision": activity["revision"]},
            headers=headers,
        )
        assert stale.status_code == 409
    with sqlite3.connect(memory.database_path) as connection:
        review_count = connection.execute(
            "SELECT COUNT(*) FROM flashcard_review_events"
        ).fetchone()[0]
    assert review_count == 1


@pytest.mark.asyncio
async def test_answer_evaluation_is_persisted_and_idempotent(
    tmp_path: Path,
) -> None:
    exercise = make_exercise()
    call = ToolCall(
        id="record-evaluation",
        name="record_evaluation",
        arguments_json=json.dumps(
            {
                "exercise_id": exercise.id,
                "attempt_id": str(uuid4()),
                "learner_answer": "Environment unfriendly",
                "correction": "The correct translation is environmentally friendly.",
                "assessment": "The adjective needs the adverb environmentally.",
                "score": 0.2,
                "mistakes": [],
            }
        ),
    )
    provider = MockLLMProvider(
        [
            LLMResponse(None, (call,), TokenUsage(100, 25)),
            LLMResponse(
                "The natural translation is environmentally friendly.",
                (),
                TokenUsage(30, 15),
            ),
        ]
    )
    memory, app = build_app(tmp_path, provider)
    await memory.save_exercise(str(USER_ID), exercise)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        token = await authenticate(client)
        headers = {"Authorization": f"Bearer {token}"}
        started = await client.post("/v1/activity/next", json={}, headers=headers)
        activity = started.json()
        answer_payload = {
            "revision": activity["revision"],
            "answer": "Environment unfriendly",
        }
        first = await client.post(
            f"/v1/activity/{activity['activity_id']}/answer",
            json=answer_payload,
            headers=headers,
        )
        retried = await client.post(
            f"/v1/activity/{activity['activity_id']}/answer",
            json=answer_payload,
            headers=headers,
        )

    assert first.status_code == 200
    assert first.json()["score"] == pytest.approx(0.2)
    assert "environmentally friendly" in first.json()["correction"]
    assert retried.status_code == 200
    assert retried.json()["event_id"] == first.json()["event_id"]
    history = await memory.search_learning_history(str(USER_ID))
    assert len(history) == 1
    assert history[0]["learner_answer"] == "Environment unfriendly"
    restarted = SQLiteMemory(memory.database_path)
    persisted_activity = await restarted.get_mini_app_activity(str(USER_ID))
    assert persisted_activity is not None
    assert persisted_activity["state"] == "evaluated"
    assert (
        persisted_activity["evaluation_result"]["event_id"] == first.json()["event_id"]
    )
