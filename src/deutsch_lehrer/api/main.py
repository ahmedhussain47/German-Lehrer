"""Local API entry point, separate from the Telegram polling process."""

import os
import sys
from ipaddress import ip_address

import uvicorn
from dotenv import load_dotenv
from fastapi import FastAPI

from deutsch_lehrer.agent.orchestrator import TutorOrchestrator
from deutsch_lehrer.api.app import create_app
from deutsch_lehrer.config import (
    ConfigurationError,
    DevelopmentSettings,
    LLMSettings,
    MiniAppSettings,
    TelegramSettings,
)
from deutsch_lehrer.learning.service import LearningService
from deutsch_lehrer.llm.openai_compatible import OpenAICompatibleProvider
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry


def build_api_application() -> FastAPI:
    telegram_settings = TelegramSettings.from_env()
    mini_app_settings = MiniAppSettings.from_env()
    dev_settings = DevelopmentSettings.from_env()
    llm_settings = LLMSettings.from_env()
    provider = OpenAICompatibleProvider(llm_settings)
    memory = SQLiteMemory()
    user_id = str(telegram_settings.allowed_user_id)
    tools = ToolRegistry()
    register_learning_tools(tools, memory, user_id)
    tutor = TutorOrchestrator(provider, tools, memory)
    app = create_app(
        telegram_settings=telegram_settings,
        mini_app_settings=mini_app_settings,
        memory=memory,
        tutor=tutor,
        learning_service=LearningService(memory, tutor),
        dev_settings=dev_settings,
    )
    app.router.on_shutdown.append(provider.aclose)
    return app


def main() -> None:
    try:
        load_dotenv()
        host = os.environ.get("API_HOST", "127.0.0.1").strip()
        try:
            port = int(os.environ.get("API_PORT", "8000"))
        except ValueError as exc:
            raise ConfigurationError("API_PORT must be an integer") from exc
        try:
            is_loopback = host.casefold() == "localhost" or ip_address(host).is_loopback
        except ValueError:
            is_loopback = False
        if not is_loopback or not 1 <= port <= 65535:
            raise ConfigurationError("API_HOST and API_PORT are invalid")
        uvicorn.run(
            build_api_application(),
            host=host,
            port=port,
            log_level="info",
        )
    except ConfigurationError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
