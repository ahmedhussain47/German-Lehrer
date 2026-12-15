"""Telegram command, message, and callback handlers for the tutor."""

import asyncio
import html
import json
import logging
import re
import uuid
from contextlib import asynccontextmanager
from typing import Any

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatAction, ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from deutsch_lehrer.agent.orchestrator import (
    RunStatus,
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
    TutorRunResult,
)
from deutsch_lehrer.config import TelegramSettings
from deutsch_lehrer.learning.models import Category, ExerciseType
from deutsch_lehrer.llm.models import Message, MessageRole, ToolCall
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)

_CATEGORY_LABELS = {
    Category.VOCABULARY: "Vocabulary",
    Category.GRAMMAR: "Grammar",
    Category.EXPRESSIONS_COLLOCATIONS: "Expressions",
    Category.VERBS_WITH_PREPOSITIONS: "Prepositions",
    Category.CONNECTORS: "Connectors",
    Category.B2_EXAM_TOPICS: "B2 Topics",
}


def create_application(
    settings: TelegramSettings,
    *,
    tutor: TutorOrchestrator,
    memory: SQLiteMemory,
    tools: ToolRegistry,
) -> Application:
    application = Application.builder().token(settings.token).build()
    application.bot_data.update(
        settings=settings,
        tutor=tutor,
        memory=memory,
        tools=tools,
    )
    for command, handler in (
        ("start", start),
        ("learn", learn),
        ("flashcards", flashcards),
        ("review", review),
        ("progress", progress),
        ("settings", settings_command),
        ("pause", pause),
        ("resume", resume),
    ):
        application.add_handler(CommandHandler(command, handler))
    application.add_handler(CallbackQueryHandler(handle_callback))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
    )
    application.add_error_handler(handle_error)
    return application


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _show_main_menu(update, context)


async def _show_main_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = _chat_id(update)
    user_id = _user_id(context)
    await _memory(context).save_telegram_session(
        user_id,
        chat_id=chat_id,
        active_exercise_id=None,
        active_message_id=None,
        interaction_state="idle",
    )
    await _memory(context).discard_pending_rating(user_id)
    await update.effective_message.reply_text(
        "Willkommen! Wähle ein Thema oder starte eine personalisierte Lektion.",
        reply_markup=_main_menu(),
    )


async def learn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _start_lesson(update, context, force_agent=True)


async def flashcards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _clear_active_session(update, context)
    await update.effective_message.reply_text(
        "Wähle eine Kategorie für deine Karteikarten:",
        reply_markup=_category_menu(),
    )


async def review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _show_due(update, context)


