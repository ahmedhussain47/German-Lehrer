"""Wires settings, storage, LLM and learning services together."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from deutsch_lehrer.audio import Pronouncer
from deutsch_lehrer.learning.engine import LearningEngine
from deutsch_lehrer.llm.budget import LLMBudget
from deutsch_lehrer.llm.openrouter import OpenRouterClient
from deutsch_lehrer.settings import AppSettings
from deutsch_lehrer.storage.db import Database
from deutsch_lehrer.storage.repo import Repo, UserSettings
from deutsch_lehrer.tutor.agent import TutorAgent
from deutsch_lehrer.tutor.services import TutorServices
from deutsch_lehrer.vocab.generator import VocabularyGenerator


@dataclass
class Runtime:
    settings: AppSettings
    db: Database
    repo: Repo
    budget: LLMBudget
    llm: OpenRouterClient
    engine: LearningEngine
    generator: VocabularyGenerator
    services: TutorServices
    tutor: TutorAgent
    pronouncer: Pronouncer

    def llm_available(self, purpose: str = "tutor") -> bool:
        return self.budget.remaining(purpose) > 0

    async def aclose(self) -> None:
        await self.llm.aclose()
        self.db.close()


def default_user_settings(settings: AppSettings) -> UserSettings:
    return UserSettings(
        daily_target=settings.default_daily_target,
        interval_minutes=settings.default_interval_minutes,
        start_time=settings.default_start_time,
        end_time=settings.default_end_time,
        timezone=settings.default_timezone,
    )


def build_runtime(settings: AppSettings, *, llm_client: Any | None = None,
                  engine: LearningEngine | None = None) -> Runtime:
    settings.check_free_model_guard()
    settings.check_llm_key()
    settings.check_budget()
    db = Database(settings.database_path, settings.backup_dir)
    db.migrate()
    repo = Repo(db, default_user_settings(settings))
    budget = LLMBudget(db, settings.llm_daily_request_budget, settings.llm_generation_reserve)
    llm = OpenRouterClient(settings, budget, client=llm_client)
    engine = engine or LearningEngine(repo)
    return Runtime(
        settings=settings,
        db=db,
        repo=repo,
        budget=budget,
        llm=llm,
        engine=engine,
        generator=VocabularyGenerator(repo, llm, settings.llm_batch_size),
        services=TutorServices(repo, engine, llm),
        tutor=TutorAgent(repo, engine, llm),
        pronouncer=Pronouncer(settings.audio_cache_dir, settings.tts_enabled),
    )
