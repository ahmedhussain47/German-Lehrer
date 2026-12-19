"""Telegram bot: commands, menus, callbacks, exercises, tutor chat and scheduled jobs."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    MenuButtonWebApp,
    Message,
    Update,
    WebAppInfo,
)
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Conflict, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from deutsch_lehrer.learning.content import GRAMMAR_BY_KEY
from deutsch_lehrer.learning.engine import Exercise, LearningEngine
from deutsch_lehrer.llm.budget import BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMAuthError, LLMError
from deutsch_lehrer.notify.notifier import Notifier
from deutsch_lehrer.notify.schedule import local_today
from deutsch_lehrer.runtime import Runtime
from deutsch_lehrer.storage.db import iso, parse_iso, utcnow
from deutsch_lehrer.storage.repo import STAGE_NAMES, TOPICS, Vocab
from deutsch_lehrer.tg import views
from deutsch_lehrer.tg.views import e

logger = logging.getLogger(__name__)
AWAITING_KEY = "awaiting_exercise"
AWAITING_MAX_AGE = timedelta(hours=3)
HTML = ParseMode.HTML

COMMANDS = [
    ("start", "Hauptmenü"),
    ("app", "Lern-App öffnen"),
    ("learn", "Passende Übung"),
    ("review", "Fällige Wiederholungen"),
    ("today", "Heutige Wörter"),
    ("progress", "Fortschritt"),
    ("settings", "Einstellungen"),
    ("pause", "Benachrichtigungen pausieren"),
    ("resume", "Benachrichtigungen fortsetzen"),
    ("help", "Hilfe"),
]


# ---- helpers ---------------------------------------------------------------------------


def _rt(context: ContextTypes.DEFAULT_TYPE) -> Runtime:
    return context.application.bot_data["rt"]


def _notifier(context: ContextTypes.DEFAULT_TYPE) -> Notifier:
    return context.application.bot_data["notifier"]


def _today(rt: Runtime) -> date:
    return local_today(utcnow(), rt.repo.settings())


def _chat_id(rt: Runtime) -> int:
    return rt.settings.telegram_allowed_user_id


@contextlib.asynccontextmanager
async def _typing(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> AsyncIterator[None]:
    async def pulse() -> None:
        while True:
            with contextlib.suppress(TelegramError):
                await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
            await asyncio.sleep(4.5)

    task = asyncio.create_task(pulse())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def _reply(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                 markup=None) -> Message:
    return await context.bot.send_message(
        update.effective_chat.id, text, parse_mode=HTML, reply_markup=markup,
        disable_web_page_preview=True,
    )


async def _edit_or_send(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                        markup=None) -> None:
    query = update.callback_query
    if query is not None and query.message is not None:
        try:
            await query.edit_message_text(text, parse_mode=HTML, reply_markup=markup,
                                          disable_web_page_preview=True)
            return
        except BadRequest as exc:
            if "not modified" in str(exc).lower():
                return
    await _reply(update, context, text, markup)


async def send_word(context_bot, rt: Runtime, vocab: Vocab, header: str) -> int:
    progress = rt.repo.progress(vocab.id)
    message = await context_bot.send_message(
        _chat_id(rt),
        views.word_card(vocab, header=header),
        parse_mode=HTML,
        reply_markup=views.word_keyboard(vocab.id, understood=progress.understood,
                                         saved=progress.saved, tts=rt.pronouncer.enabled),
        disable_web_page_preview=True,
    )
    return message.message_id


def _word_markup(rt: Runtime, vocab_id: int):
    p = rt.repo.progress(vocab_id)
    markup = views.word_keyboard(vocab_id, understood=p.understood, saved=p.saved,
                                 tts=rt.pronouncer.enabled)
    if p.understood:
        rows = [list(r) for r in markup.inline_keyboard]
        rows.append([views.B("🎯 Kurz testen", callback_data=f"w:test:{vocab_id}")])
        markup = views.K(rows)
    return markup


# ---- authorization ------------------------------------------------------------------


async def authorize(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Group -1: silently drop every update that is not from the one authorized user."""
    allowed = _rt(context).settings.telegram_allowed_user_id
    user = getattr(update, "effective_user", None)
    chat = getattr(update, "effective_chat", None)
    if user is None or user.id != allowed or (chat is not None and chat.type != "private"):
        raise ApplicationHandlerStop


