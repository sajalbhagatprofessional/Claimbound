"""Shared pieces for the model adapters: safe HTTP, error mapping, number parsing."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn, Protocol

import httpx

from claimbound.errors import (
    BadKey,
    ModelUnavailable,
    QuotaExhausted,
    RateLimited,
    RequestRejected,
    TemporaryFailure,
)
from claimbound.types import ModelReply, ModelRequest

STRUCTURED_FORMATS = ("json_schema", "json_object", "plain")


class UnsupportedFormat(RequestRejected):
    """The provider refused the requested structured-output format."""


class StructuredProvider(Protocol):
    """A model provider that can also name the structured-output format to use."""

    supported_formats: tuple[str, ...]

    async def complete(self, model: str, request: ModelRequest) -> ModelReply: ...

    async def complete_with_format(
        self, model: str, request: ModelRequest, output_format: str
    ) -> ModelReply: ...


def redact(text: str, *secrets: str) -> str:
    """Remove every known key from text before it can reach an error or log."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def snippet(text: str, limit: int = 400) -> str:
    """Make a short, single-line view of a provider message."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit] + "..."


def token_count(value: Any) -> int | None:
    """Accept only a non-negative whole number of tokens."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    return None


def cost_micros(value: Any) -> int | None:
    """Convert a provider-reported dollar cost to whole micro-dollars."""
    if isinstance(value, bool) or value is None:
        return None
    if not isinstance(value, (int, float, str)):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount < 0:
        return None
    micros = (amount * Decimal(1_000_000)).to_integral_value(rounding=ROUND_HALF_UP)
    return int(micros)


def parse_retry_after(value: str | None) -> float | None:
    """Read a Retry-After header in seconds or HTTP-date form."""
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - datetime.now(UTC)).total_seconds()
    if seconds < 0:
        return None
    return seconds


def parse_reset_time(value: str | None) -> datetime | None:
    """Read a reset time given as ISO 8601 or HTTP-date."""
    if not value:
        return None
    text = value.strip()
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError, OverflowError):
            return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return when.astimezone(UTC)


_QUOTA_PHRASES = (
    "insufficient_quota",
    "insufficient quota",
    "exceeded your current quota",
    "quota exceeded",
    "quota exhausted",
    "quota is exhausted",
    "spend limit",
    "spending limit",
    "usage limit",
    "api usage limits",
    "billing hard limit",
    "credit balance",
    "insufficient credit",
    "out of credits",
    "enforced_spend_limit_reached",
    "monthly spend cap",
)

_MODEL_UNAVAILABLE_PHRASES = (
    "model_not_found",
    "model not found",
    "model does not exist",
    "invalid model",
    "unknown model",
    "not a valid model",
    "model is not available",
    "model unavailable",
    "model_not_allowed",
    "model is not allowed",
    "model is not supported",
    "model is deprecated",
    "model has been deprecated",
    "model has been decommissioned",
    "model is decommissioned",
    "does not support this model",
    "not allowed to use model",
    "no endpoints found",
    "no endpoints available",
)

_FORMAT_WORDS = (
    "response_format",
    "json_schema",
    "json schema",
    "structured output",
    "structured-output",
    "output_config",
    "output_format",
    "output format",
    "json_object",
    "json object",
    "json mode",
    "strict",
)

_FORMAT_REJECTION_WORDS = (
    "not supported",
    "unsupported",
    "not available",
    "unknown",
    "unrecognized",
    "invalid",
    "not allowed",
    "does not support",
    "not permitted",
    "only supported",
    "must be",
    "extra fields",
    "extra inputs",
    "extra_forbidden",
    "failed to parse",
    "schema",
)


def looks_like_quota(text: str) -> bool:
    return any(phrase in text for phrase in _QUOTA_PHRASES)


def looks_like_model_unavailable(text: str) -> bool:
    return any(phrase in text for phrase in _MODEL_UNAVAILABLE_PHRASES)


def looks_like_format_rejection(text: str) -> bool:
    return any(word in text for word in _FORMAT_WORDS) and any(
        word in text for word in _FORMAT_REJECTION_WORDS
    )