async def progress(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    stats = await _memory(context).get_learning_statistics(_user_id(context))
    count = int(stats["exercise_count"])
    average = float(stats["average_score"]) * 100
    await update.effective_message.reply_text(
        f"Lernfortschritt (letzte {stats['period_days']} Tage)\n"
        f"Bewertete Übungen: {count}\n"
        f"Durchschnitt: {average:.0f}%\n"
        f"Erfolgreiche Übungen: {stats['successful_count']}\n"
        f"Fällige Wiederholungen: {stats['due_review_count']}"
    )


async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _show_settings(
        _memory(context),
        _user_id(context),
        update.effective_message.reply_text,
    )


async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _memory(context).set_notifications_paused(
        _user_id(context), chat_id=_chat_id(update), paused=True
    )
    await update.effective_message.reply_text(
        "Benachrichtigungen sind pausiert. Periodische Nachrichten sind derzeit "
        "nicht aktiviert."
    )


async def resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    await _memory(context).set_notifications_paused(
        _user_id(context), chat_id=_chat_id(update), paused=False
    )
    await update.effective_message.reply_text(
        "Benachrichtigungen sind wieder aktiviert. Periodische Nachrichten sind "
        "derzeit nicht aktiviert."
    )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _authorized(update, context):
        return
    message = update.effective_message
    text = message.text
    if text.strip().casefold() == "start":
        await _show_main_menu(update, context)
        return
    user_id = _user_id(context)
    chat_id = _chat_id(update)
    session = await _memory(context).get_telegram_session(user_id)
    exercise_id = session["active_exercise_id"]
    if (
        session["chat_id"] == chat_id
        and session["interaction_state"] == "awaiting_answer"
        and isinstance(exercise_id, str)
    ):
        exercise = await _memory(context).get_exercise(user_id, exercise_id)
        if exercise is not None:
            await _evaluate_answer(
                update,
                context,
                exercise_id,
                text,
                exercise,
            )
            return
        await _memory(context).save_telegram_session(
            user_id,
            chat_id=chat_id,
            active_exercise_id=None,
            active_message_id=None,
            interaction_state="idle",
        )
        await _memory(context).discard_pending_rating(user_id)

    await _run_natural_message(update, context, text)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    if not await _authorized(update, context):
        return
    data = query.data or ""
    if data.startswith("menu:"):
        await query.answer()
        await _handle_menu_callback(update, context, query, data[5:])
        return
    if data.startswith("settings:"):
        await query.answer()
        await _handle_settings_callback(context, query, data[9:])
        return

    parsed = _parse_exercise_callback(data)
    if parsed is None:
        await query.answer("Diese Aktion ist nicht verfügbar.", show_alert=True)
        return
    action, exercise_id, value = parsed
    session = await _memory(context).get_telegram_session(_user_id(context))
    callback_is_current = (
        _pending_rating_is_current(query.message, session, exercise_id)
        if action == "rate"
        else _callback_is_current(query.message, session, exercise_id)
    )
    if not callback_is_current:
        await query.answer("Diese Übung ist nicht mehr aktiv.", show_alert=True)
        return
    await query.answer()

    state = str(session["interaction_state"])
    if action == "show" and state == "awaiting_answer":
        await _show_answer(context, query, exercise_id)
    elif action == "hint" and state == "awaiting_answer":
        await _give_hint(context, query, exercise_id)
    elif action == "skip" and state == "awaiting_answer":
        await _mark_skipped(context, query, exercise_id)
    elif action == "next" and state in {
        "awaiting_answer",
        "awaiting_rating",
        "answer_shown",
        "skipped",
        "rated",
    }:
        await _next_exercise(update, context, query, exercise_id)
    elif action == "rate" and (
        state == "awaiting_rating"
        or session["pending_rating_exercise_id"] == exercise_id
    ):
        await _record_rating(context, query, exercise_id, value)
    elif action == "answer" and state == "awaiting_answer":
        await _submit_multiple_choice(update, context, query, exercise_id, value)
    else:
        await query.edit_message_reply_markup(reply_markup=None)


async def handle_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    logger.error(
        "Telegram update failed (%s)",
        type(error).__name__ if error is not None else "unknown",
    )
    if not isinstance(update, Update) or not await _authorized(update, context):
        return
    if update.effective_message is not None:
        await update.effective_message.reply_text(
            "Die Anfrage konnte gerade nicht verarbeitet werden. Bitte versuche "
            "es noch einmal."
        )


async def _handle_menu_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    query: Any,
    selection: str,
) -> None:
    if selection == "learn":
        await _start_lesson(update, context, force_agent=True, query=query)
    elif selection == "flashcards":
        await _memory(context).save_telegram_session(
            _user_id(context),
            chat_id=_chat_id(update),
            active_exercise_id=None,
            active_message_id=None,
            interaction_state="idle",
        )
        await _memory(context).discard_pending_rating(_user_id(context))
        await query.edit_message_text(
            "Wähle eine Kategorie für deine Karteikarten:",
            reply_markup=_category_menu(),
        )
    elif selection == "review":
        await _show_due(update, context, query=query)
    elif selection == "progress":
        stats = await _memory(context).get_learning_statistics(_user_id(context))
        await query.edit_message_text(
            _format_progress(stats), reply_markup=_back_menu()
        )
    elif selection == "settings":
        await _show_settings(
            _memory(context),
            _user_id(context),
            query.edit_message_text,
        )
    elif selection == "home":
        await _memory(context).save_telegram_session(
            _user_id(context),
            chat_id=_chat_id(update),
            active_exercise_id=None,
            active_message_id=None,
            interaction_state="idle",
        )
        await _memory(context).discard_pending_rating(_user_id(context))
        await query.edit_message_text(
            "Wähle ein Thema oder starte eine personalisierte Lektion.",
            reply_markup=_main_menu(),
        )
    elif selection.startswith("category:"):
        raw_category = selection.split(":", 1)[1]
        try:
            category = Category(raw_category)
        except ValueError:
            await query.edit_message_text(
                "Diese Kategorie ist nicht verfügbar.", reply_markup=_back_menu()
            )
            return
        await _start_lesson(update, context, category=category, query=query)
    else:
        await query.edit_message_text(
            "Diese Aktion ist nicht verfügbar.", reply_markup=_back_menu()
        )