# ---- commands ------------------------------------------------------------------------


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    s = rt.repo.stats(_today(rt))
    text = (
        "🇩🇪 <b>Hallo! Ich bin dein Deutsch-Lehrer.</b>\n\n"
        f"Heute: {s['today_new']}/{rt.repo.settings().daily_target} neue Wörter · "
        f"🔄 {s['due']} fällig · 🔥 {s['streak']} Tag(e)\n\n"
        "Wähle unten aus oder schreib mir einfach eine Frage."
    )
    await _reply(update, context, text, views.main_menu())
    if not rt.repo.get_state("setup_test_sent"):
        # A bot cannot open a chat: the first-run notification waits for the first /start.
        result = await _notifier(context).send_setup_test()
        logger.info("Setup test notification after /start: %s", result.status)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _reply(update, context, views.HELP_TEXT, views.back())


async def cmd_app(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    url = rt.settings.miniapp_url
    if not url:
        await _reply(update, context, "📱 Die Lern-App ist noch nicht eingerichtet "
                     "(TELEGRAM_MINI_APP_URL fehlt).", views.back())
        return
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("📱 Lern-App öffnen",
                                                           web_app=WebAppInfo(url))]])
    await _reply(update, context, "📱 Lektionen, Karteikarten und Statistik – "
                 "alles mit deinem Fortschritt aus dem Bot.", keyboard)


async def cmd_learn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _next_exercise(update, context, "n:ex")


