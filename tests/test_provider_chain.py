"""Phase 2 provider chain: Gemini -> GitHub Models -> OpenRouter, per-provider budgets."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from pydantic import SecretStr

from deutsch_lehrer.llm.budget import BudgetExhausted
from deutsch_lehrer.llm.openrouter import LLMError, build_llm_chain
from deutsch_lehrer.settings import AppSettings, SettingsError, load_settings
from tests.conftest import FakeOpenAI, Hang, no_sleep, status_error, timeout_error

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

GEMINI_KEY = "AIza" + "x" * 35
GITHUB_TOKEN = "github_pat_" + "y" * 70


def validate(data: Any) -> str:
    return data["answer"]


SCHEMA = {"name": "a", "strict": True, "schema": {"type": "object"}}


def all_settings(app_settings: AppSettings, **update: Any) -> AppSettings:
    return app_settings.model_copy(update={
        "gemini_api_key": SecretStr(GEMINI_KEY),
        "gemini_models": ["gemini-flash-a", "gemini-lite-b"],
        "gemini_daily_request_budget": 10,
        "gemini_generation_reserve": 2,
        "github_models_token": SecretStr(GITHUB_TOKEN),
        "github_models_models": ["openai/mini"],
        "github_models_daily_request_budget": 10,
        "github_models_generation_reserve": 2,
        **update,
    })


def chain_for(settings: AppSettings, db, gemini=None, github=None, openrouter=None, **kw):
    fakes = {"gemini": gemini or FakeOpenAI([]), "github": github or FakeOpenAI([]),
             "openrouter": openrouter or FakeOpenAI([])}
    return build_llm_chain(settings, db, clients=fakes, sleep=no_sleep, **kw), fakes


async def ask(chain, purpose: str = "tutor"):
    return await chain.complete_json([{"role": "user", "content": "hi"}], schema=SCHEMA,
                                     validate=validate, purpose=purpose)


def test_missing_keys_skip_providers_with_one_log_line(app_settings, db, caplog):
    caplog.set_level(logging.INFO)
    chain, _ = chain_for(app_settings, db)
    assert [p.name for p in chain.providers] == ["openrouter"]
    assert chain.skipped == ["gemini skipped: GEMINI_API_KEY is not set",
                             "github skipped: GITHUB_MODELS_TOKEN is not set"]
    assert sum("GEMINI_API_KEY is not set" in r.message for r in caplog.records) == 1


def test_no_provider_at_all_is_not_a_crash(app_settings, db):
    settings = app_settings.model_copy(update={"llm_api_key": SecretStr("")})
    chain, _ = chain_for(settings, db)
    assert chain.providers == [] and chain.budget.remaining("tutor") == 0


@pytest.mark.asyncio
async def test_no_provider_call_raises_llm_error(app_settings, db):
    chain, _ = chain_for(app_settings.model_copy(update={"llm_api_key": SecretStr("")}), db)
    with pytest.raises(LLMError, match="No LLM provider"):
        await ask(chain)


def test_chain_order_and_entries(app_settings, db):
    chain, _ = chain_for(all_settings(app_settings), db)
    assert [p.name for p in chain.providers] == ["gemini", "github", "openrouter"]
    assert chain.entries[0][1] == "gemini-flash-a"
    assert chain.models[-1] == "fallback/two:free"


def test_guards(app_settings):
    with pytest.raises(SettingsError, match="fine-grained"):
        all_settings(app_settings, github_models_token=SecretStr("ghp_" + "z" * 36)
                     ).check_provider_guards()
    with pytest.raises(SettingsError, match="alias"):
        all_settings(app_settings, gemini_models=["~gemini-latest"]).check_provider_guards()
    with pytest.raises(SettingsError, match="router"):
        all_settings(app_settings, github_models_models=["auto"]).check_provider_guards()
    with pytest.raises(SettingsError, match="Google AI Studio"):
        all_settings(app_settings, gemini_api_key=SecretStr("sk-or-v1-abc")).check_provider_guards()
    # OpenRouter keeps its strict :free guard inside the chain
    with pytest.raises(SettingsError, match="not a free model"):
        all_settings(app_settings, llm_model="openai/gpt-5").check_provider_guards()


def test_load_settings_reads_provider_env(tmp_path):
    settings = load_settings(None, {
        "GEMINI_API_KEY": GEMINI_KEY, "GEMINI_MODELS": "g-one, g-two",
        "LLM_PROVIDER_CHAIN": "openrouter,gemini", "GEMINI_DAILY_REQUEST_BUDGET": "7",
    })
    assert settings.llm_provider_chain == ["openrouter", "gemini"]
    assert settings.gemini_models == ["g-one", "g-two"]
    assert settings.gemini_daily_request_budget == 7
    assert GEMINI_KEY not in repr(settings)
    with pytest.raises(SettingsError, match="unknown provider"):
        load_settings(None, {"LLM_PROVIDER_CHAIN": "gemini,mystery"})


@pytest.mark.asyncio
async def test_gemini_answers_first(app_settings, db):
    chain, fakes = chain_for(all_settings(app_settings), db,
                             gemini=FakeOpenAI([{"answer": "ja"}]))
    result = await ask(chain)
    assert (result.value, result.provider, result.model) == ("ja", "gemini", "gemini-flash-a")
    assert result.source == "gemini:gemini-flash-a"
    assert fakes["gemini"].calls[0]["model"] == "gemini-flash-a"
    assert fakes["github"].calls == [] and fakes["openrouter"].calls == []
    assert chain.budget["gemini"].used() == 1 and chain.budget["openrouter"].used() == 0


@pytest.mark.asyncio
async def test_falls_back_gemini_to_github_to_openrouter(app_settings, db):
    gemini = FakeOpenAI([status_error(500), status_error(503),  # flash: 2 attempts
                         timeout_error()])                      # lite: 1 attempt
    github = FakeOpenAI([status_error(404)])                    # retired endpoint/model
    openrouter = FakeOpenAI([{"answer": "ok"}])
    chain, _ = chain_for(all_settings(app_settings), db, gemini, github, openrouter)
    result = await ask(chain)
    assert result.provider == "openrouter" and result.model == "primary/model:free"
    assert chain.budget["gemini"].used() == 3
    assert chain.budget["github"].used() == 1
    assert chain.budget["openrouter"].used() == 1
    assert chain.budget.used() == 5


@pytest.mark.asyncio
async def test_auth_error_skips_only_that_provider(app_settings, db):
    gemini = FakeOpenAI([status_error(403)])
    github = FakeOpenAI([{"answer": "gh"}])
    chain, fakes = chain_for(all_settings(app_settings), db, gemini, github)
    result = await ask(chain)
    assert result.provider == "github"
    assert len(fakes["gemini"].calls) == 1  # second Gemini model not tried with a bad key


@pytest.mark.asyncio
async def test_gemini_daily_cap_is_per_model(app_settings, db):
    capped = status_error(429, "Quota exceeded: GenerateRequestsPerDayPerProjectPerModel-FreeTier")
    gemini = FakeOpenAI([capped, {"answer": "lite"}, {"answer": "lite again"}])
    chain, fakes = chain_for(all_settings(app_settings), db, gemini)
    first = await ask(chain)
    assert first.model == "gemini-lite-b"
    assert chain.budget["gemini"].model_exhausted("gemini-flash-a")
    second = await ask(chain)
    assert second.model == "gemini-lite-b"
    assert [c["model"] for c in fakes["gemini"].calls] == [
        "gemini-flash-a", "gemini-lite-b", "gemini-lite-b"]


@pytest.mark.asyncio
async def test_openrouter_daily_cap_marks_whole_provider(app_settings, db):
    settings = all_settings(app_settings, llm_provider_chain=["openrouter", "gemini"])
    openrouter = FakeOpenAI([status_error(429, "Rate limit exceeded: free-models-per-day")])
    gemini = FakeOpenAI([{"answer": "g"}])
    chain, fakes = chain_for(settings, db, gemini=gemini, openrouter=openrouter)
    result = await ask(chain)
    assert result.provider == "gemini"
    assert chain.budget["openrouter"].provider_exhausted()
    assert len(fakes["openrouter"].calls) == 1  # fallback OpenRouter models not tried


@pytest.mark.asyncio
async def test_gemini_retry_delay_in_body_is_respected(app_settings, db):
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    gemini = FakeOpenAI([status_error(429, '{"retryDelay": "7s"}'), {"answer": "ok"}])
    chain = build_llm_chain(all_settings(app_settings), db, sleep=sleep, clients={
        "gemini": gemini, "github": FakeOpenAI([]), "openrouter": FakeOpenAI([])})
    result = await ask(chain)
    assert result.provider == "gemini" and slept == [7.0]


@pytest.mark.asyncio
async def test_retry_after_too_long_moves_on(app_settings, db):
    gemini = FakeOpenAI([status_error(429, "slow down", {"retry-after": "3600"}),
                         {"answer": "lite"}])
    chain, _ = chain_for(all_settings(app_settings), db, gemini)
    assert (await ask(chain)).model == "gemini-lite-b"


@pytest.mark.asyncio
async def test_hanging_provider_hits_hard_deadline(app_settings, db):
    settings = all_settings(app_settings, gemini_interactive_timeout_seconds=5,
                            gemini_models=["gemini-flash-a"], gemini_max_attempts=1)
    gemini = FakeOpenAI([Hang()])
    github = FakeOpenAI([{"answer": "gh"}])
    chain, _ = chain_for(settings, db, gemini, github)
    # shrink the hard limit so the test is fast
    chain.providers[0].config = chain.providers[0].config.__class__(
        **{**chain.providers[0].config.__dict__, "interactive_timeout": 0.05})
    result = await ask(chain)
    assert result.provider == "github"
    rows = db.query("SELECT outcome FROM llm_usage WHERE provider='gemini'")
    assert [r[0] for r in rows] == ["deadline"]


@pytest.mark.asyncio
async def test_per_provider_budget_skips_without_request(app_settings, db):
    settings = all_settings(app_settings, gemini_daily_request_budget=0,
                            gemini_generation_reserve=0)
    github = FakeOpenAI([{"answer": "gh"}])
    chain, fakes = chain_for(settings, db, github=github)
    assert (await ask(chain)).provider == "github"
    assert fakes["gemini"].calls == []


@pytest.mark.asyncio
async def test_generation_reserve_is_per_provider(app_settings, db):
    settings = all_settings(app_settings, gemini_daily_request_budget=3,
                            gemini_generation_reserve=2, llm_provider_chain=["gemini"])
    gemini = FakeOpenAI([{"answer": "1"}, {"answer": "gen"}])
    chain, _ = chain_for(settings, db, gemini)
    await ask(chain)  # uses the 1 interactive request
    with pytest.raises(BudgetExhausted):
        await ask(chain)  # tutor may not eat the reserve
    assert (await ask(chain, purpose="generation")).value == "gen"
    assert chain.budget.remaining("generation") == 1


@pytest.mark.asyncio
async def test_everything_exhausted_raises_budget_exhausted(app_settings, db):
    settings = all_settings(app_settings, gemini_daily_request_budget=0,
                            gemini_generation_reserve=0, github_models_daily_request_budget=0,
                            github_models_generation_reserve=0, llm_daily_request_budget=0,
                            llm_generation_reserve=0)
    chain, _ = chain_for(settings, db)
    with pytest.raises(BudgetExhausted):
        await ask(chain)


@pytest.mark.asyncio
async def test_budget_summary_is_per_provider(app_settings, db):
    chain, _ = chain_for(all_settings(app_settings), db,
                         gemini=FakeOpenAI([{"answer": "x"}]))
    await ask(chain)
    summary = chain.budget.summary()
    assert summary["used"] == 1
    assert summary["providers"]["gemini"]["used"] == 1
    assert summary["providers"]["openrouter"]["used"] == 0
    assert summary["budget"] == 10 + 10 + 20
    assert summary["by_model"][0]["provider"] == "gemini"


@pytest.mark.asyncio
async def test_invalid_output_falls_back(app_settings, db):
    gemini = FakeOpenAI(["not json", "still not", {"wrong": 1}])
    github = FakeOpenAI([{"answer": "valid"}])
    chain, _ = chain_for(all_settings(app_settings), db, gemini, github)
    result = await ask(chain)
    assert result.provider == "github" and result.value == "valid"


def test_logs_redact_gemini_github_keys_and_init_data():
    from deutsch_lehrer.logsafe import redact

    gemini = "AIza" + "x" * 35
    pat = "github_pat_" + "A1b2" * 10
    init = "query_id=abc&user=%7B%22id%22%3A1%7D&hash=deadbeef"
    text = redact(f"key={gemini} token={pat} headers={{'authorization': 'tma {init}'}}")
    assert gemini not in text
    assert pat not in text
    assert "hash=deadbeef" not in text