async def _handle_settings_callback(
    context: ContextTypes.DEFAULT_TYPE, query: Any, selection: str
) -> None:
    if not selection.startswith("language:"):
        await query.edit_message_text(
            "Diese Einstellung ist nicht verfügbar.", reply_markup=_back_menu()
        )
        return
    language = selection.split(":", 1)[1]
    languages = {"de": "German", "en": "English"}
    if language not in languages:
        await query.edit_message_text(
            "Diese Sprache ist nicht verfügbar.", reply_markup=_back_menu()
        )
        return
    await _memory(context).set_preference(
        _user_id(context), "explanation_language", languages[language]
    )
    await query.edit_message_text(
        f"Erklärungssprache gespeichert: {languages[language]}.",
        reply_markup=_back_menu(),
    )


async def _start_lesson(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    category: Category | None = None,
    force_agent: bool = False,
    query: Any | None = None,
    exclude_exercise_id: str | None = None,
) -> None:
    user_id = _user_id(context)
    chat_id = _chat_id(update)
    if exclude_exercise_id is None:
        session = await _memory(context).get_telegram_session(user_id)
        if session["chat_id"] == chat_id:
            active = session["active_exercise_id"]
            if isinstance(active, str):
                exclude_exercise_id = active

    if not force_agent:
        exercise = await _find_due_exercise(
            _memory(context), user_id, category, exclude_exercise_id
        )
        if exercise is not None:
            await _present_exercise(update, context, exercise, query=query)
            return

    if category is None:
        instruction = (
            "Wähle selbst, was für die lernende Person jetzt am sinnvollsten ist. "
            "Prüfe fällige Wiederholungen und Schwächen. Falls du eine neue "
            "Aufgabe auswählst, speichere sie mit save_exercise und präsentiere "
            "genau eine Aufgabe ohne die Lösung."
        )
    else:
        instruction = (
            f"Erstelle eine neue, kontextbezogene B2-Übung aus der Kategorie "
            f"{_CATEGORY_LABELS[category]}. Speichere sie mit save_exercise und "
            "präsentiere genau eine Aufgabe ohne die Lösung."
        )
    result = await _run_tutor(
        context,
        user_id,
        instruction,
        chat_id,
    )
    exercise = await _find_due_exercise(
        _memory(context), user_id, category, exclude_exercise_id
    )
    if exercise is not None:
        await _present_exercise(update, context, exercise, query=query)
        return
    if result.status is not RunStatus.COMPLETED:
        await _send_text(
            update,
            query,
            _technical_failure_message(result),
            reply_markup=_back_menu(),
        )
        return
    await _send_text(
        update,
        query,
        result.answer,
        reply_markup=_back_menu(),
    )


async def _show_due(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    query: Any | None = None,
) -> None:
    user_id = _user_id(context)
    session = await _memory(context).get_telegram_session(user_id)
    excluded = (
        str(session["active_exercise_id"])
        if session["chat_id"] == _chat_id(update)
        and isinstance(session["active_exercise_id"], str)
        else None
    )
    exercise = await _find_due_exercise(_memory(context), user_id, None, excluded)
    if exercise is not None:
        await _present_exercise(update, context, exercise, query=query)
        return
    await _send_text(
        update,
        query,
        "Im Moment sind keine weiteren Wiederholungen fällig.",
        reply_markup=_main_menu(),
    )


async def _next_exercise(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    query: Any,
    previous_exercise_id: str,
) -> None:
    exercise = await _find_due_exercise(
        _memory(context), _user_id(context), None, previous_exercise_id
    )
    if exercise is not None:
        await _present_exercise(update, context, exercise, query=query)
        return
    await _start_lesson(
        update,
        context,
        force_agent=True,
        query=query,
        exclude_exercise_id=previous_exercise_id,
    )


async def _find_due_exercise(
    memory: SQLiteMemory,
    user_id: str,
    category: Category | None,
    exclude_exercise_id: str | None,
) -> dict[str, object] | None:
    due = await memory.get_due_reviews(user_id, limit=100)
    for exercise in due:
        if exercise["id"] == exclude_exercise_id:
            continue
        if category is not None and exercise["category"] != category.value:
            continue
        return exercise
    return None