async def cmd_review(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _next_exercise(update, context, "n:rev")


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _show_today(update, context)


async def cmd_progress(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    await _reply(update, context, views.progress_text(rt.repo.stats(_today(rt)),
                                                      rt.budget.summary()), views.back())


async def cmd_settings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    args = context.args or []
    note = ""
    if len(args) >= 2:
        key_map = {"start": "start_time", "end": "end_time", "tz": "timezone",
                   "timezone": "timezone", "reminder": "review_reminder_time"}
        key = key_map.get(args[0].lower())
        if key is None:
            note = "\n\n⚠️ Unbekannt. Beispiele: /settings start 08:15 · /settings tz Europe/Berlin"
        else:
            try:
                rt.repo.update_setting(key, " ".join(args[1:]))
                note = "\n\n✅ Gespeichert."
            except (ValueError, KeyError) as exc:
                note = f"\n\n⚠️ {e(str(exc).splitlines()[0])}"
    s = rt.repo.settings()
    await _reply(update, context, views.settings_text(s) + note, views.settings_menu(s))


async def cmd_pause(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _rt(context).repo.update_setting("paused", True)
    await _reply(update, context, "⏸ Benachrichtigungen pausiert. /resume setzt sie fort.",
                 views.back())


async def cmd_resume(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _rt(context).repo.update_setting("paused", False)
    await _reply(update, context, "▶️ Benachrichtigungen laufen wieder.", views.back())


# ---- sections --------------------------------------------------------------------------


async def _show_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    today = _today(rt)
    words = rt.repo.words_of_day(today)
    target = rt.repo.settings().daily_target
    if not words:
        text = f"📅 <b>Heute</b>\n\nNoch keine neuen Wörter (Ziel: {target})."
        await _edit_or_send(update, context, text, views.vocab_menu())
        return
    lines = [f"📅 <b>Heute: {rt.repo.new_words_sent(today)}/{target}</b>", ""]
    lines += [f"{i}. <b>{e(v.headword)}</b> – {e(v.meaning)}" for i, v in enumerate(words, 1)]
    rows = [[views.B(v.headword[:30], callback_data=f"sv:{v.id}")] for v in words[-8:]]
    rows.append([views.B("🎯 Heutige Wörter üben", callback_data="n:ex")])
    await _edit_or_send(update, context, "\n".join(lines), views.back(rows))


async def _show_section(update: Update, context: ContextTypes.DEFAULT_TYPE, section: str) -> None:
    rt = _rt(context)
    if section == "home":
        await _edit_or_send(update, context, "🏠 <b>Hauptmenü</b>", views.main_menu())
    elif section == "vocab":
        s = rt.repo.stats(_today(rt))
        text = (
            "📚 <b>Wortschatz</b>\n\n"
            f"Gesehen: {s['encountered']} · heute {s['today_new']}/{rt.repo.settings().daily_target}"
            f"\nUngelernte Wörter im Vorrat: {s['reserve']}"
        )
        await _edit_or_send(update, context, text, views.vocab_menu())
    elif section == "cards":
        await _show_flashcard(update, context)
    elif section == "conn":
        await _edit_or_send(update, context, views.connectors_text(), views.connectors_keyboard())
    elif section == "gram":
        await _edit_or_send(update, context, "📝 <b>Grammatik (B2)</b>\n\nWähle ein Thema:",
                            views.grammar_menu())
    elif section == "tutor":
        left = rt.budget.remaining("tutor")
        text = (
            "💬 <b>KI-Lehrer</b>\n\nSchreib mir einfach:\n"
            "• eine Frage („Was ist der Unterschied zwischen <i>obwohl</i> und <i>trotzdem</i>?“)\n"
            "• einen Satz zur Korrektur\n"
            "• „Gib mir eine Übung zu Relativsätzen“\n\n"
            f"<i>KI-Anfragen heute noch: {left}</i>"
        )
        await _edit_or_send(update, context, text, views.back())
    elif section == "ex":
        await _edit_or_send(update, context, "🎯 <b>Übungen</b>\n\nWas möchtest du üben?",
                            views.exercise_menu(rt.llm_available("exercise")))
    elif section == "rev":
        await _next_exercise(update, context, "n:rev")
    elif section == "prog":
        await _edit_or_send(update, context, views.progress_text(rt.repo.stats(_today(rt)),
                                                                 rt.budget.summary()), views.back())
    elif section == "saved":
        words = rt.repo.saved_words()
        if not words:
            await _edit_or_send(update, context,
                                "⭐ <b>Gespeicherte Wörter</b>\n\nNoch keine. Tippe bei einem Wort "
                                "auf ⭐ Speichern.", views.back())
            return
        lines = ["⭐ <b>Gespeicherte Wörter</b>", ""]
        lines += [f"• <b>{e(v.headword)}</b> – {e(v.meaning)}" for v in words[:30]]
        rows = [[views.B(v.headword[:30], callback_data=f"sv:{v.id}")] for v in words[:10]]
        await _edit_or_send(update, context, "\n".join(lines), views.back(rows))
    elif section == "set":
        s = rt.repo.settings()
        await _edit_or_send(update, context, views.settings_text(s), views.settings_menu(s))


# ---- flashcards ---------------------------------------------------------------------


async def _show_flashcard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    due = rt.repo.due_vocab(limit=1)
    if due:
        vocab, is_due = due[0], True
    else:
        candidates = rt.repo.practice_candidates(limit=10) or [
            (v, rt.repo.progress(v.id)) for v in rt.repo.random_delivered(1)
        ]
        if not candidates:
            await _edit_or_send(update, context,
                                "🃏 Noch keine Wörter gelernt. Hol dir zuerst ein neues Wort!",
                                views.vocab_menu())
            return
        vocab, is_due = candidates[0][0], False
    await _edit_or_send(update, context, views.flashcard_front(vocab, is_due),
                        views.flashcard_front_keyboard(vocab.id))


def _due_label(due: datetime | None) -> str:
    if due is None:
        return "bald"
    delta = due - utcnow()
    minutes = max(1, int(delta.total_seconds() // 60))
    if minutes < 60:
        return f"in {minutes} min"
    if minutes < 60 * 36:
        return f"in {minutes // 60} h"
    return f"in {minutes // 1440} Tagen"


# ---- exercises ------------------------------------------------------------------------


async def _present(update: Update, context: ContextTypes.DEFAULT_TYPE, ex: Exercise,
                   next_cb: str, intro: str = "") -> None:
    rt = _rt(context)
    payload = rt.repo.exercise(ex.exercise_id)["payload"]
    payload["next"] = next_cb
    with rt.db.tx() as conn:
        import json

        conn.execute("UPDATE exercises SET payload_json=? WHERE exercise_id=?",
                     (json.dumps(payload, ensure_ascii=False), ex.exercise_id))
    text = (intro + "\n\n" if intro else "") + views.exercise_text(ex)
    message = await _reply(update, context, text, views.exercise_keyboard(ex))
    rt.repo.set_exercise_message(ex.exercise_id, message.message_id)
    if ex.typed:
        rt.repo.set_state(AWAITING_KEY, f"{ex.exercise_id}|{iso(utcnow())}")
    else:
        rt.repo.set_state(AWAITING_KEY, None)


async def _next_exercise(update: Update, context: ContextTypes.DEFAULT_TYPE, cb: str) -> None:
    rt = _rt(context)
    eng: LearningEngine = rt.engine
    allow_llm = rt.llm_available("exercise")
    ex: Exercise | None = None
    empty = "🎉 Gerade nichts zu üben. Hol dir ein neues Wort!"
    if cb == "n:ex":
        ex = eng.next_exercise(allow_llm=allow_llm)
    elif cb == "n:rev":
        ex = eng.next_exercise(review=True, allow_llm=allow_llm)
        empty = "✅ Keine Wiederholungen fällig. Gut gemacht!"
    elif cb == "n:conn":
        ex = eng.connector_exercise()
    elif cb.startswith("n:t:"):
        kind = cb[4:]
        ex = eng.exercise_of_type(kind, allow_llm=allow_llm)
        empty = {
            "recall": "✍️ Aktiver Abruf kommt, sobald du Wörter in den Stufen A–C sicher "
                      "beherrschst. Übe erst mit Optionen!",
            "sentence": "🗣 Satzbildung kommt nach dem aktiven Abruf"
                        + ("" if allow_llm else " (und braucht die KI, deren Tageslimit erreicht ist)")
                        + ".",
            "matching": "🔀 Zum Zuordnen brauchst du mindestens 4 gelernte Wörter.",
        }.get(kind, "Dafür gibt es gerade kein passendes Wort.")
    elif cb.startswith("g:q:"):
        ex = eng.grammar_exercise(cb[4:])
    elif cb == "n:ai":
        if not allow_llm:
            await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone),
                         views.back())
            return
        try:
            async with _typing(context, update.effective_chat.id):
                ex, _model = await rt.services.personal_exercise()
        except BudgetExhausted:
            await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone),
                         views.back())
            return
        except LLMError as exc:
            logger.warning("Personal exercise failed: %s", exc)
            await _reply(update, context, "🤖 Die KI ist gerade nicht erreichbar. Hier eine "
                         "Übung ohne KI:", None)
            ex = eng.next_exercise(allow_llm=False)
    if ex is None:
        markup = views.back([[views.B("✨ Neues Wort", callback_data="v:new"),
                              views.B("🎯 Übungen", callback_data="m:ex")]])
        await _reply(update, context, empty, markup)
        return
    next_cb = cb if cb != "n:ai" else "n:ai"
    await _present(update, context, ex, next_cb)


async def _answer_choice(update: Update, context: ContextTypes.DEFAULT_TYPE, exercise_id: str,
                         action: str) -> None:
    rt = _rt(context)
    query = update.callback_query
    record = rt.repo.exercise(exercise_id)
    if record is None:
        await query.answer("Diese Übung gibt es nicht mehr.")
        return
    payload = record["payload"]
    ex = LearningEngine.render(exercise_id, payload, record["stage"], record["vocab_id"])
    next_cb = payload.get("next", "n:ex")
    if action == "h":
        await query.answer()
        await _edit_or_send(update, context, views.exercise_text(ex, show_hint=True),
                            views.exercise_keyboard(ex, hint_used=True))
        return
    if record["status"] != "open":
        await query.answer("Schon beantwortet ✔️")
        return
    today = _today(rt)
    if action == "s":
        grade = rt.engine.skip(exercise_id, today)
    else:
        grade = rt.engine.grade_choice(exercise_id, int(action), today)
    if grade is None:
        await query.answer()
        return
    await query.answer("✅" if grade.correct else "❌")
    if ex.typed:
        rt.repo.set_state(AWAITING_KEY, None)
    text = views.grade_text(grade, prefix=views.exercise_text(ex))
    await _edit_or_send(update, context, text, views.next_keyboard(next_cb, grade.vocab_id))


async def _answer_typed(update: Update, context: ContextTypes.DEFAULT_TYPE, exercise_id: str,
                        text: str) -> bool:
    """Returns False if the awaited exercise is gone (message goes to the tutor instead)."""
    rt = _rt(context)
    record = rt.repo.exercise(exercise_id)
    rt.repo.set_state(AWAITING_KEY, None)
    if record is None or record["status"] != "open":
        return False
    payload = record["payload"]
    today = _today(rt)
    next_cb = payload.get("next", "n:ex")
    if record["exercise_type"] == "recall":
        grade = rt.engine.grade_typed(exercise_id, text, today)
        await _reply(update, context, views.grade_text(grade),
                     views.next_keyboard(next_cb, grade.vocab_id))
        return True
    # Stage E: free sentence, corrected by the LLM.
    vocab = rt.repo.vocab(record["vocab_id"])
    if vocab is None:
        return False
    if not rt.llm_available("correction"):
        rt.repo.set_state(AWAITING_KEY, f"{exercise_id}|{iso(utcnow())}")
        await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone)
                     + "\n\nDein Satz bleibt offen – du kannst ihn morgen nochmal senden.",
                     views.back())
        return True
    try:
        async with _typing(context, update.effective_chat.id):
            grade, ev, _lines = await rt.services.grade_sentence(exercise_id, vocab, text, today)
    except BudgetExhausted:
        rt.repo.set_state(AWAITING_KEY, f"{exercise_id}|{iso(utcnow())}")
        await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone),
                     views.back())
        return True
    except LLMError as exc:
        logger.warning("Sentence evaluation failed: %s", exc)
        rt.repo.set_state(AWAITING_KEY, f"{exercise_id}|{iso(utcnow())}")
        await _reply(update, context, "🤖 Die KI ist gerade nicht erreichbar. Schick den Satz "
                     "gleich nochmal.", views.back())
        return True
    if grade is None:
        return False
    correct = grade.correct
    feedback_lines = []
    if not ev.correct or ev.corrected.strip() != text.strip():
        feedback_lines.append(f"✏️ <b>Korrektur:</b> {e(ev.corrected)}")
    feedback_lines.append(e(ev.explanation))
    if ev.better_version and ev.better_version.strip() != ev.corrected.strip():
        feedback_lines.append(f"💬 <b>Natürlicher:</b> {e(ev.better_version)}")
    head = "✅ <b>Sehr gut!</b>" if correct else "🔧 <b>Fast – schau dir die Korrektur an.</b>"
    if grade.duplicate:
        head = "<i>(Schon bewertet.)</i>"
    body = [head, *feedback_lines]
    if grade.stage_after > grade.stage_before:
        body.append(f"⬆️ Neue Stufe: <b>{e(STAGE_NAMES[grade.stage_after])}</b>")
    await _reply(update, context, "\n".join(body), views.next_keyboard(next_cb, grade.vocab_id))
    return True


