"""Telegram message formatting (HTML, always escaped) and inline keyboards."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from telegram import InlineKeyboardButton as B
from telegram import InlineKeyboardMarkup as K

from deutsch_lehrer.learning.content import CONNECTORS, GRAMMAR
from deutsch_lehrer.learning.engine import Exercise, Grade
from deutsch_lehrer.storage.repo import (
    STAGE_NAMES,
    TOPIC_SHORT,
    TOPICS,
    UserSettings,
    Vocab,
)

e = html.escape

TIMEZONES = (
    "Europe/Berlin", "Europe/Vienna", "Europe/Zurich", "Europe/London",
    "Asia/Karachi", "Asia/Dubai", "America/New_York", "UTC",
)
START_TIMES = ("06:00", "07:00", "08:00", "09:00", "10:00")
END_TIMES = ("16:00", "17:30", "19:00", "20:00", "22:00")


def safe_markdownish(text: str) -> str:
    """Escape model text, then allow **bold** only."""
    escaped = e(text)
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)


# ---- word card -------------------------------------------------------------------------


def word_card(v: Vocab, *, header: str) -> str:
    head = f"🇩🇪 <b>{e(v.headword)}</b>"
    extras = []
    if v.category == "noun" and v.plural and v.plural not in ("-",):
        extras.append(f"Pl. {v.plural}")
    if v.prepositions:
        extras.append(f"+ {v.prepositions}" + (f" ({v.cases})" if v.cases else ""))
    if extras:
        head += f"  <i>{e(' · '.join(extras))}</i>"
    lines = [
        f"<b>{e(header)}</b>",
        "",
        head,
        f"🇬🇧 {e(v.meaning)}",
        "",
        f"<i>{e(v.example)}</i>",
        "",
        e(v.translation),
    ]
    tip = v.collocation or (v.grammar if v.category in ("connector",) else "")
    if tip:
        label = "Collocation" if v.collocation else "Wortstellung"
        lines += ["", f"💡 {label}: {e(tip)}"]
    return "\n".join(lines)


def word_keyboard(vocab_id: int, *, understood: bool = False, saved: bool = False,
                  tts: bool = True) -> K:
    row1 = [B("📖 Mehr erfahren", callback_data=f"w:more:{vocab_id}")]
    if tts:
        row1.insert(0, B("🔊 Aussprache", callback_data=f"w:say:{vocab_id}"))
    return K([
        row1,
        [
            B("✅ Verstanden" + (" ✓" if understood else ""), callback_data=f"w:ok:{vocab_id}"),
            B("🔁 Wiederholen", callback_data=f"w:rep:{vocab_id}"),
            B("⭐ Gespeichert" if saved else "⭐ Speichern", callback_data=f"w:save:{vocab_id}"),
        ],
    ])


# ---- menus -----------------------------------------------------------------------------


def main_menu() -> K:
    return K([
        [B("📚 Wortschatz", callback_data="m:vocab"), B("🃏 Smart Flashcards", callback_data="m:cards")],
        [B("🔗 Konnektoren", callback_data="m:conn"), B("📝 Grammatik", callback_data="m:gram")],
        [B("💬 KI-Lehrer", callback_data="m:tutor"), B("🎯 Übungen", callback_data="m:ex")],
        [B("🔄 Wiederholung", callback_data="m:rev"), B("📊 Fortschritt", callback_data="m:prog")],
        [B("⭐ Gespeicherte Wörter", callback_data="m:saved"), B("⚙️ Einstellungen", callback_data="m:set")],
    ])


def back(extra: list[list[B]] | None = None) -> K:
    return K([*(extra or []), [B("🏠 Menü", callback_data="m:home")]])


def vocab_menu() -> K:
    return back([
        [B("✨ Neues Wort jetzt", callback_data="v:new")],
        [B("📅 Heutige Wörter", callback_data="v:today"), B("🗂 Letzte Wörter", callback_data="v:list")],
    ])


def exercise_menu(llm_available: bool) -> K:
    rows = [
        [B("🎯 Passende Übung", callback_data="n:ex")],
        [B("🔤 Bedeutung", callback_data="n:t:mc_meaning"), B("🧩 Lückentext", callback_data="n:t:cloze")],
        [B("📌 Artikel", callback_data="n:t:article"), B("🔀 Zuordnen", callback_data="n:t:matching")],
        [B("✍️ Abruf (tippen)", callback_data="n:t:recall"), B("🔗 Konnektor", callback_data="n:conn")],
    ]
    if llm_available:
        rows.append([B("🗣 Satz bilden (KI)", callback_data="n:t:sentence"),
                     B("🤖 Persönliche KI-Übung", callback_data="n:ai")])
    return back(rows)


def grammar_menu() -> K:
    rows = [[B(g.title, callback_data=f"g:{g.key}")] for g in GRAMMAR]
    return back(rows)


def grammar_topic_keyboard(key: str) -> K:
    return back([[B("✏️ Quiz", callback_data=f"g:q:{key}"),
                  B("💬 Frage stellen", callback_data="m:tutor")],
                 [B("📝 Andere Themen", callback_data="m:gram")]])


def connectors_text() -> str:
    lines = ["🔗 <b>Konnektoren (B2)</b>", ""]
    for c in CONNECTORS:
        lines.append(f"• <b>{e(c.word)}</b> – {e(c.meaning)} <i>({e(c.kind)})</i>")
    return "\n".join(lines)


def connectors_keyboard() -> K:
    return back([[B("✏️ Konnektor-Übung", callback_data="n:conn")]])


def settings_text(s: UserSettings, paused_note: str = "") -> str:
    topics = ", ".join(TOPIC_SHORT[t] for t in s.topics)
    return "\n".join([
        "⚙️ <b>Einstellungen</b>",
        "",
        f"📚 Neue Wörter pro Tag: <b>{s.daily_target}</b>",
        f"⏱ Intervall: <b>{s.interval_minutes} min</b>",
        f"🕗 Lernzeit: <b>{s.start_time}–{s.end_time}</b>",
        f"🌍 Zeitzone: <b>{e(s.timezone)}</b>",
        f"🎚 Niveau: <b>{s.level}</b>",
        f"🗣 Erklärungen: <b>{'Englisch' if s.explanation_language == 'en' else 'Deutsch'}</b>",
        f"🎯 Schwerpunkt: <b>{ {'vocabulary': 'Wortschatz', 'grammar': 'Grammatik', 'balanced': 'ausgewogen'}[s.focus] }</b>",
        f"🗂 Themen: {e(topics)}",
        f"🔔 Benachrichtigungen: <b>{'pausiert' if s.paused else 'aktiv'}</b>",
        (f"🔄 Wiederholungs-Erinnerung: <b>{'an' if s.review_reminders else 'aus'}"
         f"{' um ' + s.review_reminder_time if s.review_reminders else ''}</b>"),
        paused_note,
    ]).strip()


def settings_menu(s: UserSettings) -> K:
    return back([
        [B("📚 Wörter/Tag", callback_data="s:menu:target"), B("⏱ Intervall", callback_data="s:menu:int")],
        [B("🕗 Beginn", callback_data="s:menu:start"), B("🕔 Ende", callback_data="s:menu:end")],
        [B("🌍 Zeitzone", callback_data="s:menu:tz"), B("🎚 Niveau", callback_data="s:menu:lvl")],
        [B("🗂 Themen", callback_data="s:menu:top"), B("🎯 Schwerpunkt", callback_data="s:menu:focus")],
        [B("🗣 Erklärungen: " + ("EN → DE" if s.explanation_language == "en" else "DE → EN"),
           callback_data="s:lang:" + ("de" if s.explanation_language == "en" else "en"))],
        [B("▶️ Fortsetzen" if s.paused else "⏸ Pausieren",
           callback_data="s:resume" if s.paused else "s:pause"),
         B("🔄 Erinnerung " + ("aus" if s.review_reminders else "an"), callback_data="s:rem")],
    ])


def settings_choice(kind: str, s: UserSettings) -> K:
    def mark(label: str, active: bool) -> str:
        return f"• {label} •" if active else label

    rows: list[list[B]]
    if kind == "target":
        rows = [[B(mark(str(n), s.daily_target == n), callback_data=f"s:target:{n}")
                 for n in (10, 15, 20, 30)]]
    elif kind == "int":
        rows = [[B(mark(f"{n} min", s.interval_minutes == n), callback_data=f"s:int:{n}")
                 for n in (15, 30, 45, 60)]]
    elif kind == "start":
        rows = [[B(mark(t, s.start_time == t), callback_data=f"s:start:{t}") for t in START_TIMES]]
    elif kind == "end":
        rows = [[B(mark(t, s.end_time == t), callback_data=f"s:end:{t}") for t in END_TIMES]]
    elif kind == "tz":
        rows = [[B(mark(tz, s.timezone == tz), callback_data=f"s:tz:{i}")]
                for i, tz in enumerate(TIMEZONES)]
    elif kind == "lvl":
        rows = [[B(mark(lv, s.level == lv), callback_data=f"s:lvl:{lv}") for lv in ("B1", "B2", "C1")]]
    elif kind == "focus":
        rows = [[B(mark("Wortschatz", s.focus == "vocabulary"), callback_data="s:focus:vocabulary"),
                 B(mark("Ausgewogen", s.focus == "balanced"), callback_data="s:focus:balanced"),
                 B(mark("Grammatik", s.focus == "grammar"), callback_data="s:focus:grammar")]]
    elif kind == "top":
        rows = [[B(("✅ " if t in s.topics else "▫️ ") + TOPIC_SHORT[t], callback_data=f"s:top:{i}")]
                for i, t in enumerate(TOPICS)]
    else:
        rows = []
    rows.append([B("⬅️ Einstellungen", callback_data="m:set")])
    return K(rows)


# ---- exercises -------------------------------------------------------------------------


def exercise_text(ex: Exercise, *, show_hint: bool = False) -> str:
    stage = STAGE_NAMES.get(ex.stage, "")
    text = f"<i>{e(stage)}</i>\n\n{ex.prompt}" if ex.vocab_id else ex.prompt
    if ex.typed:
        text += "\n\n<i>✍️ Antworte einfach mit einer Nachricht.</i>"
    if show_hint and ex.hint:
        text += f"\n\n💡 {e(ex.hint)}"
    return text


def exercise_keyboard(ex: Exercise, *, hint_used: bool = False) -> K:
    rows: list[list[B]] = []
    if ex.options:
        long = any(len(o) > 22 for o in ex.options)
        buttons = [B(o[:60], callback_data=f"x:{ex.exercise_id}:{i}") for i, o in enumerate(ex.options)]
        rows += [[b] for b in buttons] if long else [buttons[:2], buttons[2:]]
    extra = []
    if ex.hint and not hint_used:
        extra.append(B("💡 Hinweis", callback_data=f"x:{ex.exercise_id}:h"))
    extra.append(B("🤷 Weiß nicht", callback_data=f"x:{ex.exercise_id}:s"))
    rows.append(extra)
    return K([r for r in rows if r])


def grade_text(grade: Grade, *, prefix: str = "") -> str:
    if grade.duplicate:
        return prefix + "\n\n<i>(Schon beantwortet.)</i>"
    if grade.correct:
        head = "✅ <b>Richtig!</b>" if grade.rating != "hard" else "✅ <b>Fast perfekt!</b>"
    else:
        head = f"❌ <b>Noch nicht.</b> Richtig: <b>{e(grade.expected)}</b>"
    parts = [prefix, "", head] if prefix else [head]
    if grade.feedback:
        parts.append(grade.feedback if "<" in grade.feedback else e(grade.feedback))
    if grade.vocab_id is not None and grade.stage_after > grade.stage_before:
        parts.append(f"⬆️ Neue Stufe: <b>{e(STAGE_NAMES[grade.stage_after])}</b>")
    return "\n".join(p for p in parts if p is not None)


def next_keyboard(next_cb: str = "n:ex", vocab_id: int | None = None) -> K:
    row = [B("➡️ Weiter", callback_data=next_cb)]
    if vocab_id is not None:
        row.append(B("📖 Wort ansehen", callback_data=f"sv:{vocab_id}"))
    return back([row])


# ---- flashcards ----------------------------------------------------------------------


def flashcard_front(v: Vocab, due: bool) -> str:
    tag = "🔄 fällig" if due else "🃏 Karte"
    return f"<i>{tag}</i>\n\n🇩🇪 <b>{e(v.headword)}</b>\n\n<i>Weißt du die Bedeutung? Dann umdrehen.</i>"


def flashcard_back(v: Vocab) -> str:
    return "\n".join([
        f"🇩🇪 <b>{e(v.headword)}</b>",
        f"🇬🇧 {e(v.meaning)}",
        "",
        f"<i>{e(v.example)}</i>",
        e(v.translation),
        "",
        "Wie gut wusstest du es?",
    ])


def flashcard_front_keyboard(vocab_id: int) -> K:
    return back([[B("🔄 Umdrehen", callback_data=f"c:flip:{vocab_id}"),
                  B("🔊", callback_data=f"w:say:{vocab_id}")]])


def flashcard_rating_keyboard(vocab_id: int) -> K:
    return K([
        [B("😵 Nochmal", callback_data=f"c:r:{vocab_id}:again"),
         B("😐 Schwer", callback_data=f"c:r:{vocab_id}:hard")],
        [B("🙂 Gut", callback_data=f"c:r:{vocab_id}:good"),
         B("😎 Leicht", callback_data=f"c:r:{vocab_id}:easy")],
    ])


# ---- progress --------------------------------------------------------------------------


def progress_text(s: dict[str, Any], budget: dict[str, Any]) -> str:
    stages = s["stages"]
    stage_lines = [f"  {e(STAGE_NAMES[k])}: {stages.get(k, 0)}" for k in sorted(STAGE_NAMES)]
    lines = [
        "📊 <b>Fortschritt</b>",
        "",
        f"🔥 Serie: <b>{s['streak']}</b> Tag(e)",
        f"📅 Heute: {s['today_new']} neue Wörter · {s['today_exercises']} Übungen",
        "",
        (f"👀 Gesehen: <b>{s['encountered']}</b> · 🏋️ Geübt: <b>{s['practised']}</b> · "
         f"🏆 Gefestigt: <b>{s['mastered']}</b>"),
        f"🔄 Fällig: {s['due']} · ⭐ Gespeichert: {s['saved']}",
        f"🎯 Trefferquote: {s['accuracy']:.0%} bei {s['exercises']} Übungen",
        "",
        "<b>Stufen</b>",
        *stage_lines,
    ]
    if s["topics"]:
        lines += ["", "<b>Themen</b>"]
        for topic, n, ok in s["topics"]:
            lines.append(f"  {e(topic[:40])}: {ok}/{n}")
    if s["mistakes"]:
        lines += ["", "<b>Häufige Fehler</b>"]
        for m in s["mistakes"]:
            lines.append(f"  • {e(m['category'])}: {e(m['description'][:80])} (×{m['count']})")
    lines += [
        "",
        f"🤖 KI heute: {budget['used']}/{budget['budget']} Anfragen · Vorrat: {s['reserve']} Wörter",
    ]
    return "\n".join(lines)


def budget_exhausted_text(tz_name: str) -> str:
    from zoneinfo import ZoneInfo

    now = datetime.now(UTC)
    reset = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    local = reset.astimezone(ZoneInfo(tz_name)).strftime("%H:%M")
    return (
        "⏳ <b>Mein KI-Tageslimit ist erreicht.</b>\n\n"
        "Alles ohne KI funktioniert weiter: Wörter, Karteikarten, Übungen, Konnektoren, "
        f"Grammatik und Wiederholung. Die KI ist ab {local} Uhr wieder da."
    )


HELP_TEXT = """🇩🇪 <b>Deutsch-Lehrer</b> – dein B2-Tutor

/start – Hauptmenü
/app – Lern-App (Lektionen, Karteikarten)
/learn – passende Übung
/review – fällige Wiederholungen
/today – heutige Wörter
/progress – Fortschritt
/settings – Einstellungen
/pause · /resume – Benachrichtigungen
/help – diese Hilfe

Schreib mir einfach eine Nachricht für den 💬 KI-Lehrer: Fragen, Sätze zur Korrektur, \
„Gib mir eine Übung zu Relativsätzen“ …"""