async def _present_exercise(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    exercise: dict[str, object],
    *,
    query: Any | None = None,
) -> None:
    exercise_id = str(exercise["id"])
    text = f"{exercise['topic']}\n\n{exercise['question']}"
    keyboard = _exercise_keyboard(exercise)
    sent = await _send_text(update, query, text, reply_markup=keyboard)
    chat_id = _chat_id(update)
    message_id = (
        int(query.message.message_id) if query is not None else int(sent.message_id)
    )
    await _memory(context).save_telegram_session(
        _user_id(context),
        chat_id=chat_id,
        active_exercise_id=exercise_id,
        active_message_id=message_id,
        interaction_state="awaiting_answer",
    )
    await _memory(context).append_messages(
        _user_id(context),
        (Message(MessageRole.ASSISTANT, text),),
    )


async def _evaluate_answer(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    exercise_id: str,
    learner_answer: str,
    exercise: dict[str, object],
) -> None:
    user_id = _user_id(context)
    previous = await _memory(context).get_latest_evaluation(user_id, exercise_id)
    existing_due = await _memory(context).get_due_reviews(user_id, limit=100)
    existing_due_ids = {str(item["id"]) for item in existing_due}
    prompt = (
        "The learner has attempted the active saved exercise. Evaluate this "
        "answer accurately and kindly using the saved exercise as the source "
        "of truth. If the learner says they do not know, reveal and explain "
        "the answer now; do not repeat the same question. If the answer is "
        "incorrect, give the correct translation and a concise explanation. "
        "Call record_evaluation for this existing exercise with a fresh UUID "
        "attempt_id, the exact learner answer, correction, concise assessment, "
        "score from 0 to 1, and specific mistakes if any. Do not call "
        "save_exercise instead of record_evaluation, and do not schedule FSRS "
        "until the learner selects an Again/Hard/Good/Easy rating. After "
        "recording the evaluation, choose one distinct, contextually relevant "
        "follow-up exercise based on the learner's answer and weaknesses. Save "
        "it with save_exercise; do not repeat the same question or reveal its "
        "answer. The final response should teach the answer, not end the lesson.\n\n"
        f"Exercise topic: {exercise['topic']}\n"
        f"Exercise question: {exercise['question']}\n"
        f"Correct answer: {exercise['correct_answer']}\n"
        f"English translation: {exercise.get('english_translation') or exercise['correct_answer']}\n"
        f"Explanation: {exercise['explanation']}\n"
        f"German example: {exercise['german_example_sentence']}\n"
        f"Example translation: {exercise['english_example_translation']}\n"
        f"Other accepted answers: {exercise['accepted_answers']}\n"
        f"Learner answer:\n{learner_answer}"
    )
    result = await _run_tutor(context, user_id, prompt, _chat_id(update))
    latest = await _memory(context).get_latest_evaluation(user_id, exercise_id)
    evaluation_recorded = latest is not None and (
        previous is None or latest["event_id"] != previous["event_id"]
    )
    if not evaluation_recorded:
        message = (
            _technical_failure_message(result)
            if result.status is not RunStatus.COMPLETED
            else (
                "Ich konnte deine Antwort nicht sicher speichern. "
                "Die aktuelle Übung bleibt offen; bitte versuche es noch einmal."
            )
        )
        await update.effective_message.reply_text(
            _render_telegram_html(message), parse_mode=ParseMode.HTML
        )
        return

    follow_up = await _find_follow_up(
        _memory(context),
        user_id,
        exercise,
        existing_due_ids,
        exercise_id,
    )
    feedback = _evaluation_feedback(learner_answer, exercise, latest)
    if result.status is not RunStatus.COMPLETED:
        feedback += f"\n\n{_technical_failure_message(result)}"
    sent = await update.effective_message.reply_text(
        _render_telegram_html(feedback),
        parse_mode=ParseMode.HTML,
        reply_markup=_rating_keyboard(exercise_id, include_next=follow_up is None),
    )
    chat_id = _chat_id(update)
    await _memory(context).save_telegram_session(
        user_id,
        chat_id=chat_id,
        active_exercise_id=exercise_id,
        active_message_id=int(sent.message_id),
        interaction_state="awaiting_rating",
    )
    await _memory(context).set_pending_rating(
        user_id, exercise_id, int(sent.message_id)
    )
    await _memory(context).append_messages(
        user_id, (Message(MessageRole.ASSISTANT, feedback),)
    )
    if follow_up is not None:
        await _present_exercise(update, context, follow_up)


