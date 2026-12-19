import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from telegram.constants import ChatType, ParseMode
from telegram.ext import CommandHandler

from deutsch_lehrer.agent.orchestrator import TutorOrchestrator
from deutsch_lehrer.bot.handlers import (
    create_application,
    handle_callback,
    handle_message,
    pause,
    resume,
    start,
)
from deutsch_lehrer.config import TelegramSettings
from deutsch_lehrer.learning.models import (
    Category,
    CEFRLevel,
    ExerciseType,
    Flashcard,
)
from deutsch_lehrer.llm.models import LLMResponse, TokenUsage, ToolCall
from deutsch_lehrer.llm.provider import MockLLMProvider
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry

USER_ID = 12345
CHAT_ID = 12345
TOKEN = "123456:test-token"


@pytest.fixture
def memory(tmp_path: Path) -> SQLiteMemory:
    return SQLiteMemory(tmp_path / "telegram.sqlite3")


def make_exercise(*, multiple_choice: bool = False) -> Flashcard:
    return Flashcard(
        category=Category.GRAMMAR,
        exercise_type=(
            ExerciseType.MULTIPLE_CHOICE
            if multiple_choice
            else ExerciseType.FILL_IN_THE_BLANK
        ),
        cefr_level=CEFRLevel.B2,
        topic="Nebensätze",
        question="Ergänze: Ich bleibe zu Hause, ___ es regnet.",
        correct_answer="obwohl",
        accepted_answers=(),
        german_example_sentence="Obwohl es regnet, gehe ich spazieren.",
        english_example_translation="Although it is raining, I am going for a walk.",
        explanation="Obwohl introduces a subordinate clause.",
        multiple_choice_options=("weil", "obwohl", "damit") if multiple_choice else (),
        tags=("grammar",),
        content_source="test",
    )


def build_runtime(
    memory: SQLiteMemory,
    provider: MockLLMProvider | None = None,
    mini_app_url: str | None = None,
) -> tuple[dict[str, object], ToolRegistry]:
    tools = ToolRegistry()
    register_learning_tools(tools, memory, str(USER_ID))
    tutor = TutorOrchestrator(provider or MockLLMProvider([]), tools, memory)
    bot = SimpleNamespace(send_chat_action=AsyncMock())
    settings = TelegramSettings(TOKEN, USER_ID, mini_app_url)
    context: dict[str, object] = {
        "settings": settings,
        "memory": memory,
        "tools": tools,
        "tutor": tutor,
        "provider": provider,
    }
    return {"bot_data": context, "bot": bot, "user_data": {}}, tools


def make_update(
    *,
    user_id: int = USER_ID,
    chat_id: int = CHAT_ID,
    message_id: int = 100,
    text: str | None = None,
    callback_data: str | None = None,
    chat_type: str = ChatType.PRIVATE,
) -> SimpleNamespace:
    sent = SimpleNamespace(
        message_id=message_id + 1,
        edit_reply_markup=AsyncMock(),
    )
    message = SimpleNamespace(
        message_id=message_id,
        chat_id=chat_id,
        text=text,
        reply_text=AsyncMock(return_value=sent),
        edit_reply_markup=AsyncMock(),
    )
    query = None
    if callback_data is not None:
        query = SimpleNamespace(
            data=callback_data,
            message=message,
            answer=AsyncMock(),
            edit_message_text=AsyncMock(return_value=message),
            edit_message_reply_markup=AsyncMock(),
        )
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_message=message,
        callback_query=query,
        _sent=sent,
    )


async def persist_exercise(
    memory: SQLiteMemory, *, multiple_choice: bool = False
) -> str:
    exercise = make_exercise(multiple_choice=multiple_choice)
    result = await memory.save_exercise(str(USER_ID), exercise)
    return str(result["exercise_id"])


async def activate(
    memory: SQLiteMemory, exercise_id: str, *, message_id: int = 100
) -> None:
    await memory.save_telegram_session(
        str(USER_ID),
        chat_id=CHAT_ID,
        active_exercise_id=exercise_id,
        active_message_id=message_id,
        interaction_state="awaiting_answer",
    )


