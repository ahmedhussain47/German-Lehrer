"""Interactive terminal client for testing the tutor with OmniRoute."""

import argparse
import asyncio

from deutsch_lehrer.agent.orchestrator import (
    TriggerType,
    TutorOrchestrator,
    TutorRequest,
)
from deutsch_lehrer.config import ConfigurationError, LLMSettings
from deutsch_lehrer.llm.openai_compatible import OpenAICompatibleProvider
from deutsch_lehrer.memory.sqlite_memory import SQLiteMemory
from deutsch_lehrer.tools.domain import register_learning_tools
from deutsch_lehrer.tools.registry import ToolRegistry


async def _chat() -> None:
    settings = LLMSettings.from_env()
    provider = OpenAICompatibleProvider(settings)
    memory = SQLiteMemory()
    tools = ToolRegistry()
    register_learning_tools(tools, memory, user_id="cli-user")
    tutor = TutorOrchestrator(
        provider=provider,
        tools=tools,
        memory=memory,
    )

    print(f"Connected to {settings.base_url} using model {settings.model}.")
    print("Type /quit or /exit to end the conversation.")
    try:
        while True:
            try:
                learner_message = await asyncio.to_thread(input, "Du> ")
            except EOFError:
                break
            if learner_message.strip().casefold() in {"/quit", "/exit"}:
                break
            if not learner_message.strip():
                continue

            result = await tutor.run(
                TutorRequest(
                    user_id="cli-user",
                    trigger=TriggerType.LEARNER_MESSAGE,
                    learner_message=learner_message,
                )
            )
            print(f"Tutor> {result.answer}")
            if result.error:
                print(f"[{result.status.value}: {result.error}]")
    finally:
        await provider.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Chat with the German B2 tutor through OmniRoute."
    )
    parser.parse_args()
    try:
        asyncio.run(_chat())
    except ConfigurationError as exc:
        parser.error(str(exc))
    except KeyboardInterrupt:
        print("\nConversation ended.")


if __name__ == "__main__":
    main()