# ---- free text ------------------------------------------------------------------------------


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    text = (update.message.text or "").strip()
    if not text:
        return
    awaiting = rt.repo.get_state(AWAITING_KEY)
    if awaiting:
        exercise_id, _, since = awaiting.partition("|")
        started = parse_iso(since)
        fresh = started is not None and utcnow() - started <= AWAITING_MAX_AGE
        if fresh and await _answer_typed(update, context, exercise_id, text):
            return
        rt.repo.set_state(AWAITING_KEY, None)
    await _tutor(update, context, text)


async def _tutor(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    rt = _rt(context)
    if not rt.llm_available("tutor"):
        await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone),
                     views.main_menu())
        return
    try:
        async with _typing(context, update.effective_chat.id):
            reply = await rt.tutor.handle(text[:2000], _today(rt))
    except BudgetExhausted:
        await _reply(update, context, views.budget_exhausted_text(rt.repo.settings().timezone),
                     views.main_menu())
        return
    except LLMAuthError:
        logger.error("OpenRouter refused the API key")
        await _reply(update, context, "🤖 Die KI ist falsch konfiguriert (API-Schlüssel). "
                     "Alles andere funktioniert weiter.", views.main_menu())
        return
    except LLMError as exc:
        logger.warning("Tutor failed: %s", exc)
        await _reply(update, context, "🤖 Die KI-Modelle sind gerade überlastet. Versuch es "
                     "gleich nochmal – Übungen und Karteikarten funktionieren weiter.",
                     views.main_menu())
        return
    logger.info("Tutor reply by %s (%d request(s), tools=%s)", reply.model, reply.requests,
                reply.tools)
    if reply.text:
        await _reply(update, context, views.safe_markdownish(reply.text))
    if reply.exercise is not None:
        await _present(update, context, reply.exercise, "n:ex")
    if reply.new_word_requested:
        result = await _notifier(context).deliver_manual()
        if result.status not in ("delivered", "uncertain"):
            await _reply(update, context, "Gerade ist kein neues Wort im Vorrat.")


