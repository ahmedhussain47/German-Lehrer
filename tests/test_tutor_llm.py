"""Free-only guard, fallback chain, deadlines, malformed JSON and the daily budget."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from deutsch_lehrer.llm.budget import GENERATION, BudgetExhausted, LLMBudget
from deutsch_lehrer.llm.openrouter import (
    MODE_JSON_OBJECT,
    CallProfile,
    LLMAuthError,
    LLMError,
    OpenRouterClient,
    extract_json,
)
from deutsch_lehrer.settings import AppSettings, SettingsError, load_settings
from tests.conftest import (
    FAKE_KEY,
    FakeOpenAI,
    Hang,
    no_sleep,
    status_error,
    timeout_error,
)

OK = {"answer": "ja"}


def _validate(data):
    if not isinstance(data, dict) or "answer" not in data:
        raise ValueError("missing answer")
    return data["answer"]


SCHEMA = {"name": "t", "strict": True, "schema": {"type": "object"}}


def make_client(app_settings, budget, responses, **kw):
    fake = FakeOpenAI(responses)
    client = OpenRouterClient(app_settings, budget, client=fake, sleep=no_sleep, **kw)
    return client, fake


async def ask(client, purpose="tutor"):
    return await client.complete_json(
        [{"role": "user", "content": "hi"}], schema=SCHEMA, validate=_validate, purpose=purpose
    )


# ---- free-only guard ------------------------------------------------------------------


def test_guard_refuses_paid_alias_and_router_models(app_settings):
    for bad in ("openai/gpt-5", "~anthropic/claude-latest:free", "openrouter/auto",
                "openrouter/free"):
        cfg = app_settings.model_copy(update={"llm_fallback_models": [bad]})
        with pytest.raises(SettingsError):
            cfg.check_free_model_guard()
    paid = app_settings.model_copy(update={"llm_model": "openai/gpt-5", "allow_paid_models": True})
    paid.check_free_model_guard()  # explicit override allows a paid model...
    alias = paid.model_copy(update={"llm_model": "~openai/gpt-latest"})
    with pytest.raises(SettingsError):
        alias.check_free_model_guard()  # ...but never aliases, even with the override
    router = paid.model_copy(update={"llm_model": "openrouter/auto"})
    with pytest.raises(SettingsError):
        router.check_free_model_guard()


def test_client_refuses_to_start_with_paid_model_or_non_openrouter_key(app_settings, budget):
    with pytest.raises(SettingsError):
        OpenRouterClient(app_settings.model_copy(update={"llm_model": "x/y"}), budget,
                         client=FakeOpenAI([]))
    with pytest.raises(SettingsError, match="sk-or-"):
        OpenRouterClient(app_settings.model_copy(update={"llm_api_key": SecretStr("omni-123")}),
                         budget, client=FakeOpenAI([]))


def test_secrets_never_in_repr_and_env_loading(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        f"TELEGRAM_BOT_TOKEN=123:abc\nTELEGRAM_ALLOWED_USER_ID=42\nLLM_API_KEY={FAKE_KEY}\n"
        "LLM_MODEL=a/b:free\nLLM_FALLBACK_MODELS=c/d:free, a/b:free\n",
        encoding="utf-8",
    )
    settings = load_settings(env, environ={})
    assert settings.model_chain == ["a/b:free", "c/d:free"]
    assert FAKE_KEY not in repr(settings) and "123:abc" not in repr(settings)
    assert FAKE_KEY in settings.secrets()


# ---- fallback chain --------------------------------------------------------------------


@pytest.mark.asyncio
async def test_429_moves_to_next_model_and_each_request_names_one_model(app_settings, budget):
    client, fake = make_client(app_settings, budget, [
        status_error(429), status_error(429), OK,
    ])
    result = await ask(client)
    assert result.value == "ja"
    assert result.model == "fallback/one:free"
    assert [c["model"] for c in fake.calls] == ["primary/model:free"] * 2 + ["fallback/one:free"]
    for call in fake.calls:
        assert "models" not in call and "extra_body" not in call
        assert call["model"].endswith(":free")


@pytest.mark.asyncio
async def test_retry_after_is_respected(app_settings, budget):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    fake = FakeOpenAI([status_error(429, headers={"retry-after": "7"}), OK])
    client = OpenRouterClient(app_settings, budget, client=fake, sleep=sleep)
    assert (await ask(client)).value == "ja"
    assert slept == [7.0]


@pytest.mark.asyncio
async def test_long_retry_after_skips_to_next_model_without_waiting(app_settings, budget):
    client, _fake = make_client(app_settings, budget, [
        status_error(429, headers={"retry-after": "900"}), OK,
    ])
    result = await ask(client)
    assert result.model == "fallback/one:free"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [400, 404, 500, 503])
async def test_provider_errors_fall_back(app_settings, budget, code):
    responses = [status_error(code)] * (1 if code in (400, 404) else 2) + [OK]
    client, _fake = make_client(app_settings, budget, responses)
    assert (await ask(client)).model == "fallback/one:free"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", [401, 402, 403])
async def test_auth_errors_stop_everything(app_settings, budget, code):
    client, fake = make_client(app_settings, budget, [status_error(code), OK, OK])
    with pytest.raises(LLMAuthError):
        await ask(client)
    assert len(fake.calls) == 1


@pytest.mark.asyncio
async def test_hanging_request_hits_hard_deadline_then_falls_back(app_settings, budget):
    cfg = app_settings.model_copy(update={"llm_interactive_timeout_seconds": 5})
    client, _fake = make_client(cfg, budget, [Hang(), OK])
    client.profile = lambda purpose: CallProfile(0.05, 5.0, 2, 1, 3, 100)
    result = await ask(client)
    assert result.model == "fallback/one:free"
    assert budget.summary()["by_model"][0]["outcome"] in {"deadline", "ok"}


@pytest.mark.asyncio
async def test_sdk_timeout_is_retried(app_settings, budget):
    client, _fake = make_client(app_settings, budget, [timeout_error(), OK])
    assert (await ask(client)).model == "primary/model:free"


@pytest.mark.asyncio
async def test_malformed_json_is_discarded_and_logged(app_settings, budget, caplog):
    caplog.set_level(logging.INFO)
    client, _fake = make_client(app_settings, budget, [
        "not json at all", '{"wrong": 1}', OK,
    ])
    result = await ask(client)
    assert result.value == "ja" and result.model == "fallback/one:free"
    assert "Discarded invalid output" in caplog.text


@pytest.mark.asyncio
async def test_schema_rejection_downgrades_to_json_mode_then_prompt(app_settings, budget):
    client, fake = make_client(app_settings, budget, [
        status_error(400, "response_format json_schema is not supported"), OK,
    ])
    await ask(client)
    assert fake.calls[0]["response_format"]["type"] == "json_schema"
    assert fake.calls[1]["response_format"] == {"type": "json_object"}
    assert "Output ONLY one raw JSON object" in fake.calls[1]["messages"][-1]["content"]
    assert client.mode_for("primary/model:free") == MODE_JSON_OBJECT


def test_extract_json_tolerates_fences():
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert extract_json('Sure! {"a": 2} hope it helps') == {"a": 2}


@pytest.mark.asyncio
async def test_all_models_failing_raises_llm_error(app_settings, budget):
    client, _fake = make_client(app_settings, budget, [status_error(404)] * 3)
    with pytest.raises(LLMError, match="All models failed"):
        await ask(client)


@pytest.mark.asyncio
async def test_attribution_headers_configured(app_settings, budget):
    client = OpenRouterClient(app_settings, budget)
    headers = client._client._custom_headers
    assert headers["X-Title"] == "Deutsch-Lehrer"
    assert headers["HTTP-Referer"].startswith("https://")
    assert str(client._client.base_url).startswith("https://openrouter.ai/api/v1")
    await client.aclose()


# ---- budget -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_attempt_counts_and_interactive_respects_generation_reserve(
    app_settings, db
):
    budget = LLMBudget(db, daily_budget=4, generation_reserve=2)
    client, fake = make_client(app_settings, budget, [status_error(429), OK, OK, OK])
    await ask(client)  # 429 + OK = 2 requests
    assert budget.used() == 2
    assert budget.remaining("tutor") == 0  # the last 2 are reserved for generation
    with pytest.raises(BudgetExhausted):
        await ask(client)
    assert len(fake.calls) == 2  # nothing was sent
    assert budget.remaining(GENERATION) == 2
    await ask(client, purpose=GENERATION)
    assert budget.used(GENERATION) == 1


def test_budget_resets_at_utc_midnight(db):
    now = [datetime(2026, 12, 20, 23, 50, tzinfo=UTC)]
    budget = LLMBudget(db, daily_budget=2, generation_reserve=0, clock=lambda: now[0])
    budget.acquire("m:free", "tutor")
    budget.acquire("m:free", "tutor")
    with pytest.raises(BudgetExhausted):
        budget.acquire("m:free", "tutor")
    now[0] += timedelta(minutes=15)
    assert budget.remaining("tutor") == 2


@pytest.mark.asyncio
async def test_provider_daily_cap_stops_all_requests_for_the_day(app_settings, budget):
    client, _fake = make_client(app_settings, budget, [
        status_error(429, "Rate limit exceeded: free-models-per-day"), OK,
    ])
    with pytest.raises(BudgetExhausted):
        await ask(client)
    assert budget.provider_exhausted()
    assert budget.remaining("tutor") == 0 and budget.remaining(GENERATION) == 0


def test_reserve_cannot_exceed_budget(app_settings):
    with pytest.raises(SettingsError):
        app_settings.model_copy(update={"llm_generation_reserve": 99}).check_budget()


def test_default_settings_match_spec():
    s = AppSettings()
    assert s.llm_base_url == "https://openrouter.ai/api/v1"
    assert s.model_chain[0] == "nvidia/nemotron-3.5-super-vl:free"
    assert len(s.model_chain) == 5 and all(m.endswith(":free") for m in s.model_chain)
    assert s.llm_batch_size == 6
