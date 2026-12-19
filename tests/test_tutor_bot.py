"""Telegram handlers with a mocked bot: authorization, menus, exercises, settings, security."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from telegram.ext import ApplicationHandlerStop

from deutsch_lehrer.logsafe import RedactingFilter, redact
from deutsch_lehrer.notify.notifier import Notifier
from deutsch_lehrer.runtime import build_runtime
from deutsch_lehrer.single_instance import AlreadyRunningError, InstanceLock
from deutsch_lehrer.tg import app as bot
from tests.conftest import FAKE_KEY, FAKE_TOKEN, FakeOpenAI, add_word

pytestmark = pytest.mark.asyncio
USER = 4242


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[str, dict]] = []
        self.audio: list = []

    async def send_message(self, chat_id, text, **kw):
        assert chat_id == USER
        self.sent.append((text, kw))
        return SimpleNamespace(message_id=len(self.sent))

    async def send_chat_action(self, *a, **kw):
        return None

    async def send_audio(self, chat_id, audio, **kw):
        self.audio.append(kw)
        return SimpleNamespace(audio=SimpleNamespace(file_id="FILE1"))


class FakeQuery:
    def __init__(self, data: str) -> None:
        self.data = data
        self.message = SimpleNamespace(message_id=1)
        self.answers: list = []
        self.edits: list = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append(text)

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw))

    async def edit_message_reply_markup(self, markup):
        self.edits.append(("<markup>", {"reply_markup": markup}))


@pytest.fixture
def env(app_settings):
    fake_llm = FakeOpenAI([])
    rt = build_runtime(app_settings, llm_client=fake_llm)
    fake_bot = FakeBot()

    async def send(vocab, header):
        return await bot.send_word(fake_bot, rt, vocab, header)

    jobs = []
    context = SimpleNamespace(
        application=SimpleNamespace(bot_data={"rt": rt, "notifier": Notifier(rt.repo, send)}),
        bot=fake_bot,
        args=[],
        job_queue=SimpleNamespace(run_once=lambda *a, **k: jobs.append(a)),
    )
    yield SimpleNamespace(rt=rt, bot=fake_bot, ctx=context, llm=fake_llm)
    rt.db.close()


def make_update(*, data: str | None = None, text: str | None = None, user: int = USER,
                chat_type: str = "private"):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user),
        effective_chat=SimpleNamespace(id=user, type=chat_type),
        callback_query=FakeQuery(data) if data else None,
        message=SimpleNamespace(text=text) if text is not None else None,
    )


def last_text(env) -> str:
    return env.bot.sent[-1][0]


# ---- authorization --------------------------------------------------------------------


async def test_only_the_authorized_private_user_gets_through(env):
    await bot.authorize(make_update(text="hi"), env.ctx)  # allowed: no exception
    for upd in (make_update(text="hi", user=999), make_update(text="hi", chat_type="group"),
                SimpleNamespace(effective_user=None, effective_chat=None)):
        with pytest.raises(ApplicationHandlerStop):
            await bot.authorize(upd, env.ctx)
    assert env.bot.sent == []  # ignored silently


async def test_application_wires_auth_commands_and_jobs(env):
    app = bot.build_application(env.rt, FAKE_TOKEN, send_setup_test=False)
    names = {c for h in app.handlers[0] for c in getattr(h, "commands", ())}
    assert {c for c, _ in bot.COMMANDS} <= names
    assert app.handlers[-1][0].callback is bot.authorize
    jobs = {j.name for j in app.job_queue.jobs()}
    assert {"tick", "refill"} <= jobs


# ---- menus ----------------------------------------------------------------------------


async def test_start_shows_main_menu_with_all_ten_sections(env):
    await bot.cmd_start(make_update(text="/start"), env.ctx)
    markup = env.bot.sent[-1][1]["reply_markup"]
    callbacks = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert callbacks == ["m:vocab", "m:cards", "m:conn", "m:gram", "m:tutor", "m:ex", "m:rev",
                         "m:prog", "m:saved", "m:set"]


@pytest.mark.parametrize("section", ["vocab", "cards", "conn", "gram", "tutor", "ex", "rev",
                                     "prog", "saved", "set"])
async def test_every_main_menu_button_answers_with_real_content(env, section):
    add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    update = make_update(data=f"m:{section}")
    await bot.on_callback(update, env.ctx)
    query = update.callback_query
    output = [t for t, _ in query.edits] + [t for t, _ in env.bot.sent]
    assert output, section
    assert "TODO" not in output[0] and "placeholder" not in output[0].lower()


async def test_commands(env):
    add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    for cmd in (bot.cmd_help, bot.cmd_learn, bot.cmd_review, bot.cmd_today, bot.cmd_progress,
                bot.cmd_settings):
        await cmd(make_update(text="/x"), env.ctx)
    await bot.cmd_pause(make_update(text="/pause"), env.ctx)
    assert env.rt.repo.settings().paused
    await bot.cmd_resume(make_update(text="/resume"), env.ctx)
    assert not env.rt.repo.settings().paused
    env.ctx.args = ["start", "07:45"]
    await bot.cmd_settings(make_update(text="/settings start 07:45"), env.ctx)
    assert env.rt.repo.settings().start_time == "07:45"


# ---- words & notifications -----------------------------------------------------------


async def test_notification_format_and_buttons(env):
    add_word(env.rt.repo, "berücksichtigen", delivered=False, meaning="to take into account",
             example="Wir müssen die Bedürfnisse aller Beteiligten berücksichtigen.",
             translation="We must take everyone's needs into account.",
             collocation="etwas bei einer Entscheidung berücksichtigen")
    notifier = env.ctx.application.bot_data["notifier"]
    result = await notifier.deliver("new:test", "new", __import__("datetime").date(2027, 1, 11),
                                    4, 20)
    assert result.status == "delivered"
    text, kw = env.bot.sent[-1]
    assert text.startswith("<b>📚 B2 Wortschatz · 4/20</b>")
    assert "🇩🇪 <b>berücksichtigen</b>" in text and "🇬🇧 to take into account" in text
    assert "💡 Collocation: etwas bei einer Entscheidung berücksichtigen" in text
    assert "everyone&#x27;s" in text  # escaped
    labels = [b.text for row in kw["reply_markup"].inline_keyboard for b in row]
    assert labels == ["🔊 Aussprache", "📖 Mehr erfahren", "✅ Verstanden", "🔁 Wiederholen",
                      "⭐ Speichern"]


async def test_special_characters_are_escaped(env):
    vid = add_word(env.rt.repo, "abwägen", meaning="to weigh <up> & compare",
                   example="Man muss Vor- & Nachteile <genau> abwägen.")
    vocab = env.rt.repo.vocab(vid)
    await bot.send_word(env.bot, env.rt, vocab, "Test")
    text = last_text(env)
    assert "&lt;up&gt; &amp; compare" in text and "<genau>" not in text


async def test_word_buttons(env):
    vid = add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    upd = make_update(data=f"w:ok:{vid}")
    await bot.on_callback(upd, env.ctx)
    assert env.rt.repo.progress(vid).understood and env.rt.repo.progress(vid).stage == 1
    await bot.on_callback(make_update(data=f"w:save:{vid}"), env.ctx)
    assert env.rt.repo.saved_words()[0].id == vid
    await bot.on_callback(make_update(data=f"w:rep:{vid}"), env.ctx)
    assert env.rt.repo.due_vocab()[0].id == vid
    # "Mehr erfahren" without budget -> offline details, no LLM call
    env.rt.budget["openrouter"].daily_budget = 0
    await bot.on_callback(make_update(data=f"w:more:{vid}"), env.ctx)
    assert "to cope with" in last_text(env) and env.llm.calls == []
    await bot.on_callback(make_update(data=f"w:test:{vid}"), env.ctx)
    assert env.rt.db.scalar("SELECT COUNT(*) FROM exercises") == 1


async def test_more_info_is_cached_per_word(env):
    vid = add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    env.llm.completions.responses = [{
        "explanation": "Used for difficult tasks.", "examples": ["Er bewältigt viel. – He copes."],
        "synonyms": ["meistern"], "usage_tip": "eine Aufgabe bewältigen",
    }]
    await bot.on_callback(make_update(data=f"w:more:{vid}"), env.ctx)
    await bot.on_callback(make_update(data=f"w:more:{vid}"), env.ctx)
    assert len(env.llm.calls) == 1  # second tap served from cache
    assert "meistern" in last_text(env)


# ---- exercises & tutor ------------------------------------------------------------------


async def test_choice_exercise_flow_and_double_tap(env):
    add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    await bot.cmd_learn(make_update(text="/learn"), env.ctx)
    ex_id = env.rt.db.scalar("SELECT exercise_id FROM exercises")
    answer = env.rt.repo.exercise(ex_id)["payload"]["answer"]
    upd = make_update(data=f"x:{ex_id}:{answer}")
    await bot.on_callback(upd, env.ctx)
    assert "Richtig" in upd.callback_query.edits[-1][0]
    again = make_update(data=f"x:{ex_id}:{answer}")
    await bot.on_callback(again, env.ctx)
    assert again.callback_query.answers[-1] == "Schon beantwortet ✔️"
    assert env.rt.db.scalar("SELECT COUNT(*) FROM exercise_results") == 1


async def test_typed_answer_is_graded_not_sent_to_tutor(env):
    vid = add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    env.rt.repo.save_progress(vid, stage=3, stage_streak=0, correct_delta=0, incorrect_delta=0,
                              fsrs_card_json="", due=__import__(
                                  "deutsch_lehrer.storage.db", fromlist=["utcnow"]).utcnow())
    await bot.on_callback(make_update(data="n:t:recall"), env.ctx)
    await bot.on_text(make_update(text="bewältigen"), env.ctx)
    assert "Richtig" in last_text(env)
    assert env.llm.calls == []  # no LLM for stage D


async def test_free_text_goes_to_tutor_and_budget_exhaustion_is_polite(env):
    env.llm.completions.responses = [{
        "action": "reply", "message": "**Gern!** Das heißt ...", "tool": None,
        "arguments": {}, "mistakes": [],
    }]
    await bot.on_text(make_update(text="Was heißt zumal?"), env.ctx)
    assert "<b>Gern!</b>" in last_text(env)
    env.rt.budget["openrouter"].daily_budget = 0
    await bot.on_text(make_update(text="Noch eine Frage"), env.ctx)
    assert "KI-Tageslimit" in last_text(env)
    assert len(env.llm.calls) == 1
    # non-LLM features keep working
    add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    await bot.cmd_learn(make_update(text="/learn"), env.ctx)
    assert env.rt.db.scalar("SELECT COUNT(*) FROM exercises") == 1


async def test_settings_buttons_persist_immediately(env):
    await bot.on_callback(make_update(data="s:target:30"), env.ctx)
    await bot.on_callback(make_update(data="s:int:45"), env.ctx)
    await bot.on_callback(make_update(data="s:end:20:00"), env.ctx)
    await bot.on_callback(make_update(data="s:lvl:C1"), env.ctx)
    await bot.on_callback(make_update(data="s:lang:de"), env.ctx)
    await bot.on_callback(make_update(data="s:top:0"), env.ctx)
    await bot.on_callback(make_update(data="s:rem"), env.ctx)
    s = env.rt.repo.settings()
    assert (s.daily_target, s.interval_minutes, s.end_time, s.level) == (30, 45, "20:00", "C1")
    assert s.explanation_language == "de" and len(s.topics) == 7 and not s.review_reminders
    bad = make_update(data="s:target:abc")
    await bot.on_callback(bad, env.ctx)  # malformed callback is ignored safely
    assert env.rt.repo.settings().daily_target == 30


async def test_flashcard_flow(env):
    vid = add_word(env.rt.repo, "bewältigen", meaning="to cope with")
    await bot.on_callback(make_update(data="m:cards"), env.ctx)
    await bot.on_callback(make_update(data=f"c:flip:{vid}"), env.ctx)
    upd = make_update(data=f"c:r:{vid}:good")
    await bot.on_callback(upd, env.ctx)
    assert "nächste Wiederholung" in upd.callback_query.edits[-1][0]
    assert env.rt.repo.progress(vid).due is not None


# ---- credential protection ----------------------------------------------------------


async def test_logs_never_contain_secrets(caplog):
    url = f"https://api.telegram.org/bot{FAKE_TOKEN}/sendMessage"
    assert FAKE_TOKEN not in redact(f"POST {url}")
    assert FAKE_KEY not in redact(f"key={FAKE_KEY}")
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "failed %s", (url,), None)
    RedactingFilter([FAKE_TOKEN]).filter(record)
    assert FAKE_TOKEN not in record.getMessage()


async def test_second_instance_refuses_to_start(tmp_path):
    first = InstanceLock(tmp_path, FAKE_TOKEN)
    first.acquire()
    try:
        with pytest.raises(AlreadyRunningError):
            InstanceLock(tmp_path, FAKE_TOKEN).acquire()
        InstanceLock(tmp_path, "987654321:" + "B" * 35).acquire()  # other bot is fine
    finally:
        first.release()
    InstanceLock(tmp_path, FAKE_TOKEN).acquire()  # free again after release


async def test_first_start_sends_pending_setup_notification_once(env):
    add_word(env.rt.repo, "bewältigen", delivered=False, meaning="to cope with")
    add_word(env.rt.repo, "erörtern", delivered=False, meaning="to discuss")
    await bot.cmd_start(make_update(text="/start"), env.ctx)
    assert "Wortschatz · 1/20" in last_text(env)
    await bot.cmd_start(make_update(text="/start"), env.ctx)
    assert sum("Wortschatz ·" in t for t, _ in env.bot.sent) == 1


async def test_empty_reserve_is_reported_once_per_day(env):
    from datetime import UTC, datetime

    env.rt.repo.update_setting("interval_minutes", 15)
    notifier = env.ctx.application.bot_data["notifier"]
    original = notifier.tick

    async def tick_at_slot():
        return await original(datetime(2027, 1, 11, 7, 0, 30, tzinfo=UTC))

    notifier.tick = tick_at_slot
    env.ctx.job_queue.run_once = lambda *a, **k: None
    await bot.job_tick(env.ctx)
    await bot.job_tick(env.ctx)
    notices = [t for t, _ in env.bot.sent if "kein neues Wort vorbereitet" in t]
    assert len(notices) == 1


# ---- Phase 2: Mini App entry ---------------------------------------------------------------


async def test_app_command_opens_mini_app(env):
    await bot.cmd_app(make_update(text="/app"), env.ctx)
    assert "nicht eingerichtet" in last_text(env)
    env.rt.settings = env.rt.settings.model_copy(
        update={"miniapp_url": "https://learner.github.io/Deutsch-Lehrer/"})
    await bot.cmd_app(make_update(text="/app"), env.ctx)
    markup = env.bot.sent[-1][1]["reply_markup"]
    button = markup.inline_keyboard[0][0]
    assert button.web_app.url == "https://learner.github.io/Deutsch-Lehrer/"
    assert ("app", "Lern-App öffnen") in bot.COMMANDS