def evaluation_provider(
    exercise_id: str, *, learner_answer: str = "obwohl"
) -> MockLLMProvider:
    return MockLLMProvider(
        [
            LLMResponse(
                content=None,
                tool_calls=(
                    ToolCall(
                        id="record-1",
                        name="record_evaluation",
                        arguments_json=json.dumps(
                            {
                                "exercise_id": exercise_id,
                                "attempt_id": str(uuid4()),
                                "learner_answer": learner_answer,
                                "correction": "Correct: obwohl.",
                                "assessment": "Correct answer.",
                                "score": 1.0,
                                "mistakes": [],
                            }
                        ),
                    ),
                ),
                usage=TokenUsage(10, 5),
            ),
            LLMResponse(
                content="Richtig! „Obwohl“ leitet hier den Nebensatz ein.",
                tool_calls=(),
                usage=TokenUsage(12, 8),
            ),
        ]
    )


def teaching_provider(
    exercise_id: str, learner_answer: str, score: float
) -> MockLLMProvider:
    calls = (
        ToolCall(
            id="record-teaching",
            name="record_evaluation",
            arguments_json=json.dumps(
                {
                    "exercise_id": exercise_id,
                    "attempt_id": str(uuid4()),
                    "learner_answer": learner_answer,
                    "correction": (
                        "The natural translation is environmentally friendly."
                    ),
                    "assessment": "The answer needs the adverb environmentally.",
                    "score": score,
                    "mistakes": [],
                }
            ),
        ),
        ToolCall(
            id="save-follow-up",
            name="save_exercise",
            arguments_json=json.dumps(
                {
                    "category": "vocabulary",
                    "exercise_type": "german_to_english",
                    "cefr_level": "B2",
                    "topic": "Umwelt und Nachhaltigkeit",
                    "question": "Übersetze „nachhaltig“ ins Englische.",
                    "correct_answer": "sustainable",
                    "english_translation": "sustainable",
                    "german_example_sentence": (
                        "Die Stadt fördert nachhaltige Mobilität."
                    ),
                    "english_example_translation": (
                        "The city promotes sustainable mobility."
                    ),
                    "explanation": (
                        "Nachhaltig means sustainable and describes long-term "
                        "environmentally responsible choices."
                    ),
                },
                ensure_ascii=False,
            ),
        ),
    )
    return MockLLMProvider(
        [
            LLMResponse(None, calls, TokenUsage(200, 30)),
            LLMResponse(
                "Die richtige Übersetzung ist **environmentally friendly**.",
                (),
                TokenUsage(220, 40),
            ),
        ]
    )


@pytest.mark.asyncio
async def test_start_displays_private_category_menu_and_rejects_other_users(
    memory: SQLiteMemory,
) -> None:
    context, _ = build_runtime(memory)
    unauthorized = make_update(user_id=999)

    await start(unauthorized, SimpleNamespace(**context))

    unauthorized.effective_message.reply_text.assert_awaited_once_with(
        "Dieser Tutor ist privat."
    )
    assert await memory.get_telegram_session(str(USER_ID)) == {
        "chat_id": None,
        "active_exercise_id": None,
        "active_message_id": None,
        "interaction_state": "idle",
        "notifications_paused": False,
        "pending_rating_exercise_id": None,
        "rating_message_id": None,
        "updated_at": None,
        "learning_mode": "graded_recall",
        "active_presentation_id": None,
        "pending_rating_presentation_id": None,
    }
    group = make_update(chat_type=ChatType.GROUP)
    await start(group, SimpleNamespace(**context))
    group.effective_message.reply_text.assert_not_awaited()

    authorized = make_update()
    await start(authorized, SimpleNamespace(**context))

    markup = authorized.effective_message.reply_text.await_args.kwargs["reply_markup"]
    labels = {button.text for row in markup.inline_keyboard for button in row}
    assert {
        "Vocabulary",
        "Grammar",
        "Expressions",
        "Prepositions",
        "Connectors",
        "B2 Topics",
        "AI-selected lesson",
    }.issubset(labels)
    assert authorized.effective_message.reply_text.await_args.args[0].startswith(
        "Willkommen!"
    )

    typed_start = make_update(text="Start")
    await handle_message(typed_start, SimpleNamespace(**context))
    typed_markup = typed_start.effective_message.reply_text.await_args.kwargs[
        "reply_markup"
    ]
    assert typed_markup.inline_keyboard == markup.inline_keyboard