async def _submit_multiple_choice(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    query: Any,
    exercise_id: str,
    choice_index: str,
) -> None:
    exercise = await _memory(context).get_exercise(_user_id(context), exercise_id)
    options = exercise.get("multiple_choice_options") if exercise else None
    if (
        exercise is None
        or exercise["exercise_type"] != ExerciseType.MULTIPLE_CHOICE.value
        or not isinstance(options, list)
        or not choice_index.isdecimal()
        or int(choice_index) >= len(options)
    ):
        await query.edit_message_reply_markup(reply_markup=None)
        return
    await _evaluate_answer(
        update,
        context,
        exercise_id,
        str(options[int(choice_index)]),
        exercise,
    )


async def _show_answer(
    context: ContextTypes.DEFAULT_TYPE, query: Any, exercise_id: str
) -> None:
    exercise = await _memory(context).get_exercise(_user_id(context), exercise_id)
    if exercise is None:
        await query.edit_message_text("Diese Übung ist nicht mehr verfügbar.")
        return
    text = (
        f"{exercise['topic']}\n\n{exercise['question']}\n\n"
        f"Antwort: {exercise['correct_answer']}\n"
        f"Erklärung: {exercise['explanation']}"
    )
    await query.edit_message_text(
        _render_telegram_html(text),
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Next", callback_data=f"action:next:{exercise_id}")]]
        ),
        parse_mode=ParseMode.HTML,
    )
    await _memory(context).save_telegram_session(
        _user_id(context),
        chat_id=int(query.message.chat_id),
        active_exercise_id=exercise_id,
        active_message_id=int(query.message.message_id),
        interaction_state="answer_shown",
    )


async def _give_hint(
    context: ContextTypes.DEFAULT_TYPE, query: Any, exercise_id: str
) -> None:
    exercise = await _memory(context).get_exercise(_user_id(context), exercise_id)
    if exercise is None:
        await query.edit_message_text("Diese Übung ist nicht mehr verfügbar.")
        return
    prompt = (
        f"Gib einen kurzen hilfreichen Hinweis zur aktiven Übung {exercise_id}. "
        "Verrate weder die Lösung noch akzeptierte Antworten. Beziehe dich auf "
        f"diese Frage: {exercise['question']}"
    )
    result = await _run_tutor(
        context, _user_id(context), prompt, int(query.message.chat_id)
    )
    current_text = query.message.text or ""
    await query.edit_message_text(
        _render_telegram_html(f"{current_text}\n\nHinweis: {result.answer}"),
        reply_markup=_exercise_keyboard(exercise),
        parse_mode=ParseMode.HTML,
    )


async def _mark_skipped(
    context: ContextTypes.DEFAULT_TYPE, query: Any, exercise_id: str
) -> None:
    await query.edit_message_text(
        "Übung übersprungen.",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("Next", callback_data=f"action:next:{exercise_id}")]]
        ),
    )
    await _memory(context).save_telegram_session(
        _user_id(context),
        chat_id=int(query.message.chat_id),
        active_exercise_id=exercise_id,
        active_message_id=int(query.message.message_id),
        interaction_state="skipped",
    )


async def _record_rating(
    context: ContextTypes.DEFAULT_TYPE,
    query: Any,
    exercise_id: str,
    rating: str,
) -> None:
    call = ToolCall(
        id=str(uuid.uuid4()),
        name="schedule_review",
        arguments_json=json.dumps(
            {"exercise_id": exercise_id, "rating": rating},
            separators=(",", ":"),
        ),
    )
    result = await _tools(context).execute(call)
    if not result.succeeded:
        await query.edit_message_text(
            "Die Wiederholung konnte nicht gespeichert werden. Bitte versuche "
            "es erneut.",
            reply_markup=_rating_keyboard(exercise_id),
        )
        return
    content = json.loads(result.content)
    scheduled = content["result"]["scheduled"]
    await _memory(context).clear_pending_rating(
        _user_id(context), exercise_id, int(query.message.message_id)
    )
    message = (
        f"Bewertung {rating.title()} gespeichert."
        if scheduled
        else "Diese Bewertung war bereits gespeichert."
    )
    session = await _memory(context).get_telegram_session(_user_id(context))
    if (
        session["active_exercise_id"] == exercise_id
        and session["active_message_id"] == query.message.message_id
    ):
        await query.edit_message_text(
            message,
            reply_markup=InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "Next", callback_data=f"action:next:{exercise_id}"
                        )
                    ]
                ]
            ),
        )
        await _memory(context).save_telegram_session(
            _user_id(context),
            chat_id=int(query.message.chat_id),
            active_exercise_id=exercise_id,
            active_message_id=int(query.message.message_id),
            interaction_state="rated",
        )
    else:
        await query.edit_message_text(message)


