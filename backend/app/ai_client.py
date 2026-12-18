"""Shared asynchronous OpenRouter client for specialized backend agents."""

import asyncio
import json
import logging
import math
from dataclasses import dataclass
from datetime import datetime, time, timezone
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, settings
from app.database import SessionLocal
from app.models import LLMUsage

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)
OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_RETRY_AFTER_SECONDS = 10.0


class OpenRouterError(Exception):
    """Sanitized OpenRouter failure; never includes provider response content."""

    def __init__(self, code: str, message: str, *, retryable: bool = False):
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.message = message


class OpenRouterBudgetExceeded(OpenRouterError):
    def __init__(self):
        super().__init__(
            "daily_budget_exceeded",
            "The configured daily AI usage budget has been reached",
        )


@dataclass(frozen=True)
class LLMResult:
    data: BaseModel
    requested_model: str
    model_used: str
    generation_id: str | None
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_usd: Decimal


class OpenRouterClient:
    """Single-key OpenRouter client with validation, retries, and usage accounting."""

    def __init__(
        self,
        config: Settings = settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        session_factory: async_sessionmaker[AsyncSession] = SessionLocal,
        sleep=asyncio.sleep,
    ) -> None:
        self.config = config
        self.http_client = http_client
        self.session_factory = session_factory
        self._sleep = sleep

    async def complete_json(
        self,
        *,
        messages: list[dict[str, str]],
        response_model: type[T],
        agent_name: str,
        incident_id: int | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
    ) -> LLMResult:
        api_key = self.config.openrouter_api_key
        if api_key is None:
            raise OpenRouterError("not_configured", "OpenRouter is not configured")
        if not isinstance(messages, list) or not messages or any(
            not isinstance(m, dict)
            or m.get("role") not in {"system", "user", "assistant"}
            or not isinstance(m.get("content"), str)
            for m in messages
        ):
            raise OpenRouterError("invalid_messages", "AI messages are invalid")
        if not agent_name or len(agent_name) > 100:
            raise OpenRouterError("invalid_agent_name", "Agent name is invalid")

        requested_model = model or self.config.openrouter_model
        selected_tokens = max_tokens or self.config.openrouter_max_tokens
        if selected_tokens < 1 or selected_tokens > self.config.openrouter_max_tokens:
            raise OpenRouterError(
                "invalid_max_tokens", "Requested token limit exceeds configured limits"
            )
        if not math.isfinite(temperature) or not 0 <= temperature <= 2:
            raise OpenRouterError("invalid_temperature", "Temperature must be between 0 and 2")
        await self._check_daily_budget()

        models = [requested_model]
        fallback = self.config.openrouter_fallback_model
        if fallback and fallback != requested_model:
            models.append(fallback)

        http = self.http_client
        if http is None:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(self.config.openrouter_timeout_seconds)
            ) as owned_http:
                return await self._try_models(
                    owned_http,
                    api_key.get_secret_value(),
                    models,
                    requested_model,
                    messages,
                    response_model,
                    agent_name,
                    incident_id,
                    selected_tokens,
                    temperature,
                )
        return await self._try_models(
            http,
            api_key.get_secret_value(),
            models,
            requested_model,
            messages,
            response_model,
            agent_name,
            incident_id,
            selected_tokens,
            temperature,
        )

    async def _try_models(
        self,
        http: httpx.AsyncClient,
        api_key: str,
        models: list[str],
        requested_model: str,
        messages: list[dict[str, str]],
        response_model: type[T],
        agent_name: str,
        incident_id: int | None,
        max_tokens: int,
        temperature: float,
    ) -> LLMResult:
        last_error: OpenRouterError | None = None
        for index, model in enumerate(models):
            try:
                response = await self._request_model(
                    http, api_key, model, messages, response_model, max_tokens, temperature
                )
                result = self._parse_response(response, model, requested_model, response_model)
                await self._record_usage(result, agent_name, incident_id)
                logger.info(
                    "openrouter_completion_succeeded",
                    extra={
                        "agent_name": agent_name,
                        "model_used": result.model_used,
                        "prompt_tokens": result.prompt_tokens,
                        "completion_tokens": result.completion_tokens,
                        "cost_usd": str(result.cost_usd),
                        "fallback_used": index > 0,
                    },
                )
                return result
            except OpenRouterError as exc:
                last_error = exc
                if index + 1 >= len(models) or not exc.retryable:
                    break

        assert last_error is not None
        await self._record_failure(requested_model, agent_name, incident_id, last_error.code)
        logger.warning(
            "openrouter_completion_failed",
            extra={"agent_name": agent_name, "error_code": last_error.code},
        )
        raise last_error

    async def _request_model(
        self,
        http: httpx.AsyncClient,
        api_key: str,
        model: str,
        messages: list[dict[str, str]],
        response_model: type[BaseModel],
        max_tokens: int,
        temperature: float,
    ) -> dict[str, Any]:
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
        }
        retries = self.config.openrouter_max_retries
        for attempt in range(retries + 1):
            try:
                response = await http.post(
                    OPENROUTER_CHAT_URL,
                    headers={
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            except httpx.TimeoutException:
                error = OpenRouterError(
                    "upstream_timeout", "OpenRouter request timed out", retryable=True
                )
                if attempt == retries:
                    raise error from None
                await self._sleep(min(0.25 * (2**attempt), 4.0))
                continue
            except httpx.RequestError:
                error = OpenRouterError(
                    "upstream_unavailable", "OpenRouter is temporarily unavailable", retryable=True
                )
                if attempt == retries:
                    raise error from None
                await self._sleep(min(0.25 * (2**attempt), 4.0))
                continue

            if response.is_success:
                try:
                    result = response.json()
                except ValueError:
                    raise OpenRouterError(
                        "invalid_upstream_response", "OpenRouter returned an invalid response"
                    ) from None
                if not isinstance(result, dict):
                    raise OpenRouterError(
                        "invalid_upstream_response", "OpenRouter returned an invalid response"
                    )
                return result

            retryable = response.status_code == 429 or response.status_code in {408, 500, 502, 503, 504}
            error = self._http_error(response.status_code, retryable)
            if not retryable or attempt == retries:
                raise error
            delay = self._retry_after(response.headers.get("Retry-After"), attempt)
            await self._sleep(delay)

        raise OpenRouterError("upstream_unavailable", "OpenRouter is temporarily unavailable", retryable=True)

    @staticmethod
    def _http_error(status_code: int, retryable: bool) -> OpenRouterError:
        code_by_status = {
            401: ("authentication_failed", "OpenRouter authentication failed"),
            402: ("credits_exhausted", "OpenRouter credits or key budget are unavailable"),
            403: ("access_denied", "OpenRouter denied this request"),
            408: ("upstream_timeout", "OpenRouter request timed out"),
            429: ("rate_limited", "OpenRouter request was rate limited"),
        }
        code, message = code_by_status.get(
            status_code,
            ("upstream_unavailable", "OpenRouter is temporarily unavailable")
            if retryable
            else ("request_rejected", "OpenRouter rejected the request"),
        )
        return OpenRouterError(code, message, retryable=retryable)

    async def _check_daily_budget(self) -> None:
        now = datetime.now(timezone.utc)
        start = datetime.combine(now.date(), time.min, tzinfo=timezone.utc)
        async with self.session_factory() as db:
            spent = await db.scalar(
                select(func.coalesce(func.sum(LLMUsage.cost_usd), 0)).where(
                    LLMUsage.created_at >= start,
                    LLMUsage.status == "succeeded",
                )
            )
        if Decimal(str(spent or 0)) >= Decimal(str(self.config.openrouter_daily_budget_usd)):
            raise OpenRouterBudgetExceeded()

    async def _record_usage(
        self,
        result: LLMResult,
        agent_name: str,
        incident_id: int | None,
    ) -> None:
        async with self.session_factory() as db:
            db.add(
                LLMUsage(
                    incident_id=incident_id,
                    agent_name=agent_name,
                    requested_model=result.requested_model,
                    model_used=result.model_used,
                    generation_id=result.generation_id,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    total_tokens=result.total_tokens,
                    cost_usd=result.cost_usd,
                    status="succeeded",
                    error_code=None,
                )
            )
            await db.commit()

    async def _record_failure(
        self,
        requested_model: str,
        agent_name: str,
        incident_id: int | None,
        error_code: str,
    ) -> None:
        async with self.session_factory() as db:
            db.add(
                LLMUsage(
                    incident_id=incident_id,
                    agent_name=agent_name,
                    requested_model=requested_model,
                    model_used=None,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    cost_usd=Decimal("0"),
                    status="failed",
                    error_code=error_code,
                )
            )
            await db.commit()

    @staticmethod
    def _parse_response(
        response: dict[str, Any],
        requested_variant: str,
        requested_model: str,
        response_model: type[T],
    ) -> LLMResult:
        try:
            message = response["choices"][0]["message"]["content"]
            if not isinstance(message, str):
                raise ValueError
            decoded = json.loads(message)
            data = response_model.model_validate(decoded)
            usage = response.get("usage") or {}
            if not isinstance(usage, dict):
                raise ValueError
            prompt_tokens = int(usage.get("prompt_tokens") or 0)
            completion_tokens = int(usage.get("completion_tokens") or 0)
            total_tokens = int(usage.get("total_tokens") or prompt_tokens + completion_tokens)
            cost = Decimal(str(usage.get("cost") or 0))
            if not cost.is_finite() or cost < 0 or min(prompt_tokens, completion_tokens, total_tokens) < 0:
                raise ValueError
            generation_id = response.get("id")
            if generation_id is not None and not isinstance(generation_id, str):
                generation_id = None
            used = response.get("model")
            if not isinstance(used, str) or not used:
                used = requested_variant
            return LLMResult(
                data=data,
                requested_model=requested_model,
                model_used=used[:200],
                generation_id=generation_id[:128] if generation_id else None,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                cost_usd=cost,
            )
        except (KeyError, IndexError, TypeError, ValueError, InvalidOperation, ValidationError):
            raise OpenRouterError(
                "invalid_structured_response",
                "OpenRouter returned output that did not match the required JSON schema",
            ) from None

    @staticmethod
    def _retry_after(value: str | None, attempt: int) -> float:
        if value:
            try:
                seconds = float(value)
            except ValueError:
                try:
                    parsed = parsedate_to_datetime(value)
                    seconds = (parsed - datetime.now(timezone.utc)).total_seconds()
                except (TypeError, ValueError, OverflowError):
                    seconds = 0
            if math.isfinite(seconds) and seconds > 0:
                return min(seconds, MAX_RETRY_AFTER_SECONDS)
        return min(0.5 * (2**attempt), MAX_RETRY_AFTER_SECONDS)


def get_openrouter_client() -> OpenRouterClient:
    """FastAPI dependency factory, overridable for mocked agent tests."""
    return OpenRouterClient()