@pytest.mark.asyncio
async def test_start_menu_includes_mini_app_button_when_https_url_is_configured(
    memory: SQLiteMemory,
) -> None:
    context, _ = build_runtime(memory, mini_app_url="https://learn.example/app")
    update = make_update()

    await start(update, SimpleNamespace(**context))

    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    button = next(
        button
        for row in markup.inline_keyboard
        for button in row
        if button.text == "Open learning app"
    )
    assert button.web_app.url == "https://learn.example/app"


@pytest.mark.asyncio
async def test_due_review_callback_persists_active_exercise_and_buttons(
    memory: SQLiteMemory,
) -> None:
    exercise = Flashcard(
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
        explanation=(
            "Umweltfreundlich beschreibt etwas, das die Umwelt schont oder wenig "
            "belastet."
        ),
        content_source="test",
    )
    saved = await memory.save_exercise(str(USER_ID), exercise)
    exercise_id = str(saved["exercise_id"])
    context, _ = build_runtime(memory)
    update = make_update(
        message_id=200,
        callback_data="menu:review",
    )

    await handle_callback(update, SimpleNamespace(**context))

    session = await memory.get_telegram_session(str(USER_ID))
    text = update.callback_query.edit_message_text.await_args.args[0]
    markup = update.callback_query.edit_message_text.await_args.kwargs["reply_markup"]
    labels = {button.text for row in markup.inline_keyboard for button in row}
    assert exercise_id == session["active_exercise_id"]
    assert session["interaction_state"] == "awaiting_answer"
    assert {"Show Answer", "Hint", "Skip", "Next"}.issubset(labels)
    assert "correct_answer" not in text
    assert "obwohl" not in text


@pytest.mark.asyncio
async def test_free_text_answer_is_evaluated_for_active_exercise_and_stales_old_buttons(
    memory: SQLiteMemory,
) -> None:
    exercise_id = await persist_exercise(memory)
    await activate(memory, exercise_id, message_id=100)
    provider = evaluation_provider(exercise_id)
    context, _ = build_runtime(memory, provider)
    update = make_update(message_id=100, text="obwohl")

    await handle_message(update, SimpleNamespace(**context))

    history = await memory.search_learning_history(str(USER_ID))
    session = await memory.get_telegram_session(str(USER_ID))
    assert history[0]["learner_answer"] == "obwohl"
    assert history[0]["exercise"]["id"] == exercise_id
    assert session["interaction_state"] == "awaiting_rating"
    assert session["active_message_id"] == 101
    markup = update.effective_message.reply_text.await_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].text == "Again"
    assert session["pending_rating_exercise_id"] == exercise_id
    assert session["rating_message_id"] == 101
    context["bot"].send_chat_action.assert_any_await(chat_id=CHAT_ID, action="typing")

    stale = make_update(
        message_id=100,
        callback_data=f"action:show:{exercise_id}",
    )
    await handle_callback(stale, SimpleNamespace(**context))
    stale.callback_query.answer.assert_awaited_once_with(
        "Diese Übung ist nicht mehr aktiv.", show_alert=True
    )
    assert len(await memory.search_learning_history(str(USER_ID))) == 1