async def _run_natural_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE, text: str
) -> None:
    result = await _run_tutor(context, _user_id(context), text, _chat_id(update))
    await update.effective_message.reply_text(
        _render_telegram_html(result.answer), parse_mode=ParseMode.HTML
    )


async def _run_tutor(
    context: ContextTypes.DEFAULT_TYPE,
    user_id: str,
    message: str,
    chat_id: int,
) -> TutorRunResult:
    request = TutorRequest(
        user_id=user_id,
        trigger=TriggerType.LEARNER_MESSAGE,
        learner_message=message,
    )
    async with _typing(context, chat_id):
        return await context.bot_data["tutor"].run(request)


@asynccontextmanager
async def _typing(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    async def pulse() -> None:
        while True:
            await asyncio.sleep(4)
            try:
                await context.bot.send_chat_action(
                    chat_id=chat_id, action=ChatAction.TYPING
                )
            except TelegramError as exc:
                logger.warning("Typing indicator failed (%s)", type(exc).__name__)
                return

    try:
        await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    except TelegramError as exc:
        logger.warning("Typing indicator failed (%s)", type(exc).__name__)
    task = asyncio.create_task(pulse())
    try:
        yield
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def _show_settings(
    memory: SQLiteMemory,
    user_id: str,
    send: Any,
) -> None:
    profile = await memory.get_profile(user_id)
    session = await memory.get_telegram_session(user_id)
    language = profile["preferences"].get("explanation_language", "German")
    text = (
        f"Einstellung Erklärsprache: {language}\n"
        f"Benachrichtigungen pausiert: "
        f"{'Ja' if session['notifications_paused'] else 'Nein'}"
    )
    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Deutsch", callback_data="settings:language:de"),
                InlineKeyboardButton("English", callback_data="settings:language:en"),
            ],
            [InlineKeyboardButton("Menü", callback_data="menu:home")],
        ]
    )
    await send(text, reply_markup=keyboard)


async def _clear_active_session(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    await _memory(context).save_telegram_session(
        _user_id(context),
        chat_id=_chat_id(update),
        active_exercise_id=None,
        active_message_id=None,
        interaction_state="idle",
    )
    await _memory(context).discard_pending_rating(_user_id(context))


async def _send_text(
    update: Update,
    query: Any | None,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> Any:
    rendered = _render_telegram_html(text)
    if query is not None:
        await query.edit_message_text(
            rendered,
            reply_markup=reply_markup,
            parse_mode=ParseMode.HTML,
        )
        return query.message
    return await update.effective_message.reply_text(
        rendered,
        reply_markup=reply_markup,
        parse_mode=ParseMode.HTML,
    )


async def _authorized(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    settings: TelegramSettings = context.bot_data["settings"]
    user = update.effective_user
    chat = update.effective_chat
    if (
        user is not None
        and chat is not None
        and user.id == settings.allowed_user_id
        and chat.type == ChatType.PRIVATE
    ):
        return True
    query = update.callback_query
    if query is not None:
        await query.answer("Dieser Tutor ist privat.", show_alert=True)
    elif chat is not None and chat.type == ChatType.PRIVATE:
        message = update.effective_message
        if message is not None:
            await message.reply_text("Dieser Tutor ist privat.")
    return False


def _user_id(context: ContextTypes.DEFAULT_TYPE) -> str:
    return str(context.bot_data["settings"].allowed_user_id)


def _chat_id(update: Update) -> int:
    if update.effective_chat is None:
        raise ValueError("Telegram update has no effective chat")
    return update.effective_chat.id


def _memory(context: ContextTypes.DEFAULT_TYPE) -> SQLiteMemory:
    return context.bot_data["memory"]


def _tools(context: ContextTypes.DEFAULT_TYPE) -> ToolRegistry:
    return context.bot_data["tools"]


def _main_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.VOCABULARY],
                    callback_data=f"menu:category:{Category.VOCABULARY.value}",
                ),
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.GRAMMAR],
                    callback_data=f"menu:category:{Category.GRAMMAR.value}",
                ),
            ],
            [
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.EXPRESSIONS_COLLOCATIONS],
                    callback_data=(
                        f"menu:category:{Category.EXPRESSIONS_COLLOCATIONS.value}"
                    ),
                ),
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.VERBS_WITH_PREPOSITIONS],
                    callback_data=(
                        f"menu:category:{Category.VERBS_WITH_PREPOSITIONS.value}"
                    ),
                ),
            ],
            [
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.CONNECTORS],
                    callback_data=f"menu:category:{Category.CONNECTORS.value}",
                ),
                InlineKeyboardButton(
                    _CATEGORY_LABELS[Category.B2_EXAM_TOPICS],
                    callback_data=f"menu:category:{Category.B2_EXAM_TOPICS.value}",
                ),
            ],
            [
                InlineKeyboardButton("AI-selected lesson", callback_data="menu:learn"),
                InlineKeyboardButton("Flashcards", callback_data="menu:flashcards"),
            ],
            [
                InlineKeyboardButton("Due reviews", callback_data="menu:review"),
                InlineKeyboardButton("Progress", callback_data="menu:progress"),
                InlineKeyboardButton("Settings", callback_data="menu:settings"),
            ],
        ]
    )