# ---- callbacks ------------------------------------------------------------------------------


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    query = update.callback_query
    data = query.data or ""
    parts = data.split(":")
    head = parts[0]
    try:
        if head == "m":
            await query.answer()
            await _show_section(update, context, parts[1])
        elif head == "n":
            await query.answer()
            await _next_exercise(update, context, data)
        elif head == "x" and len(parts) == 3:
            await _answer_choice(update, context, parts[1], parts[2])
        elif head == "w":
            await _word_action(update, context, parts[1], int(parts[2]))
        elif head == "sv":
            await query.answer()
            vocab = rt.repo.vocab(int(parts[1]))
            if vocab:
                p = rt.repo.progress(vocab.id)
                header = f"📖 Wort · {STAGE_NAMES[p.stage]}"
                await context.bot.send_message(
                    _chat_id(rt), views.word_card(vocab, header=header), parse_mode=HTML,
                    reply_markup=_word_markup(rt, vocab.id),
                )
        elif head == "c":
            await _card_action(update, context, parts)
        elif head == "v":
            await query.answer()
            if parts[1] == "new":
                result = await _notifier(context).deliver_manual()
                if result.status == "reserve_empty":
                    await _reply(update, context, "📭 Der Vorrat ist gerade leer. Neue Wörter "
                                 "werden im Hintergrund erstellt.", views.back())
            elif parts[1] == "today":
                await _show_today(update, context)
            elif parts[1] == "list":
                words = rt.repo.delivered_vocab(15)
                rows = [[views.B(f"{v.headword} – {v.meaning}"[:50], callback_data=f"sv:{v.id}")]
                        for v in words]
                await _edit_or_send(update, context, "🗂 <b>Letzte Wörter</b>", views.back(rows))
        elif head == "g":
            await query.answer()
            if parts[1] == "q":
                await _next_exercise(update, context, data)
            else:
                topic = GRAMMAR_BY_KEY.get(parts[1])
                if topic:
                    lang = rt.repo.settings().explanation_language
                    body = topic.explanation_en if lang == "en" else topic.explanation_de
                    await _edit_or_send(update, context, f"📝 <b>{e(topic.title)}</b>\n\n{e(body)}",
                                        views.grammar_topic_keyboard(topic.key))
        elif head == "s":
            await _settings_action(update, context, parts)
        else:
            await query.answer()
    except (ValueError, IndexError):
        logger.info("Ignored malformed callback data")
        with contextlib.suppress(TelegramError):
            await query.answer()


