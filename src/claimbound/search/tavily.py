"""Tavily search adapter using the current Search API."""

from __future__ import annotations

import httpx

from claimbound.search.base import (
    SearchAuthError,
    SearchHttpClient,
    SearchQuotaExhausted,
    SearchRequestRejected,
    SearchTemporaryFailure,
    make_hit,
    parse_retry_after,
    search_endpoint,
    validate_search_input,
)
from claimbound.types import SearchHit

MAX_RESULTS = 20


class TavilySearch(SearchHttpClient):
    """Call Tavily's ``POST /search`` endpoint.

    ``price_micros`` is required so a paid search is never assumed to be free.
    """

    service_name = "Tavily"

    def __init__(
        self,
        *,
        api_key: str,
        price_micros: int,
        base_url: str = "https://api.tavily.com",
        timeout_seconds: float = 20.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(api_key, str) or not api_key:
            raise ValueError("api_key must not be empty")
        endpoint = search_endpoint(base_url)
        super().__init__(
            api_key=api_key,
            base_url=base_url,
            price_micros=price_micros,
            timeout_seconds=timeout_seconds,
            transport=transport,
        )
        self._endpoint = endpoint

    async def search(self, query: str, limit: int, language: str | None) -> list[SearchHit]:
        query, limit, language = validate_search_input(query, limit, language)
        body: dict[str, object] = {
            "query": query,
            "max_results": min(limit, MAX_RESULTS),
            "search_depth": "basic",
            "include_published_date": True,
        }
        if language is not None:
            body["language"] = language
        response = await self._request(
            "POST",
            self._endpoint,
            json_body=body,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
        )
        if response.status_code >= 400:
            self._raise_http_error(response)

        data = self._json_or_none(response)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SearchTemporaryFailure("Tavily returned a non-JSON or malformed response")

        hits: list[SearchHit] = []
        for item in data["results"]:
            if not isinstance(item, dict):
                continue
            hit = make_hit(
                url=item.get("url"),
                title=item.get("title"),
                snippet=item.get("content"),
                published_at=item.get("published_date"),
            )
            if hit is not None:
                hits.append(hit)
        return hits[:limit]

    def _raise_http_error(self, response: httpx.Response) -> None:
        message = self._error_detail(response)
        status = response.status_code
        if status in (401, 403):
            raise SearchAuthError(message)
        if status == 429:
            raise SearchTemporaryFailure(
                message,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        if status in (432, 433):
            raise SearchQuotaExhausted(message)
        if status == 434 or status >= 500:
            raise SearchTemporaryFailure(message)
        if 400 <= status < 500:
            raise SearchRequestRejected(message)
        raise SearchTemporaryFailure(message)


__all__ = ["TavilySearch"]