def _category_menu() -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(
                label,
                callback_data=f"menu:category:{category.value}",
            )
        ]
        for category, label in _CATEGORY_LABELS.items()
    ]
    rows.append(
        [InlineKeyboardButton("AI-selected lesson", callback_data="menu:learn")]
    )
    rows.append([InlineKeyboardButton("Menü", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def _back_menu() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("Menü", callback_data="menu:home")]]
    )


def _exercise_keyboard(exercise: dict[str, object]) -> InlineKeyboardMarkup:
    exercise_id = str(exercise["id"])
    options = exercise.get("multiple_choice_options", [])
    if exercise["exercise_type"] == ExerciseType.MULTIPLE_CHOICE.value and isinstance(
        options, list
    ):
        rows = [
            [
                InlineKeyboardButton(
                    str(option),
                    callback_data=f"action:answer:{exercise_id}:{index}",
                )
            ]
            for index, option in enumerate(options)
        ]
    else:
        rows = []
    rows.append(
        [
            InlineKeyboardButton(
                "Show Answer", callback_data=f"action:show:{exercise_id}"
            ),
            InlineKeyboardButton("Hint", callback_data=f"action:hint:{exercise_id}"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton("Skip", callback_data=f"action:skip:{exercise_id}"),
            InlineKeyboardButton("Next", callback_data=f"action:next:{exercise_id}"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def _rating_keyboard(
    exercise_id: str, *, include_next: bool = True
) -> InlineKeyboardMarkup:
    ratings = ("again", "hard", "good", "easy")
    rows = [
        [
            InlineKeyboardButton(
                rating.title(),
                callback_data=f"action:rate:{exercise_id}:{rating}",
            )
            for rating in ratings
        ]
    ]
    if include_next:
        rows.append(
            [InlineKeyboardButton("Next", callback_data=f"action:next:{exercise_id}")]
        )
    return InlineKeyboardMarkup(rows)


def _parse_exercise_callback(data: str) -> tuple[str, str, str] | None:
    parts = data.split(":")
    if (
        len(parts) == 3
        and parts[0] == "action"
        and parts[1]
        in {
            "show",
            "hint",
            "skip",
            "next",
        }
    ):
        return parts[1], parts[2], ""
    if len(parts) == 4 and parts[0] == "action" and parts[1] in {"rate", "answer"}:
        return parts[1], parts[2], parts[3]
    return None


def _callback_is_current(
    message: Any, session: dict[str, object], exercise_id: str
) -> bool:
    return (
        message is not None
        and session["active_exercise_id"] == exercise_id
        and session["active_message_id"] == message.message_id
        and session["chat_id"] == message.chat_id
    )


def _pending_rating_is_current(
    message: Any, session: dict[str, object], exercise_id: str
) -> bool:
    if _callback_is_current(message, session, exercise_id) and (
        session["interaction_state"] == "awaiting_rating"
    ):
        return True
    return (
        message is not None
        and session["pending_rating_exercise_id"] == exercise_id
        and session["rating_message_id"] == message.message_id
        and session["chat_id"] == message.chat_id
    )


async def _find_follow_up(
    memory: SQLiteMemory,
    user_id: str,
    exercise: dict[str, object],
    existing_due_ids: set[str],
    exercise_id: str,
) -> dict[str, object] | None:
    due = await memory.get_due_reviews(user_id, limit=100)
    newly_saved = [
        item
        for item in due
        if str(item["id"]) not in existing_due_ids and str(item["id"]) != exercise_id
    ]
    if newly_saved:
        return newly_saved[0]
    topic = str(exercise["topic"]).casefold()
    return next(
        (
            item
            for item in due
            if str(item["id"]) != exercise_id and str(item["topic"]).casefold() == topic
        ),
        None,
    )


def _evaluation_feedback(
    learner_answer: str,
    exercise: dict[str, object],
    evaluation: dict[str, object],
) -> str:
    correct_answer = str(exercise["correct_answer"])
    translation = str(exercise.get("english_translation") or correct_answer)
    if _is_unknown_answer(learner_answer):
        opening = f"Kein Problem — die richtige Antwort ist **{correct_answer}**."
    elif float(evaluation["score"]) < 1:
        opening = f"Noch nicht ganz. Richtig ist **{correct_answer}**."
    else:
        opening = f"Richtig — **{correct_answer}**."

    lines = [
        opening,
        f"Übersetzung: {translation}",
        f"Erklärung: {exercise['explanation']}",
        f"Beispiel: {exercise['german_example_sentence']}",
        f"Beispielübersetzung: {exercise['english_example_translation']}",
    ]
    correction = evaluation.get("correction")
    if isinstance(correction, str) and correction.strip():
        lines.insert(2, f"Korrektur: {correction.strip()}")
    return "\n\n".join(lines)


def _is_unknown_answer(answer: str) -> bool:
    normalized = " ".join(answer.casefold().replace("’", "'").split())
    return any(
        marker in normalized
        for marker in (
            "i don't know",
            "i dont know",
            "don't know",
            "dont know",
            "no idea",
            "keine ahnung",
            "weiß ich nicht",
            "weiss ich nicht",
        )
    )


def _technical_failure_message(result: TutorRunResult) -> str:
    if result.error == "token_limit":
        detail = "Das interne Token-Limit wurde erreicht."
    elif result.error == "output_token_limit":
        detail = "Die Modellausgabe wurde wegen des Tokenlimits abgeschnitten."
    elif result.error in {"step_limit", "tool_call_limit"}:
        detail = "Eine interne Ausführungsgrenze wurde erreicht."
    elif result.error == "execution_time_limit":
        detail = "Die interne Ausführungszeit wurde überschritten."
    elif result.error == "provider_timeout":
        detail = "Der LLM-Dienst hat nicht rechtzeitig geantwortet."
    elif result.error == "provider_error":
        detail = "Der LLM-Dienst ist momentan nicht verfügbar."
    else:
        detail = "Die Antwort konnte nicht zuverlässig verarbeitet werden."
    return (
        f"{detail} Das ist keine Lernentscheidung. Deine aktuelle Übung bleibt "
        "offen; bitte versuche es erneut."
    )


_TELEGRAM_MARKUP = re.compile(
    r"\*\*(.+?)\*\*|(?<!\*)\*([^*\n]+)\*(?!\*)|`([^`\n]+)`",
    flags=re.DOTALL,
)


def _render_telegram_html(text: str) -> str:
    text = re.sub(r"(?m)^#{1,6}\s+(.+)$", r"**\1**", text)
    text = re.sub(r"(?m)^-{3,}\s*$", "", text)
    parts: list[str] = []
    position = 0
    for match in _TELEGRAM_MARKUP.finditer(text):
        parts.append(html.escape(text[position : match.start()], quote=False))
        if match.group(1) is not None:
            parts.append(f"<b>{html.escape(match.group(1), quote=False)}</b>")
        elif match.group(2) is not None:
            parts.append(f"<i>{html.escape(match.group(2), quote=False)}</i>")
        else:
            parts.append(f"<code>{html.escape(match.group(3), quote=False)}</code>")
        position = match.end()
    parts.append(html.escape(text[position:], quote=False))
    return "".join(parts)


def _format_progress(stats: dict[str, object]) -> str:
    return (
        f"Lernfortschritt (letzte {stats['period_days']} Tage)\n"
        f"Bewertete Übungen: {stats['exercise_count']}\n"
        f"Durchschnitt: {float(stats['average_score']) * 100:.0f}%\n"
        f"Erfolgreiche Übungen: {stats['successful_count']}\n"
        f"Fällige Wiederholungen: {stats['due_review_count']}"
    )