def looks_like_rate_limit(text: str) -> bool:
    return any(
        phrase in text
        for phrase in (
            "rate limit",
            "rate_limit",
            "too many requests",
            "try again in",
        )
    )


def _quota_reset(headers: Mapping[str, str]) -> datetime | None:
    for name in (
        "anthropic-ratelimit-requests-reset",
        "x-ratelimit-reset-requests",
        "x-ratelimit-reset-tokens",
    ):
        reset = parse_reset_time(headers.get(name))
        if reset is not None:
            return reset
    return None


def raise_provider_error(
    *,
    status: int,
    headers: Mapping[str, str],
    haystack: str,
    message: str,
    output_format: str,
) -> NoReturn:
    """Map one HTTP or in-body provider failure to the six error types."""
    lowered = haystack.lower()
    if looks_like_quota(lowered):
        raise QuotaExhausted(_quota_reset(headers), message)
    if status == 402:
        raise QuotaExhausted(_quota_reset(headers), message)
    if status == 429:
        raise RateLimited(parse_retry_after(headers.get("retry-after")), message)
    if status == 401:
        raise BadKey(message)
    if status == 403:
        if looks_like_model_unavailable(lowered):
            raise ModelUnavailable(message)
        raise BadKey(message)
    if status == 404 or looks_like_model_unavailable(lowered):
        raise ModelUnavailable(message)
    if status in (408, 425) or status >= 500:
        raise TemporaryFailure(message)
    if 400 <= status < 500:
        if output_format != "plain" and looks_like_format_rejection(lowered):
            raise UnsupportedFormat(message)
        raise RequestRejected(message)
    if output_format != "plain" and looks_like_format_rejection(lowered):
        raise UnsupportedFormat(message)
    if looks_like_rate_limit(lowered):
        raise RateLimited(parse_retry_after(headers.get("retry-after")), message)
    raise TemporaryFailure(message)


def load_json(response: httpx.Response) -> Any | None:
    """Return decoded JSON, or None when a provider sent a non-JSON body."""
    try:
        return response.json()
    except ValueError:
        return None


class HttpProvider:
    """Shared asynchronous HTTP client for model adapters.

    The API key lives only in headers and is removed from any error text.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key must not be empty")
        if not base_url:
            raise ValueError("base_url must not be empty")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(transport=transport, timeout=None)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> HttpProvider:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _clean(self, text: str) -> str:
        return redact(text, self._api_key)

    def _error_detail(self, response: httpx.Response, data: Any) -> tuple[str, str]:
        """Return (message, haystack) with keys removed."""
        parts: list[str] = []
        if isinstance(data, dict):
            error = data.get("error")
            if isinstance(error, dict):
                for key in ("message", "code", "type"):
                    value = error.get(key)
                    if value:
                        parts.append(self._clean(str(value)))
                details = error.get("details")
                if isinstance(details, dict) and details.get("error_code"):
                    parts.append(self._clean(str(details["error_code"])))
            elif error:
                parts.append(self._clean(str(error)))
            if not parts:
                for key in ("message", "detail", "code", "type"):
                    value = data.get(key)
                    if value:
                        parts.append(self._clean(str(value)))
        raw = snippet(self._clean(response.text))
        haystack = " ".join(parts + [raw])
        detail = snippet(" ".join(parts)) if parts else raw
        if not detail:
            detail = "no error message"
        return f"provider returned HTTP {response.status_code}: {detail}", haystack

    async def _post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: dict[str, Any],
        timeout_seconds: float,
    ) -> httpx.Response:
        try:
            return await self._client.post(
                url,
                headers=dict(headers),
                json=body,
                timeout=httpx.Timeout(timeout_seconds),
            )
        except httpx.TimeoutException:
            raise TemporaryFailure("provider request timed out") from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            detail = snippet(self._clean(str(exc))) or exc.__class__.__name__
            raise TemporaryFailure(f"provider connection failed: {detail}") from None
