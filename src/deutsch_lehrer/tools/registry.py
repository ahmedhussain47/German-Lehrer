"""Typed registration, validation, and execution for LLM-callable tools."""

import asyncio
import json
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import MISSING, dataclass, fields, is_dataclass
from enum import Enum
from types import UnionType
from typing import (
    Any,
    Generic,
    TypeVar,
    Union,
    cast,
    get_args,
    get_origin,
    get_type_hints,
)

from deutsch_lehrer.llm.models import ToolCall, ToolDefinition

logger = logging.getLogger(__name__)
ArgsT = TypeVar("ArgsT")
ToolHandler = Callable[[ArgsT], Awaitable[object]]
_TOOL_NAME = re.compile(r"^[a-zA-Z0-9_-]+$")


class ToolValidationError(ValueError):
    """Raised when tool arguments cannot be parsed into the declared type."""


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    tool_call_id: str
    name: str
    content: str
    succeeded: bool


@dataclass(frozen=True, slots=True)
class _RegisteredTool(Generic[ArgsT]):
    definition: ToolDefinition
    argument_type: type[ArgsT]
    handler: ToolHandler[ArgsT]


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, _RegisteredTool[Any]] = {}

    def register(
        self,
        name: str,
        description: str,
        argument_type: type[ArgsT],
        parameters: Mapping[str, object],
        handler: ToolHandler[ArgsT],
    ) -> None:
        if not _TOOL_NAME.fullmatch(name):
            raise ValueError("tool name must contain only letters, digits, '_' or '-'")
        if name in self._tools:
            raise ValueError(f"tool {name!r} is already registered")
        if not description.strip():
            raise ValueError("tool description must not be empty")
        if not is_dataclass(argument_type):
            raise TypeError("tool argument_type must be a dataclass type")
        if not isinstance(parameters, Mapping) or parameters.get("type") != "object":
            raise ValueError("tool parameters must be a JSON Schema object")

        definition = ToolDefinition(name, description, dict(parameters))
        self._tools[name] = _RegisteredTool(definition, argument_type, handler)

    @property
    def definitions(self) -> tuple[ToolDefinition, ...]:
        return tuple(tool.definition for tool in self._tools.values())

    async def execute(self, call: ToolCall) -> ToolExecutionResult:
        tool = self._tools.get(call.name)
        if tool is None:
            return _failure(call, "unknown_tool", "That tool is not available.")

        try:
            arguments = _parse_arguments(tool.argument_type, call.arguments_json)
        except (ToolValidationError, TypeError, ValueError) as exc:
            return _failure(call, "invalid_arguments", str(exc))

        try:
            result = await tool.handler(arguments)
            content = json.dumps(
                {"ok": True, "result": result},
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        except ToolValidationError as exc:
            return _failure(call, "invalid_arguments", str(exc))
        except asyncio.CancelledError:
            raise
        except (
            ArithmeticError,
            AttributeError,
            KeyError,
            OSError,
            RuntimeError,
            sqlite3.Error,
            TypeError,
            ValueError,
        ) as exc:
            logger.error(
                "tool_handler_failed",
                extra={
                    "event_name": "tool_handler_failed",
                    "tool_name": call.name,
                    "tool_call_id": call.id,
                    "error_type": type(exc).__name__,
                },
            )
            return _failure(
                call,
                "execution_failed",
                "The requested tool could not be completed.",
            )

        return ToolExecutionResult(call.id, call.name, content, True)


def _parse_arguments(argument_type: type[ArgsT], raw: str) -> ArgsT:
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ToolValidationError("arguments must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ToolValidationError("arguments must be a JSON object")

    try:
        model_fields = fields(argument_type)
        hints = get_type_hints(argument_type)
    except (TypeError, NameError) as exc:
        raise ToolValidationError("tool argument type is not valid") from exc

    allowed = {item.name for item in model_fields}
    unknown = value.keys() - allowed
    if unknown:
        raise ToolValidationError(
            f"unexpected argument(s): {', '.join(sorted(unknown))}"
        )

    for item in model_fields:
        if item.name not in value:
            if item.default is MISSING and item.default_factory is MISSING:
                raise ToolValidationError(f"missing argument: {item.name}")
            continue
        if not _matches_type(value[item.name], hints.get(item.name, Any)):
            raise ToolValidationError(f"argument {item.name!r} has the wrong type")

    try:
        return cast(ArgsT, argument_type(**value))
    except (TypeError, ValueError) as exc:
        raise ToolValidationError(str(exc)) from exc


def _matches_type(value: object, annotation: object) -> bool:
    if annotation is Any or annotation is object:
        return True

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (Union, UnionType):
        return any(_matches_type(value, option) for option in args)
    if origin is list:
        item_type = args[0] if args else Any
        return isinstance(value, list) and all(
            _matches_type(item, item_type) for item in value
        )
    if origin is tuple:
        if not isinstance(value, (list, tuple)):
            return False
        if len(args) == 2 and args[1] is Ellipsis:
            return all(_matches_type(item, args[0]) for item in value)
        return len(value) == len(args) and all(
            _matches_type(item, expected)
            for item, expected in zip(value, args, strict=True)
        )
    if origin in (dict, Mapping):
        key_type, value_type = args if len(args) == 2 else (Any, Any)
        return isinstance(value, dict) and all(
            _matches_type(key, key_type) and _matches_type(item, value_type)
            for key, item in value.items()
        )
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return isinstance(value, str) and value in {
            member.value for member in annotation
        }
    if annotation is int:
        return isinstance(value, int) and not isinstance(value, bool)
    if annotation is float:
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if isinstance(annotation, type):
        return isinstance(value, annotation)
    return False


def _failure(call: ToolCall, error: str, message: str) -> ToolExecutionResult:
    content = json.dumps(
        {"ok": False, "error": error, "message": message},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return ToolExecutionResult(call.id, call.name, content, False)