@pytest.mark.asyncio
async def test_multiple_choice_button_sends_selected_option_to_agent(
    memory: SQLiteMemory,
) -> None:
    exercise_id = await persist_exercise(memory, multiple_choice=True)
    await activate(memory, exercise_id)
    context, _ = build_runtime(
        memory, evaluation_provider(exercise_id, learner_answer="obwohl")
    )
    update = make_update(
        message_id=100,
        callback_data=f"action:answer:{exercise_id}:1",
    )

    await handle_callback(update, SimpleNamespace(**context))

    history = await memory.search_learning_history(str(USER_ID))
    assert history[0]["learner_answer"] == "obwohl"
    assert history[0]["exercise"]["id"] == exercise_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("learner_answer", "score", "expected_feedback"),
    [
        ("I don't know", 0.0, "Kein Problem"),
        ("Environment unfriendly", 0.2, "Noch nicht ganz"),
    ],
)
async def test_unknown_and_wrong_answers_are_taught_recorded_and_followed_up(
    memory: SQLiteMemory,
    learner_answer: str,
    score: float,
    expected_feedback: str,
) -> None:
    exercise = Flashcard(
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
        explanation=(
            "Umweltfreundlich beschreibt etwas, das die Umwelt schont oder wenig "
            "belastet."
        ),
        content_source="test",
    )
    saved = await memory.save_exercise(str(USER_ID), exercise)
    exercise_id = str(saved["exercise_id"])
    await activate(memory, exercise_id)
    provider = teaching_provider(exercise_id, learner_answer, score)
    context, _ = build_runtime(memory, provider)
    update = make_update(message_id=100, text=learner_answer)
    correction_message = SimpleNamespace(message_id=101, edit_reply_markup=AsyncMock())
    follow_up_message = SimpleNamespace(message_id=102, edit_reply_markup=AsyncMock())
    update.effective_message.reply_text.side_effect = [
        correction_message,
        follow_up_message,
    ]

    await handle_message(update, SimpleNamespace(**context))

    history = await memory.search_learning_history(str(USER_ID))
    session = await memory.get_telegram_session(str(USER_ID))
    due = await memory.get_due_reviews(str(USER_ID), limit=100)
    follow_up = next(item for item in due if item["id"] != exercise_id)
    feedback = update.effective_message.reply_text.await_args_list[0]
    follow_up_reply = update.effective_message.reply_text.await_args_list[1]

    assert history[0]["learner_answer"] == learner_answer
    assert history[0]["exercise"]["id"] == exercise_id
    assert session["active_exercise_id"] == follow_up["id"]
    assert session["interaction_state"] == "awaiting_answer"
    assert session["pending_rating_exercise_id"] == exercise_id
    assert session["rating_message_id"] == correction_message.message_id
    assert expected_feedback in feedback.args[0]
    assert "<b>environmentally friendly</b>" in feedback.args[0]
    assert "die Umwelt schont" in feedback.args[0]
    assert feedback.kwargs["parse_mode"] == ParseMode.HTML
    assert follow_up["question"] in follow_up_reply.args[0]
    assert "sustainable" not in follow_up_reply.args[0]
    rating_callbacks = {
        button.callback_data
        for row in feedback.kwargs["reply_markup"].inline_keyboard
        for button in row
    }
    assert f"action:rate:{exercise_id}:again" in rating_callbacks
    assert (
        provider.requests[0]
        .messages[-1]
        .content.find("Call record_evaluation exactly once")
        >= 0
    )

    rate = make_update(
        message_id=correction_message.message_id,
        callback_data=f"action:rate:{exercise_id}:again",
    )
    await handle_callback(rate, SimpleNamespace(**context))
    after_rating = await memory.get_telegram_session(str(USER_ID))
    assert after_rating["pending_rating_exercise_id"] is None
    assert after_rating["active_exercise_id"] == follow_up["id"]
    assert after_rating["interaction_state"] == "awaiting_answer"