async def _word_action(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str,
                       vocab_id: int) -> None:
    rt = _rt(context)
    query = update.callback_query
    vocab = rt.repo.vocab(vocab_id)
    if vocab is None:
        await query.answer("Wort nicht gefunden.")
        return
    if action == "say":
        await query.answer("🔊")
        await _send_pronunciation(update, context, vocab)
    elif action == "more":
        await query.answer()
        # Cached explanations cost nothing; without budget the service falls back offline.
        async with _typing(context, update.effective_chat.id):
            text, _source = await rt.services.explain(vocab)
        rt.repo.record_exposure(vocab.id, "explanation")
        await _reply(update, context, text)
    elif action == "ok":
        first = rt.repo.set_understood(vocab.id)
        await query.answer("👍 Super! Ich frage dich bald danach." if first else "Schon markiert ✔️")
        with contextlib.suppress(BadRequest):
            await query.edit_message_reply_markup(_word_markup(rt, vocab.id))
    elif action == "rep":
        rt.repo.mark_due_now(vocab.id)
        await query.answer("🔁 Kommt in deine nächste Wiederholung.")
    elif action == "save":
        saved = rt.repo.toggle_saved(vocab.id)
        await query.answer("⭐ Gespeichert" if saved else "Nicht mehr gespeichert")
        with contextlib.suppress(BadRequest):
            await query.edit_message_reply_markup(_word_markup(rt, vocab.id))
    elif action == "test":
        await query.answer()
        ex = rt.engine.build_for_word(vocab, rt.repo.progress(vocab.id), allow_llm=False)
        await _present(update, context, ex, "n:ex")
    else:
        await query.answer()


async def _send_pronunciation(update: Update, context: ContextTypes.DEFAULT_TYPE,
                              vocab: Vocab) -> None:
    rt = _rt(context)
    from deutsch_lehrer.audio import TTSUnavailable

    text = f"{vocab.headword}. {vocab.example}"
    file_key = f"tg_audio:{rt.pronouncer.path_for(text).stem}"
    file_id = rt.repo.get_state(file_key)
    try:
        if file_id:
            await context.bot.send_audio(_chat_id(rt), file_id, title=vocab.headword)
            return
        path = await rt.pronouncer.audio(text)
        with path.open("rb") as fh:
            message = await context.bot.send_audio(_chat_id(rt), fh, title=vocab.headword,
                                                   performer="Deutsch-Lehrer",
                                                   filename=f"{vocab.lemma}.mp3")
        if message.audio:
            rt.repo.set_state(file_key, message.audio.file_id)
        rt.repo.record_exposure(vocab.id, "audio")
    except TTSUnavailable as exc:
        await _reply(update, context, f"🔇 {e(str(exc))} Versuch es später nochmal.")


