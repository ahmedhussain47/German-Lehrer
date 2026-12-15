from dataclasses import dataclass

import pytest

from deutsch_lehrer.llm.models import ToolCall
from deutsch_lehrer.tools.registry import ToolRegistry


@dataclass(frozen=True)
class SearchArguments:
    query: str


async def search(arguments: SearchArguments) -> object:
    return {"query": arguments.query}


def make_registry() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        "search",
        "Search learning material.",
        SearchArguments,
        {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
            "additionalProperties": False,
        },
        search,
    )
    return registry


@pytest.mark.asyncio
async def test_registry_validates_and_executes_typed_arguments() -> None:
    result = await make_registry().execute(
        ToolCall("call-1", "search", '{"query":"Nebensätze"}')
    )

    assert result.succeeded
    assert "Nebensätze" in result.content


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "arguments", "error"),
    [
        ("search", "{invalid", "invalid_arguments"),
        ("search", "[]", "invalid_arguments"),
        ("search", '{"query":4}', "invalid_arguments"),
        ("unknown", "{}", "unknown_tool"),
    ],
)
async def test_registry_reports_invalid_calls(
    name: str, arguments: str, error: str
) -> None:
    result = await make_registry().execute(ToolCall("call-1", name, arguments))

    assert not result.succeeded
    assert f'"error":"{error}"' in result.content