@pytest.mark.asyncio
async def test_show_answer_requires_explicit_button_and_rating_uses_fsrs_tool(
    memory: SQLiteMemory,
) -> None:
    exercise_id = await persist_exercise(memory)
    await activate(memory, exercise_id)
    await memory.record_learning_event(
        str(USER_ID),
        event_id=str(uuid4()),
        exercise_id=exercise_id,
        topic="Nebensätze",
        exercise={"id": exercise_id, "question": "Fill blank"},
        learner_answer="obwohl",
        correction="Correct.",
        evaluation_result={"assessment": "Correct."},
        score=1.0,
    )
    context, _ = build_runtime(memory)
    show = make_update(
        message_id=100,
        callback_data=f"action:show:{exercise_id}",
    )

    await handle_callback(show, SimpleNamespace(**context))

    revealed = show.callback_query.edit_message_text.await_args.args[0]
    assert "Antwort: obwohl" in revealed
    session = await memory.get_telegram_session(str(USER_ID))
    assert session["interaction_state"] == "answer_shown"

    await memory.save_telegram_session(
        str(USER_ID),
        chat_id=CHAT_ID,
        active_exercise_id=exercise_id,
        active_message_id=100,
        interaction_state="awaiting_rating",
    )
    rate = make_update(
        message_id=100,
        callback_data=f"action:rate:{exercise_id}:hard",
    )
    await handle_callback(rate, SimpleNamespace(**context))

    after_rating = await memory.get_telegram_session(str(USER_ID))
    assert after_rating["interaction_state"] == "rated"
    assert (
        "Bewertung Hard gespeichert."
        in rate.callback_query.edit_message_text.await_args.args[0]
    )


@pytest.mark.asyncio
async def test_flashcard_mode_reveals_on_request_without_grading_typed_text(
    memory: SQLiteMemory,
) -> None:
    exercise_id = await persist_exercise(memory)
    provider = MockLLMProvider(
        [LLMResponse("Natürlich, ich helfe dir gern.", (), TokenUsage(8, 6))]
    )
    context, _ = build_runtime(memory, provider)

    flashcards_menu = make_update(callback_data="menu:flashcards")
    await handle_callback(flashcards_menu, SimpleNamespace(**context))
    select_category = make_update(callback_data="menu:flashcard_category:grammar")
    await handle_callback(select_category, SimpleNamespace(**context))
    session = await memory.get_telegram_session(str(USER_ID))
    assert session["active_exercise_id"] == exercise_id
    assert session["learning_mode"] == "flashcard_reveal"
    assert session["interaction_state"] == "awaiting_answer"

    typed = make_update(text="I don't know")
    await handle_message(typed, SimpleNamespace(**context))
    assert await memory.search_learning_history(str(USER_ID)) == ()

    show = make_update(
        callback_data=f"action:show:{exercise_id}",
    )
    await handle_callback(show, SimpleNamespace(**context))
    revealed = show.callback_query.edit_message_text.await_args.args[0]
    assert "Antwort: obwohl" in revealed
    session = await memory.get_telegram_session(str(USER_ID))
    assert session["interaction_state"] == "awaiting_rating"
    assert (
        session["pending_rating_presentation_id"] == session["active_presentation_id"]
    )


@pytest.mark.asyncio
async def test_hint_uses_agent_without_leaking_answer(memory: SQLiteMemory) -> None:
    exercise_id = await persist_exercise(memory)
    await activate(memory, exercise_id)
    provider = MockLLMProvider(
        [
            LLMResponse(
                content="Achte darauf, wo das finite Verb im Nebensatz steht.",
                tool_calls=(),
                usage=TokenUsage(8, 10),
            )
        ]
    )
    context, _ = build_runtime(memory, provider)
    update = make_update(
        message_id=100,
        callback_data=f"action:hint:{exercise_id}",
    )

    await handle_callback(update, SimpleNamespace(**context))

    response = update.callback_query.edit_message_text.await_args.args[0]
    assert "Hinweis:" in response
    assert "obwohl" not in response
    session = await memory.get_telegram_session(str(USER_ID))
    assert session["interaction_state"] == "awaiting_answer"
    context["bot"].send_chat_action.assert_awaited_once()


@pytest.mark.asyncio
async def test_natural_conversation_and_follow_up_are_routed_to_agent(
    memory: SQLiteMemory,
) -> None:
    provider = MockLLMProvider(
        [
            LLMResponse(
                content="**Gern.** <Wichtig>",
                tool_calls=(),
                usage=TokenUsage(8, 12),
            )
        ]
    )
    context, _ = build_runtime(memory, provider)
    update = make_update(text="Erzähl mir etwas über die Arbeitskultur.")

    await handle_message(update, SimpleNamespace(**context))

    assert update.effective_message.reply_text.await_args.args[0] == (
        "<b>Gern.</b> &lt;Wichtig&gt;"
    )
    assert (
        update.effective_message.reply_text.await_args.kwargs["parse_mode"]
        == ParseMode.HTML
    )
    snapshot = await memory.load_context(str(USER_ID), max_messages=10)
    assert (
        snapshot.recent_messages[0].content
        == "Erzähl mir etwas über die Arbeitskultur."
    )