async def _card_action(update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]) -> None:
    rt = _rt(context)
    query = update.callback_query
    vocab = rt.repo.vocab(int(parts[2]))
    if vocab is None:
        await query.answer()
        return
    if parts[1] == "flip":
        await query.answer()
        rt.repo.record_exposure(vocab.id, "flashcard")
        await _edit_or_send(update, context, views.flashcard_back(vocab),
                            views.flashcard_rating_keyboard(vocab.id))
    elif parts[1] == "r" and len(parts) == 4 and parts[3] in {"again", "hard", "good", "easy"}:
        await query.answer("Gespeichert")
        stage = rt.engine.rate_flashcard(vocab.id, parts[3], _today(rt))
        due = rt.repo.progress(vocab.id).due
        text = (views.flashcard_back(vocab).rsplit("\n", 1)[0]
                + f"\n<i>Bewertet: {parts[3]} · nächste Wiederholung {_due_label(due)} · "
                  f"{e(STAGE_NAMES[stage])}</i>")
        await _edit_or_send(update, context, text, views.back(
            [[views.B("🃏 Nächste Karte", callback_data="m:cards")]]))
    else:
        await query.answer()


async def _settings_action(update: Update, context: ContextTypes.DEFAULT_TYPE,
                           parts: list[str]) -> None:
    rt = _rt(context)
    query = update.callback_query
    s = rt.repo.settings()
    kind = parts[1]
    if kind == "menu":
        await query.answer()
        await _edit_or_send(update, context, views.settings_text(s),
                            views.settings_choice(parts[2], s))
        return
    value: object
    key: str
    try:
        if kind == "target":
            key, value = "daily_target", int(parts[2])
        elif kind == "int":
            key, value = "interval_minutes", int(parts[2])
        elif kind in ("start", "end"):
            key, value = f"{kind}_time", ":".join(parts[2:4])
        elif kind == "tz":
            key, value = "timezone", views.TIMEZONES[int(parts[2])]
        elif kind == "lvl":
            key, value = "level", parts[2]
        elif kind == "lang":
            key, value = "explanation_language", parts[2]
        elif kind == "focus":
            key, value = "focus", parts[2]
        elif kind == "top":
            topic = TOPICS[int(parts[2])]
            topics = list(s.topics)
            if topic in topics:
                if len(topics) == 1:
                    await query.answer("Mindestens ein Thema bleibt aktiv.")
                    return
                topics.remove(topic)
            else:
                topics.append(topic)
            key, value = "topics", topics
        elif kind in ("pause", "resume"):
            key, value = "paused", kind == "pause"
        elif kind == "rem":
            key, value = "review_reminders", not s.review_reminders
        else:
            await query.answer()
            return
        s = rt.repo.update_setting(key, value)
    except (ValueError, KeyError) as exc:
        await query.answer(f"⚠️ {str(exc).splitlines()[0][:150]}", show_alert=True)
        return
    await query.answer("✅ Gespeichert – gilt sofort")
    submenu = {"target": "target", "int": "int", "start": "start", "end": "end", "tz": "tz",
               "lvl": "lvl", "focus": "focus", "top": "top"}.get(kind)
    markup = views.settings_choice(submenu, s) if submenu else views.settings_menu(s)
    await _edit_or_send(update, context, views.settings_text(s), markup)


# ---- jobs -----------------------------------------------------------------------------------


