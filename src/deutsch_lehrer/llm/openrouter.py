"""OpenRouter client: free-only, one model per request, client-side fallback chain.

Ported from German-Vocab-App's ``llm.py`` (same failure policy), made async and
budget-aware:

- 429, 5xx, 408, timeouts, provider 400 and 404 move to the next model; 401/402/403
  stop everything (same key for all models).
- ``Retry-After`` is respected (bounded), otherwise exponential backoff with jitter.
- Every request has a hard wall-clock deadline (``asyncio.wait_for``): OpenRouter can
  keep a connection alive with whitespace without ever finishing.
- Structured output: JSON schema, then JSON mode, then a strict "JSON only" prompt.
  Output is always validated; invalid output is discarded and logged.
- Each HTTP attempt is counted against the daily budget before it is sent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

import openai
from openai import AsyncOpenAI
from pydantic import ValidationError

from deutsch_lehrer.llm.budget import GENERATION, BudgetExhausted, LLMBudget
from deutsch_lehrer.settings import AppSettings

logger = logging.getLogger(__name__)

T = TypeVar("T")

MODE_SCHEMA = "json_schema"
MODE_JSON_OBJECT = "json_object"
MODE_PROMPT = "prompt_only"
MODES = (MODE_SCHEMA, MODE_JSON_OBJECT, MODE_PROMPT)
MAX_RETRY_AFTER_SECONDS = 60.0
JSON_ONLY_SUFFIX = (
    "\n\nOutput ONLY one raw JSON object. No markdown fences, no comments, no text before or "
    "after it."
)


class LLMError(RuntimeError):
    """Every model failed (or the key was refused)."""


class LLMAuthError(LLMError):
    """OpenRouter refused the key (401/402/403): no model will work."""


class MalformedResponseError(ValueError):
    """The model answered, but not with valid JSON of the expected shape."""


class RequestDeadlineError(TimeoutError):
    """No complete response within the hard wall-clock limit."""


class _ModelUnavailable(Exception):
    """This model failed; the next one may work."""


@dataclass
class LLMResult(Generic[T]):
    value: T
    model: str
    mode: str
    attempts: int


@dataclass(frozen=True)
class CallProfile:
    request_timeout: float
    total_budget: float
    primary_attempts: int
    fallback_attempts: int
    max_requests: int
    max_tokens: int


def extract_json(content: str) -> Any:
    """Parse a JSON object from model output, tolerating fences or stray text."""
    text = content.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            msg = "no JSON object found in response"
            raise MalformedResponseError(msg) from None
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            msg = f"invalid JSON: {exc.msg}"
            raise MalformedResponseError(msg) from exc


def _retry_after(error: openai.APIStatusError) -> float | None:
    headers = getattr(error.response, "headers", None) or {}
    value = headers.get("retry-after")
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _is_format_rejection(error: openai.APIStatusError) -> bool:
    text = str(error).lower()
    return error.status_code in (400, 404, 422) and any(
        k in text for k in ("response_format", "json_schema", "structured", "json mode", "schema")
    )


def _is_daily_cap(error: openai.APIStatusError) -> bool:
    text = str(error).lower()
    return error.status_code == 429 and ("per-day" in text or "per day" in text)


class OpenRouterClient:
    def __init__(
        self,
        settings: AppSettings,
        budget: LLMBudget,
        *,
        client: Any | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        settings.check_free_model_guard()
        settings.check_llm_key()
        self.settings = settings
        self.budget = budget
        self.models = settings.model_chain
        self._sleep = sleep
        self._monotonic = monotonic
        self._mode_index: dict[str, int] = {}
        self._client = client or AsyncOpenAI(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key.get_secret_value(),
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
            default_headers={
                "HTTP-Referer": settings.openrouter_site_url,
                "X-Title": settings.openrouter_app_name,
            },
        )
        self.last_model: str | None = None

    def profile(self, purpose: str) -> CallProfile:
        if purpose == GENERATION:
            timeout = float(self.settings.llm_timeout_seconds)
            return CallProfile(timeout, 300.0, 3, 2, 6, 12000)
        timeout = float(self.settings.llm_interactive_timeout_seconds)
        return CallProfile(timeout, timeout * 2.2, 2, 1, 3, 4000)

    def mode_for(self, model: str) -> str:
        return MODES[self._mode_index.get(model, 0)]

    async def complete_json(
        self,
        messages: Sequence[dict[str, str]],
        *,
        schema: dict[str, Any],
        validate: Callable[[Any], T],
        purpose: str,
        temperature: float = 0.4,
    ) -> LLMResult[T]:
        """Return validated JSON from the first model that produces it."""
        profile = self.profile(purpose)
        deadline = self._monotonic() + profile.total_budget
        state = {"requests": 0}
        failures: list[str] = []
        for index, model in enumerate(self.models):
            if self._monotonic() >= deadline:
                failures.append(f"{model}: time budget used up")
                break
            if state["requests"] >= profile.max_requests:
                failures.append(f"{model}: request cap for this call reached")
                break
            attempts = profile.primary_attempts if index == 0 else profile.fallback_attempts
            try:
                value, mode = await self._with_model(
                    model, messages, schema, validate, purpose, attempts, deadline, profile,
                    state, temperature,
                )
            except _ModelUnavailable as exc:
                failures.append(f"{model}: {exc}")
                logger.warning("Model %s failed (%s)", model, exc)
                continue
            self.last_model = model
            return LLMResult(value, model, mode, state["requests"])
        msg = "All models failed: " + "; ".join(failures)
        raise LLMError(msg)

    async def _with_model(
        self,
        model: str,
        messages: Sequence[dict[str, str]],
        schema: dict[str, Any],
        validate: Callable[[Any], T],
        purpose: str,
        max_attempts: int,
        deadline: float,
        profile: CallProfile,
        state: dict[str, int],
        temperature: float,
    ) -> tuple[T, str]:
        last: str = "unknown error"
        attempt = 0
        while attempt < max_attempts:
            attempt += 1
            if state["requests"] >= profile.max_requests:
                raise _ModelUnavailable("request cap for this call reached")
            delay = self._backoff(attempt)
            try:
                content = await self._request(
                    model, messages, schema, purpose, deadline, profile, state, temperature
                )
                try:
                    data = extract_json(content)
                    return validate(data), self.mode_for(model)
                except (ValidationError, ValueError, TypeError, KeyError) as exc:
                    reason = str(exc).splitlines()[0][:200]
                    logger.info("Discarded invalid output from %s: %s", model, reason)
                    raise MalformedResponseError(reason) from exc
            except openai.APIStatusError as exc:
                mode_index = self._mode_index.get(model, 0)
                if _is_format_rejection(exc) and mode_index < len(MODES) - 1:
                    self._mode_index[model] = mode_index + 1
                    logger.warning("%s rejected %s; using %s", model, MODES[mode_index],
                                   self.mode_for(model))
                    attempt -= 1
                    continue
                if exc.status_code in (401, 402, 403):
                    msg = f"OpenRouter refused the request (HTTP {exc.status_code}); check LLM_API_KEY"
                    raise LLMAuthError(msg) from exc
                if _is_daily_cap(exc):
                    self.budget.mark_provider_exhausted()
                    msg = "OpenRouter daily free-model limit reached"
                    raise BudgetExhausted(msg) from exc
                if exc.status_code == 404:
                    raise _ModelUnavailable("model not found (HTTP 404)") from exc
                retryable = exc.status_code in (408, 429) or exc.status_code >= 500
                if not retryable:
                    msg = f"provider error HTTP {exc.status_code}"
                    raise _ModelUnavailable(msg) from exc
                last = f"HTTP {exc.status_code}"
                if exc.status_code == 429:
                    retry_after = _retry_after(exc)
                    if retry_after is not None:
                        if retry_after > MAX_RETRY_AFTER_SECONDS:
                            msg = f"rate limited, Retry-After {retry_after:.0f}s"
                            raise _ModelUnavailable(msg) from exc
                        delay = retry_after
            except RequestDeadlineError as exc:
                raise _ModelUnavailable(str(exc)) from exc
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                last = type(exc).__name__
            except MalformedResponseError as exc:
                last = f"malformed output ({exc})"
            if attempt < max_attempts:
                if self._monotonic() + delay >= deadline:
                    msg = f"time budget used up after {attempt} attempt(s): {last}"
                    raise _ModelUnavailable(msg)
                logger.warning("%s: %s; retrying in %.1fs", model, last, delay)
                await self._sleep(delay)
        msg = f"failed after {max_attempts} attempt(s): {last}"
        raise _ModelUnavailable(msg)

    def _backoff(self, attempt: int) -> float:
        return min(30.0, 2.0 * (2 ** (attempt - 1))) + random.uniform(0, 1.5)

    async def _request(
        self,
        model: str,
        messages: Sequence[dict[str, str]],
        schema: dict[str, Any],
        purpose: str,
        deadline: float,
        profile: CallProfile,
        state: dict[str, int],
        temperature: float,
    ) -> str:
        mode = self.mode_for(model)
        payload = [dict(m) for m in messages]
        if mode != MODE_SCHEMA and payload:
            payload[-1]["content"] = payload[-1]["content"] + JSON_ONLY_SUFFIX
        remaining = deadline - self._monotonic()
        cap = min(profile.request_timeout, profile.total_budget / 1.5)
        limit = max(1.0, min(cap, remaining))
        kwargs: dict[str, Any] = {
            "model": model,  # exactly one model; never a `models` array or router
            "messages": payload,
            "temperature": temperature,
            "max_tokens": profile.max_tokens,
            "timeout": limit,
        }
        if mode == MODE_SCHEMA:
            kwargs["response_format"] = {"type": "json_schema", "json_schema": schema}
        elif mode == MODE_JSON_OBJECT:
            kwargs["response_format"] = {"type": "json_object"}

        usage_id = self.budget.acquire(model, purpose)  # raises BudgetExhausted
        state["requests"] += 1
        started = self._monotonic()
        outcome = "error"
        prompt_tokens = completion_tokens = 0
        try:
            try:
                response = await asyncio.wait_for(
                    self._client.chat.completions.create(**kwargs), timeout=limit
                )
            except TimeoutError as exc:
                outcome = "deadline"
                msg = f"no complete response within {limit:.0f}s"
                raise RequestDeadlineError(msg) from exc
            except openai.APIStatusError as exc:
                outcome = f"http_{exc.status_code}"
                raise
            usage = getattr(response, "usage", None)
            prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
            choices = getattr(response, "choices", None)
            if not choices:
                outcome = "no_choices"
                msg = "response had no choices"
                raise MalformedResponseError(msg)
            content = choices[0].message.content
            if not content or not content.strip():
                outcome = "empty"
                msg = "empty message content"
                raise MalformedResponseError(msg)
            outcome = "ok"
            return content
        finally:
            self.budget.finish(
                usage_id,
                outcome,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=int((self._monotonic() - started) * 1000),
            )

    async def aclose(self) -> None:
        close = getattr(self._client, "close", None)
        if close is not None:
            result = close()
            if asyncio.iscoroutine(result):
                await result


async def probe_models(settings: AppSettings, budget: LLMBudget) -> list[tuple[str, bool, str]]:
    """Send one tiny prompt per chain model (each counts against the budget)."""
    client = OpenRouterClient(settings, budget)
    results: list[tuple[str, bool, str]] = []
    try:
        for model in client.models:
            usage_id = budget.acquire(model, "probe")
            started = time.monotonic()
            try:
                response = await asyncio.wait_for(
                    client._client.chat.completions.create(
                        model=model,
                        messages=[{"role": "user", "content": "Antworte nur mit dem Wort: Hallo"}],
                        max_tokens=800,
                        timeout=60,
                    ),
                    timeout=70,
                )
                text = (response.choices[0].message.content or "").strip() if response.choices else ""
                budget.finish(usage_id, "ok" if text else "empty",
                              latency_ms=int((time.monotonic() - started) * 1000))
                results.append((model, bool(text), f"{text[:30]!r} in {time.monotonic() - started:.1f}s"))
            except openai.APIStatusError as exc:
                budget.finish(usage_id, f"http_{exc.status_code}")
                results.append((model, False, f"HTTP {exc.status_code}"))
            except (TimeoutError, openai.APIError) as exc:
                budget.finish(usage_id, "error")
                results.append((model, False, type(exc).__name__))
            await asyncio.sleep(2)
    finally:
        await client.aclose()
    return results
