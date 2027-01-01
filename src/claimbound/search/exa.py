"""Exa search adapter using the current Search API with highlights."""

from __future__ import annotations

from typing import Any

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

MAX_RESULTS = 100


def _snippet_from_item(item: dict[str, Any]) -> str:
    highlights = item.get("highlights")
    if isinstance(highlights, str):
        return highlights
    if isinstance(highlights, list):
        parts = [
            highlight.strip()
            for highlight in highlights
            if isinstance(highlight, str) and highlight.strip()
        ]
        if parts:
            return " ".join(parts)
    for key in ("summary", "text"):
        value = item.get(key)
        if isinstance(value, str):
            return value
    return ""


class ExaSearch(SearchHttpClient):
    """Call Exa's ``POST /search`` endpoint.

    ``price_micros`` is required so a paid search is never assumed to be free.
    Exa's search request has no language field, so ``language`` is validated but not sent.
    """

    service_name = "Exa"

    def __init__(
        self,
        *,
        api_key: str,
        price_micros: int,
        base_url: str = "https://api.exa.ai",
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
        query, limit, _language = validate_search_input(query, limit, language)
        body: dict[str, Any] = {
            "query": query,
            "numResults": min(limit, MAX_RESULTS),
            "type": "auto",
            "contents": {"highlights": True},
        }
        response = await self._request(
            "POST",
            self._endpoint,
            json_body=body,
            headers={
                "x-api-key": self._api_key,
                "Content-Type": "application/json",
            },
        )
        if response.status_code >= 400:
            self._raise_http_error(response)

        data = self._json_or_none(response)
        if not isinstance(data, dict) or not isinstance(data.get("results"), list):
            raise SearchTemporaryFailure("Exa returned a non-JSON or malformed response")

        hits: list[SearchHit] = []
        for item in data["results"]:
            if not isinstance(item, dict):
                continue
            hit = make_hit(
                url=item.get("url"),
                title=item.get("title"),
                snippet=_snippet_from_item(item),
                published_at=item.get("publishedDate"),
            )
            if hit is not None:
                hits.append(hit)
        return hits[:limit]

    def _raise_http_error(self, response: httpx.Response) -> None:
        message = self._error_detail(response)
        status = response.status_code
        if status in (401, 403):
            raise SearchAuthError(message)
        if status == 402:
            raise SearchQuotaExhausted(message)
        if status == 429:
            raise SearchTemporaryFailure(
                message,
                retry_after=parse_retry_after(response.headers.get("retry-after")),
            )
        if 400 <= status < 500:
            raise SearchRequestRejected(message)
        raise SearchTemporaryFailure(message)


__all__ = ["ExaSearch"]
