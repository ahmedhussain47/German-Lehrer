"""LLM provider chain: free tiers only, one model per request, client-side fallback.

The chain is a list of ``provider + model`` entries (Gemini -> GitHub Models ->
OpenRouter by default), each provider an OpenAI-compatible endpoint with its own key,
timeouts, attempts and daily budget. Failure policy (ported from German-Vocab-App):

- 429, 5xx, 408, timeouts, provider 400 and 404 move to the next entry; 401/402/403
  skip the rest of that provider (same key for all its models).
- A "per day" 429 marks the provider (OpenRouter) or the model (Gemini, GitHub) as
  exhausted until the next UTC day; the chain moves on.
- ``Retry-After`` (or Gemini's ``retryDelay``) is respected, bounded; otherwise
  exponential backoff with jitter.
- Every request has a hard wall-clock deadline (``asyncio.wait_for``).
- Structured output: JSON schema, then JSON mode, then a strict "JSON only" prompt.
  Output is always validated; invalid output is discarded and logged.
- Each HTTP attempt is counted against its provider's daily budget before it is sent.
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

from deutsch_lehrer.llm.budget import GENERATION, BudgetBook, BudgetExhausted, LLMBudget
from deutsch_lehrer.settings import AppSettings, ProviderConfig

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
    """Every model failed (or every key was refused)."""


class LLMAuthError(LLMError):
    """The provider refused the key (401/402/403): none of its models will work."""


class MalformedResponseError(ValueError):
    """The model answered, but not with valid JSON of the expected shape."""


class RequestDeadlineError(TimeoutError):
    """No complete response within the hard wall-clock limit."""


class _ModelUnavailable(Exception):
    """This model failed; the next one may work."""


class _ProviderUnavailable(Exception):
    """Skip every remaining model of this provider."""

    def __init__(self, message: str, kind: str) -> None:
        super().__init__(message)
        self.kind = kind  # "auth" | "exhausted"


@dataclass
class LLMResult(Generic[T]):
    value: T
    model: str
    mode: str
    attempts: int
    provider: str = "openrouter"

    @property
    def source(self) -> str:
        """``provider:model``: stored with everything the model produced."""
        return f"{self.provider}:{self.model}"


@dataclass(frozen=True)
class CallProfile:
    request_timeout: float
    total_budget: float
    primary_attempts: int
    fallback_attempts: int
    max_requests: int
    max_tokens: int


@dataclass
class Provider:
    """A live chain entry: config plus its HTTP client and budget."""

    config: ProviderConfig
    client: Any
    budget: LLMBudget

    @property
    def name(self) -> str:
        return self.config.name

    @property
    def models(self) -> tuple[str, ...]:
        return self.config.models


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


_RETRY_DELAY = re.compile(r"retry[_ ]?delay\W+(\d+(?:\.\d+)?)s", re.IGNORECASE)


def _retry_after(error: openai.APIStatusError) -> float | None:
    headers = getattr(error.response, "headers", None) or {}
    value = headers.get("retry-after")
    if value is not None:
        try:
            return max(0.0, float(value))
        except ValueError:
            pass
    match = _RETRY_DELAY.search(str(error))  # Gemini puts it in the error body
    return max(0.0, float(match.group(1))) if match else None


def _is_format_rejection(error: openai.APIStatusError) -> bool:
    text = str(error).lower()
    return error.status_code in (400, 404, 422) and any(
        k in text for k in ("response_format", "json_schema", "structured", "json mode", "schema")
    )


def _is_daily_cap(error: openai.APIStatusError) -> bool:
    text = re.sub(r"[\s_-]", "", str(error).lower())
    return error.status_code == 429 and ("perday" in text or "dailylimit" in text)


def make_client(config: ProviderConfig) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=config.base_url,
        api_key=config.api_key,
        timeout=config.request_timeout,
        max_retries=0,
        default_headers=dict(config.headers) or None,
    )


class LLMChain:
    def __init__(
        self,
        providers: Sequence[Provider],
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        skipped: Sequence[str] = (),
    ) -> None:
        self.providers = list(providers)
        self.skipped = list(skipped)
        self.budget = BudgetBook({p.name: p.budget for p in self.providers})
        self._sleep = sleep
        self._monotonic = monotonic
        self._mode_index: dict[tuple[str, str], int] = {}
        self.last_model: str | None = None
        self.last_provider: str | None = None

    @property
    def models(self) -> list[str]:
        return [m for p in self.providers for m in p.models]

    @property
    def entries(self) -> list[tuple[Provider, str]]:
        return [(p, m) for p in self.providers for m in p.models]

    def profile(self, purpose: str) -> CallProfile:
        extra = max(0, len(self.providers) - 1)
        first = self.providers[0].config if self.providers else None
        if purpose == GENERATION:
            timeout = first.request_timeout if first else 150.0
            return CallProfile(timeout, 300.0 + 120.0 * extra, 3, 2, 6 + 2 * extra, 12000)
        timeout = first.interactive_timeout if first else 45.0
        total = timeout * 2.2
        if extra:
            total = min(180.0, max(total, sum(p.config.interactive_timeout for p in
                                               self.providers) * 1.3))
        return CallProfile(timeout, total, 2, 1, 3 + 2 * extra, 4000)

    def mode_for(self, model: str, provider: str | None = None) -> str:
        key = (provider or self._provider_of(model), model)
        return MODES[self._mode_index.get(key, 0)]

    def _provider_of(self, model: str) -> str:
        for p in self.providers:
            if model in p.models:
                return p.name
        return ""

    async def complete_json(
        self,
        messages: Sequence[dict[str, str]],
        *,
        schema: dict[str, Any],
        validate: Callable[[Any], T],
        purpose: str,
        temperature: float = 0.4,
    ) -> LLMResult[T]:
        """Return validated JSON from the first chain entry that produces it."""
        if not self.providers:
            msg = "No LLM provider is configured (" + "; ".join(self.skipped) + ")"
            raise LLMError(msg)
        profile = self.profile(purpose)
        deadline = self._monotonic() + profile.total_budget
        state = {"requests": 0}
        failures: list[str] = []
        kinds: list[str] = []
        for provider in self.providers:
            if provider.budget.provider_exhausted() or provider.budget.remaining(purpose) <= 0:
                failures.append(f"{provider.name}: daily budget used up")
                kinds.append("exhausted")
                continue
            timeout = (provider.config.request_timeout if purpose == GENERATION
                       else provider.config.interactive_timeout)
            for index, model in enumerate(provider.models):
                label = f"{provider.name}:{model}"
                if self._monotonic() >= deadline:
                    failures.append(f"{label}: time budget used up")
                    kinds.append("time")
                    break
                if state["requests"] >= profile.max_requests:
                    failures.append(f"{label}: request cap for this call reached")
                    kinds.append("cap")
                    break
                if provider.budget.model_exhausted(model):
                    failures.append(f"{label}: daily limit reached")
                    kinds.append("exhausted")
                    continue
                attempts = (min(profile.primary_attempts, provider.config.max_attempts)
                            if index == 0 else profile.fallback_attempts)
                try:
                    value, mode = await self._with_model(
                        provider, model, messages, schema, validate, purpose, attempts,
                        deadline, profile, timeout, state, temperature,
                    )
                except _ModelUnavailable as exc:
                    failures.append(f"{label}: {exc}")
                    kinds.append("model")
                    logger.warning("Model %s failed (%s)", label, exc)
                    continue
                except _ProviderUnavailable as exc:
                    failures.append(f"{provider.name}: {exc}")
                    kinds.append(exc.kind)
                    logger.warning("Provider %s skipped (%s)", provider.name, exc)
                    break
                self.last_model, self.last_provider = model, provider.name
                return LLMResult(value, model, mode, state["requests"], provider.name)
            else:
                continue
            if kinds and kinds[-1] in {"time", "cap"}:
                break
        msg = "All models failed: " + "; ".join(failures)
        if kinds and all(k == "auth" for k in kinds):
            raise LLMAuthError(msg)
        if kinds and all(k == "exhausted" for k in kinds):
            raise BudgetExhausted(msg)
        raise LLMError(msg)

    async def _with_model(
        self,
        provider: Provider,
        model: str,
        messages: Sequence[dict[str, str]],
        schema: dict[str, Any],
        validate: Callable[[Any], T],
        purpose: str,
        max_attempts: int,
        deadline: float,
        profile: CallProfile,
        timeout: float,
        state: dict[str, int],
        temperature: float,
    ) -> tuple[T, str]:
        last: str = "unknown error"
        attempt = 0
        key = (provider.name, model)
        while attempt < max_attempts:
            attempt += 1
            if state["requests"] >= profile.max_requests:
                raise _ModelUnavailable("request cap for this call reached")
            delay = self._backoff(attempt)
            try:
                content = await self._request(
                    provider, model, messages, schema, purpose, deadline, profile, timeout,
                    state, temperature,
                )
                try:
                    data = extract_json(content)
                    return validate(data), self.mode_for(model, provider.name)
                except (ValidationError, ValueError, TypeError, KeyError) as exc:
                    reason = str(exc).splitlines()[0][:200]
                    logger.info("Discarded invalid output from %s:%s: %s", provider.name, model,
                                reason)
                    raise MalformedResponseError(reason) from exc
            except BudgetExhausted as exc:
                raise _ProviderUnavailable("local daily budget used up", "exhausted") from exc
            except openai.APIStatusError as exc:
                mode_index = self._mode_index.get(key, 0)
                if _is_format_rejection(exc) and mode_index < len(MODES) - 1:
                    self._mode_index[key] = mode_index + 1
                    logger.warning("%s:%s rejected %s; using %s", provider.name, model,
                                   MODES[mode_index], self.mode_for(model, provider.name))
                    attempt -= 1
                    continue
                if exc.status_code in (401, 402, 403):
                    msg = f"{provider.name} refused the key (HTTP {exc.status_code})"
                    raise _ProviderUnavailable(msg, "auth") from exc
                if _is_daily_cap(exc):
                    if provider.config.daily_cap_scope == "model":
                        provider.budget.mark_model_exhausted(model)
                        raise _ModelUnavailable("daily free limit reached") from exc
                    provider.budget.mark_provider_exhausted()
                    raise _ProviderUnavailable("daily free limit reached", "exhausted") from exc
                if exc.status_code in (404, 410):
                    msg = f"model not found (HTTP {exc.status_code})"
                    raise _ModelUnavailable(msg) from exc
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
                logger.warning("%s:%s: %s; retrying in %.1fs", provider.name, model, last, delay)
                await self._sleep(delay)
        msg = f"failed after {max_attempts} attempt(s): {last}"
        raise _ModelUnavailable(msg)

    def _backoff(self, attempt: int) -> float:
        return min(30.0, 2.0 * (2 ** (attempt - 1))) + random.uniform(0, 1.5)

    async def _request(
        self,
        provider: Provider,
        model: str,
        messages: Sequence[dict[str, str]],
        schema: dict[str, Any],
        purpose: str,
        deadline: float,
        profile: CallProfile,
        timeout: float,
        state: dict[str, int],
        temperature: float,
    ) -> str:
        mode = self.mode_for(model, provider.name)
        payload = [dict(m) for m in messages]
        if mode != MODE_SCHEMA and payload:
            payload[-1]["content"] = payload[-1]["content"] + JSON_ONLY_SUFFIX
        remaining = deadline - self._monotonic()
        cap = min(timeout, profile.total_budget / 1.5)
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

        usage_id = provider.budget.acquire(model, purpose)  # raises BudgetExhausted
        state["requests"] += 1
        started = self._monotonic()
        outcome = "error"
        prompt_tokens = completion_tokens = 0
        try:
            try:
                response = await asyncio.wait_for(
                    provider.client.chat.completions.create(**kwargs), timeout=limit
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
            provider.budget.finish(
                usage_id,
                outcome,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=int((self._monotonic() - started) * 1000),
            )

    async def aclose(self) -> None:
        for provider in self.providers:
            close = getattr(provider.client, "close", None)
            if close is not None:
                result = close()
                if asyncio.iscoroutine(result):
                    await result


class OpenRouterClient(LLMChain):
    """The Phase 1 single-provider chain: OpenRouter free models only."""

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
        config = _openrouter_config(settings)
        super().__init__(
            [Provider(config, client or make_client(config), budget)],
            sleep=sleep, monotonic=monotonic,
        )
        self.budget = budget  # type: ignore[assignment]  # Phase 1 API: the one budget

    @property
    def _client(self) -> Any:
        return self.providers[0].client

    def mode_for(self, model: str, provider: str | None = None) -> str:
        return super().mode_for(model, provider or "openrouter")


def _openrouter_config(settings: AppSettings) -> ProviderConfig:
    configs, _ = settings.model_copy(update={"llm_provider_chain": ["openrouter"]}).providers()
    return configs[0]


def build_llm_chain(
    settings: AppSettings,
    db: Any,
    *,
    clients: dict[str, Any] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    clock: Callable[[], Any] | None = None,
) -> LLMChain:
    """The configured provider chain. Providers without a key are skipped with a log line."""
    settings.check_provider_guards()
    configs, skipped = settings.providers()
    for line in skipped:
        logger.info("LLM provider %s", line)
    providers = []
    for config in configs:
        kwargs = {"clock": clock} if clock else {}
        budget = LLMBudget(db, config.daily_budget, config.generation_reserve,
                           provider=config.name, **kwargs)
        client = (clients or {}).get(config.name) or make_client(config)
        providers.append(Provider(config, client, budget))
    if not providers:
        logger.warning("No LLM provider configured: AI features are off, exercises still work")
    return LLMChain(providers, sleep=sleep, monotonic=monotonic, skipped=skipped)


async def probe_models(chain: LLMChain) -> list[tuple[str, bool, str]]:
    """Send one tiny prompt per chain entry (each counts against its provider's budget)."""
    results: list[tuple[str, bool, str]] = [(line, False, "skipped") for line in chain.skipped]
    for provider, model in chain.entries:
        label = f"{provider.name}:{model}"
        try:
            usage_id = provider.budget.acquire(model, "probe")
        except BudgetExhausted:
            results.append((label, False, "local daily budget used up"))
            continue
        started = time.monotonic()
        try:
            response = await asyncio.wait_for(
                provider.client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "Antworte nur mit dem Wort: Hallo"}],
                    max_tokens=800,
                    timeout=60,
                ),
                timeout=70,
            )
            text = (response.choices[0].message.content or "").strip() if response.choices else ""
            provider.budget.finish(usage_id, "ok" if text else "empty",
                                   latency_ms=int((time.monotonic() - started) * 1000))
            results.append((label, bool(text), f"{text[:30]!r} in {time.monotonic() - started:.1f}s"))
        except openai.APIStatusError as exc:
            provider.budget.finish(usage_id, f"http_{exc.status_code}")
            results.append((label, False, f"HTTP {exc.status_code}"))
        except (TimeoutError, openai.APIError) as exc:
            provider.budget.finish(usage_id, "error")
            results.append((label, False, type(exc).__name__))
        await asyncio.sleep(2)
    return results
