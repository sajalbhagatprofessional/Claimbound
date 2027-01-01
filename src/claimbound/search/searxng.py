"""SearXNG search adapter: JSON API, with blocked-engine failures reported as errors."""

from __future__ import annotations

from typing import Any

import httpx

from claimbound.search.base import (
    SearchBlocked,
    SearchHttpClient,
    SearchRequestRejected,
    SearchTemporaryFailure,
    make_hit,
    parse_retry_after,
    search_endpoint,
    snippet,
    validate_search_input,
)
from claimbound.types import SearchHit

_BLOCKED_ENGINE_MARKERS = (
    "blocked",
    "captcha",
    "access denied",
    "forbidden",
    "suspend",
    "too many requests",
    "rate limit",
    "challenge",
    "robot",
    "denied",
    "unauthori",
    "not allowed",
    "refused",
)


def _parse_engine_failures(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    failures: list[str] = []
    for item in value:
        if isinstance(item, (list, tuple)):
            if not item:
                continue
            engine = str(item[0])
            reason = str(item[1]) if len(item) > 1 and item[1] is not None else "failed"
            failures.append(f"{engine}: {reason}")
        elif isinstance(item, dict):
            engine = str(item.get("engine") or item.get("name") or "engine")
            reason = str(item.get("error") or item.get("reason") or item.get("message") or "failed")
            failures.append(f"{engine}: {reason}")
        elif isinstance(item, str) and item.strip():
            failures.append(item.strip())
    return failures


def _raise_engine_failures(failures: list[str]) -> None:
    summary = snippet("; ".join(failures), 300)
    lowered = " ".join(failures).lower()
    if any(marker in lowered for marker in _BLOCKED_ENGINE_MARKERS):
        raise SearchBlocked(f"SearXNG engines were blocked: {summary}")
    raise SearchTemporaryFailure(f"SearXNG engines failed: {summary}")


class SearxngSearch(SearchHttpClient):
    """Call a SearXNG instance's JSON search endpoint."""

    service_name = "SearXNG"

    def __init__(
        self,
        url: str,
        *,
        price_micros: int = 0,
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        endpoint = search_endpoint(url, error_name="url")
        super().__init__(
            api_key=None,
            base_url=endpoint,
            price_micros=price_micros,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
        self._endpoint = endpoint

    async def search(self, query: str, limit: int, language: str | None) -> list[SearchHit]:
        query, limit, language = validate_search_input(query, limit, language)
        params: dict[str, Any] = {"q": query, "format": "json"}
        if language is not None:
            params["language"] = language
        response = await self._request("GET", self._endpoint, params=params)
        if response.status_code >= 400:
            self._raise_http_error(response)

        data = self._json_or_none(response)
        if not isinstance(data, dict):
            raise SearchTemporaryFailure("SearXNG returned a non-JSON or malformed response")

        failures = _parse_engine_failures(data.get("unresponsive_engines"))
        raw_results = data.get("results")
        if not isinstance(raw_results, list):
            if failures:
                _raise_engine_failures(failures)
            raise SearchTemporaryFailure("SearXNG returned a malformed response")

        hits = []
        for item in raw_results:
            if not isinstance(item, dict):
                continue
            hit = make_hit(
                url=item.get("url"),
                title=item.get("title"),
                snippet=item.get("content"),
                published_at=item.get("publishedDate"),
            )
            if hit is not None:
                hits.append(hit)
        hits = hits[:limit]

        if not hits and failures:
            _raise_engine_failures(failures)
        return hits

    def _raise_http_error(self, response: httpx.Response) -> None:
        message = self._error_detail(response)
        status = response.status_code
        if status in (401, 403):
            if status == 403:
                raise SearchBlocked(
                    f"{message}; check that the SearXNG instance allows JSON output"
                )
            raise SearchBlocked(message)
        if status == 429:
            raise SearchTemporaryFailure(
                message,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        if 400 <= status < 500:
            raise SearchRequestRejected(message)
        raise SearchTemporaryFailure(message)


__all__ = ["SearxngSearch"]
