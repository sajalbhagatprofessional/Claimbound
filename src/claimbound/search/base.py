"""Shared search errors, input checks and redacted HTTP helpers."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import urlsplit

import httpx

from claimbound.redaction import redact
from claimbound.types import SearchHit

try:
    _VERSION = version("claimbound")
except PackageNotFoundError:  # pragma: no cover - only without install metadata
    _VERSION = "0.0.1"

USER_AGENT = f"Claimbound/{_VERSION} (+https://github.com/sajalbhagatprofessional/Claimbound)"


class SearchError(Exception):
    """A search service could not answer this request."""


class SearchBlocked(SearchError):
    """Engines or the service refused automated search; this is not an empty result."""


class SearchAuthError(SearchError):
    """The search service refused the account key or access."""


class SearchQuotaExhausted(SearchError):
    """The search account is out of credits or plan quota."""


class SearchRequestRejected(SearchError):
    """The search service rejected this request and would reject it unchanged."""


class SearchTemporaryFailure(SearchError):
    """A timeout, rate limit, dropped connection, or server error; safe to retry."""

    def __init__(
        self,
        message: str = "search service is temporarily unavailable",
        *,
        retry_after: float | None = None,
    ) -> None:
        if retry_after is not None and retry_after < 0:
            raise ValueError("retry_after must not be negative")
        self.retry_after = retry_after
        super().__init__(message)


def search_endpoint(base_url: str, *, error_name: str = "base_url") -> str:
    """Normalize a service root to its ``/search`` endpoint."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError(f"{error_name} must not be empty")
    base = base_url.strip().rstrip("/")
    parts = urlsplit(base)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError(f"{error_name} must be an http(s) URL")
    return base if base.endswith("/search") else f"{base}/search"


def snippet(text: str, limit: int = 400) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[:limit] + "..."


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


def validate_search_input(query: Any, limit: Any, language: Any) -> tuple[str, int, str | None]:
    """Validate the shared ``search`` arguments and normalize the query and language."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must not be empty")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive whole number")
    if language is not None and not isinstance(language, str):
        raise ValueError("language must be a string or None")
    normalized_language = language.strip() if isinstance(language, str) else None
    if not normalized_language:
        normalized_language = None
    return query.strip(), limit, normalized_language


def make_hit(
    *,
    url: Any,
    title: Any,
    snippet: Any = "",
    published_at: Any = None,
) -> SearchHit | None:
    """Build a SearchHit when the result has a usable URL, otherwise skip it."""
    if not isinstance(url, str) or not url.strip():
        return None
    return SearchHit(
        url=url.strip(),
        title=title if isinstance(title, str) else "",
        snippet=snippet if isinstance(snippet, str) else "",
        published_at=(
            published_at if isinstance(published_at, str) and published_at.strip() else None
        ),
    )


class SearchHttpClient:
    """Asynchronous HTTP base for search adapters; keys never appear in errors."""

    service_name = "search"

    def __init__(
        self,
        *,
        api_key: str | None,
        base_url: str,
        price_micros: int,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError("base_url must not be empty")
        if api_key is not None and (not isinstance(api_key, str) or not api_key):
            raise ValueError("api_key must not be empty")
        if isinstance(price_micros, bool) or not isinstance(price_micros, int) or price_micros < 0:
            raise ValueError("price_micros must be a non-negative whole number")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be greater than zero")
        self._api_key = api_key or ""
        self.price_micros = price_micros
        self._timeout_seconds = float(timeout_seconds)
        # Ignore env proxies: a local SearXNG must stay local, and search
        # keys go only to the chosen service (architecture section 10).
        self._client = httpx.AsyncClient(
            transport=transport,
            timeout=None,
            trust_env=False,
            headers={"User-Agent": USER_AGENT},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> SearchHttpClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def _clean(self, text: str) -> str:
        return redact(text, self._api_key)

    def _json_or_none(self, response: httpx.Response) -> Any | None:
        try:
            return response.json()
        except ValueError:
            return None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        kwargs: dict[str, Any] = {}
        if params is not None:
            kwargs["params"] = dict(params)
        if json_body is not None:
            kwargs["json"] = json_body
        try:
            return await self._client.request(
                method,
                url,
                headers=dict(headers) if headers is not None else None,
                timeout=httpx.Timeout(self._timeout_seconds),
                **kwargs,
            )
        except httpx.TimeoutException:
            raise SearchTemporaryFailure(f"{self.service_name} request timed out") from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            detail = snippet(self._clean(str(exc))) or exc.__class__.__name__
            raise SearchTemporaryFailure(
                f"{self.service_name} connection failed: {detail}"
            ) from None

    def _error_detail(self, response: httpx.Response) -> str:
        """Return a redacted, single-line HTTP error message."""
        data = self._json_or_none(response)
        parts: list[str] = []

        def add(value: Any) -> None:
            if isinstance(value, str):
                cleaned = self._clean(value.strip())
                if cleaned:
                    parts.append(cleaned)
            elif isinstance(value, dict):
                for key in ("error", "message", "detail", "msg", "tag"):
                    if key in value:
                        add(value[key])
            elif isinstance(value, list):
                for item in value:
                    add(item)

        if isinstance(data, dict):
            for key in ("error", "detail", "message", "tag"):
                if key in data:
                    add(data[key])
        raw = snippet(self._clean(response.text))
        detail = snippet(" ".join(parts)) if parts else raw
        if not detail:
            detail = "no error message"
        return f"{self.service_name} returned HTTP {response.status_code}: {detail}"


__all__ = [
    "USER_AGENT",
    "SearchAuthError",
    "SearchBlocked",
    "SearchError",
    "SearchHttpClient",
    "SearchQuotaExhausted",
    "SearchRequestRejected",
    "SearchTemporaryFailure",
    "make_hit",
    "parse_retry_after",
    "search_endpoint",
    "snippet",
    "validate_search_input",
]