@pytest.mark.asyncio
async def test_settings_callback_persists_explanation_preference(
    memory: SQLiteMemory,
) -> None:
    context, _ = build_runtime(memory)
    update = make_update(
        message_id=100,
        callback_data="settings:language:en",
    )

    await handle_callback(update, SimpleNamespace(**context))

    profile = await memory.get_profile(str(USER_ID))
    assert profile["preferences"]["explanation_language"] == "English"
    assert "English" in update.callback_query.edit_message_text.await_args.args[0]


@pytest.mark.asyncio
async def test_pause_resume_persist_across_restart(memory: SQLiteMemory) -> None:
    context, _ = build_runtime(memory)
    pause_update = make_update()
    await pause(pause_update, SimpleNamespace(**context))
    restarted = SQLiteMemory(memory.database_path)
    resume_update = make_update(message_id=300)
    await resume(resume_update, SimpleNamespace(**context))
    session = await restarted.get_telegram_session(str(USER_ID))

    assert "pausiert" in pause_update.effective_message.reply_text.await_args.args[0]
    assert (
        "wieder aktiviert"
        in resume_update.effective_message.reply_text.await_args.args[0]
    )
    assert session["notifications_paused"] is False


@pytest.mark.asyncio
async def test_provider_failure_returns_safe_reply_without_losing_active_exercise(
    memory: SQLiteMemory,
) -> None:
    exercise_id = await persist_exercise(memory)
    await activate(memory, exercise_id)
    provider = MockLLMProvider([RuntimeError("mock gateway failure")])
    context, _ = build_runtime(memory, provider)
    update = make_update(message_id=100, text="obwohl")

    await handle_message(update, SimpleNamespace(**context))

    response = update.effective_message.reply_text.await_args.args[0]
    session = await memory.get_telegram_session(str(USER_ID))
    assert "nicht verfügbar" in response
    assert "keine Lernentscheidung" in response
    assert session["active_exercise_id"] == exercise_id
    assert await memory.search_learning_history(str(USER_ID)) == ()


@pytest.mark.asyncio
async def test_truncated_model_output_is_reported_as_a_limit(
    memory: SQLiteMemory,
) -> None:
    provider = MockLLMProvider(
        [
            LLMResponse(
                None,
                (),
                TokenUsage(
                    prompt_tokens=300,
                    completion_tokens=1000,
                    reasoning_tokens=1000,
                ),
                finish_reason="length",
            )
        ]
    )
    context, _ = build_runtime(memory, provider)
    update = make_update(callback_data="menu:category:vocabulary")

    await handle_callback(update, SimpleNamespace(**context))

    response = update.callback_query.edit_message_text.await_args.args[0]
    assert "Modellausgabe wurde wegen des Tokenlimits abgeschnitten" in response
    assert "keine Lernentscheidung" in response


@pytest.mark.asyncio
async def test_application_registers_all_requested_commands_and_callback_handlers(
    memory: SQLiteMemory,
) -> None:
    context, tools = build_runtime(memory)
    application = create_application(
        TelegramSettings(TOKEN, USER_ID),
        tutor=context["bot_data"]["tutor"],
        memory=memory,
        tools=tools,
    )

    command_names = {
        command
        for handlers in application.handlers.values()
        for handler in handlers
        if hasattr(handler, "commands")
        for command in handler.commands
    }
    assert command_names == {
        "start",
        "learn",
        "flashcards",
        "review",
        "progress",
        "settings",
        "pause",
        "resume",
    }
    start_handler = next(
        handler
        for handlers in application.handlers.values()
        for handler in handlers
        if isinstance(handler, CommandHandler) and "start" in handler.commands
    )
    assert start_handler.callback is start