async def job_tick(context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    try:
        result = await _notifier(context).tick()
        if result.status == "reserve_empty":
            context.job_queue.run_once(job_refill, 1)
            today = _today(rt).isoformat()
            if rt.repo.get_state("reserve_empty_notice") != today:
                rt.repo.set_state("reserve_empty_notice", today)
                reason = ("mein KI-Tageslimit ist erreicht" if not rt.llm_available("generation")
                          else "die KI-Modelle sind gerade überlastet")
                await context.bot.send_message(
                    _chat_id(rt),
                    f"📭 Gerade ist kein neues Wort vorbereitet – {reason}. Sobald neue Wörter "
                    "da sind, geht es automatisch weiter. Übungen, Karteikarten und "
                    "Wiederholung funktionieren normal.",
                    reply_markup=views.back([[views.B("🔄 Wiederholen", callback_data="n:rev")]]),
                )
        await _review_reminder(context, rt)
    except Exception:
        logger.exception("Notification tick failed")


async def _review_reminder(context: ContextTypes.DEFAULT_TYPE, rt: Runtime) -> None:
    s = rt.repo.settings()
    if s.paused or not s.review_reminders:
        return
    now_local = utcnow().astimezone(s.tz)
    today = now_local.date().isoformat()
    remind_at = datetime.combine(now_local.date(),
                                 datetime.strptime(s.review_reminder_time, "%H:%M").time(),
                                 tzinfo=s.tz)
    if not remind_at <= now_local <= remind_at + timedelta(minutes=10):
        return
    if rt.repo.get_state("last_review_reminder") == today:
        return
    rt.repo.set_state("last_review_reminder", today)
    due = len(rt.repo.due_vocab(limit=100))
    if due == 0:
        return
    await context.bot.send_message(
        _chat_id(rt), f"🔄 <b>Wiederholung</b>\n\n{due} Wörter sind heute fällig. "
        "Ein paar Minuten reichen!", parse_mode=HTML,
        reply_markup=views.back([[views.B("🔄 Jetzt wiederholen", callback_data="n:rev")]]),
    )


async def job_refill(context: ContextTypes.DEFAULT_TYPE) -> None:
    rt = _rt(context)
    lock: asyncio.Lock = context.application.bot_data["refill_lock"]
    if lock.locked():
        return
    async with lock:
        try:
            added = await rt.generator.refill(max_batches=2)
            if added:
                logger.info("Reserve refilled with %d items (now %d)", added, rt.repo.reserve_count())
        except Exception:
            logger.exception("Reserve refill failed")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    if isinstance(error, Conflict):
        logger.critical(
            "Telegram 409 Conflict: another process is polling this bot. Stopping. "
            "Use TELEGRAM_DEV_BOT_TOKEN (--dev) for local testing."
        )
        context.application.stop_running()
        return
    logger.error("Unhandled error: %s: %s", type(error).__name__, error)


# ---- application ----------------------------------------------------------------------------


def build_application(rt: Runtime, token: str, *, send_setup_test: bool = True) -> Application:
    application = (
        ApplicationBuilder()
        .token(token)
        .concurrent_updates(False)
        .post_init(lambda app: _post_init(app, send_setup_test))
        .post_shutdown(_post_shutdown)
        .build()
    )
    application.bot_data["rt"] = rt
    application.bot_data["refill_lock"] = asyncio.Lock()

    async def send(vocab: Vocab, header: str) -> int:
        return await send_word(application.bot, rt, vocab, header)

    application.bot_data["notifier"] = Notifier(rt.repo, send)

    application.add_handler(TypeHandler(Update, authorize), group=-1)
    handlers = {
        "start": cmd_start, "help": cmd_help, "app": cmd_app, "learn": cmd_learn, "review": cmd_review,
        "today": cmd_today, "progress": cmd_progress, "settings": cmd_settings,
        "pause": cmd_pause, "resume": cmd_resume,
    }
    for name, fn in handlers.items():
        application.add_handler(CommandHandler(name, fn))
    application.add_handler(CallbackQueryHandler(on_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    application.add_error_handler(on_error)

    jq = application.job_queue
    jq.run_repeating(job_tick, interval=30, first=5, name="tick")
    jq.run_repeating(job_refill, interval=20 * 60, first=20, name="refill")
    return application


async def _post_init(application: Application, send_setup_test: bool) -> None:
    rt: Runtime = application.bot_data["rt"]
    recovered = rt.repo.recover_inflight()
    if recovered:
        logger.warning("%d notification(s) were mid-send at shutdown; marked uncertain", recovered)
    await application.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
    if rt.settings.miniapp_url:
        try:
            await application.bot.set_chat_menu_button(
                chat_id=_chat_id(rt),
                menu_button=MenuButtonWebApp("Lernen", WebAppInfo(rt.settings.miniapp_url)),
            )
        except TelegramError as exc:
            logger.warning("Could not set the Mini App menu button: %s", exc)
    me = await application.bot.get_me()
    logger.info("Bot @%s ready; reserve %d; budget %s", me.username, rt.repo.reserve_count(),
                rt.budget.summary()["used"])
    if send_setup_test:
        if rt.repo.reserve_count() == 0:
            await rt.generator.refill(max_batches=1)
        result = await application.bot_data["notifier"].send_setup_test()
        logger.info("Setup test notification: %s", result.status)


async def _post_shutdown(application: Application) -> None:
    rt: Runtime = application.bot_data["rt"]
    await rt.aclose()
