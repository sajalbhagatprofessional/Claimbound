import asyncio
import json

import httpx
import pytest

from claimbound.search import (
    ExaSearch,
    SearchAuthError,
    SearchBlocked,
    SearchError,
    SearchQuotaExhausted,
    SearchRequestRejected,
    SearchTemporaryFailure,
    SearxngSearch,
    TavilySearch,
)
from claimbound.types import SearchHit

KEY = "sk-search-secret-0123456789"
KINDS = ("searxng", "tavily", "exa")
HITS = [
    {
        "url": "https://example.org/a",
        "title": "First",
        "snippet": "Alpha snippet.",
        "published_at": "2026-01-02T00:00:00Z",
    },
    {
        "url": "https://example.org/b",
        "title": "Second",
        "snippet": "Beta snippet.",
        "published_at": None,
    },
    {
        "url": "https://example.org/c",
        "title": "Third",
        "snippet": "Gamma snippet.",
        "published_at": "2025-12-01",
    },
]


def make_adapter(kind, handler, *, price_micros=1000):
    transport = httpx.MockTransport(handler)
    if kind == "searxng":
        return SearxngSearch(
            "https://search.example.test",
            price_micros=price_micros,
            timeout_seconds=5.0,
            transport=transport,
        )
    if kind == "tavily":
        return TavilySearch(
            api_key=KEY,
            price_micros=price_micros,
            timeout_seconds=5.0,
            transport=transport,
        )
    if kind == "exa":
        return ExaSearch(
            api_key=KEY,
            price_micros=price_micros,
            timeout_seconds=5.0,
            transport=transport,
        )
    raise AssertionError(f"unknown adapter kind: {kind}")


def run_adapter(adapter, *, query="test query", limit=2, language="en"):
    async def go():
        async with adapter:
            return await adapter.search(query, limit, language)

    return asyncio.run(go())


def success_payload(kind, hits):
    if kind == "searxng":
        return {
            "query": "test query",
            "results": [
                {
                    "url": hit["url"],
                    "title": hit["title"],
                    "content": hit["snippet"],
                    "publishedDate": hit["published_at"],
                }
                for hit in hits
            ],
            "unresponsive_engines": [],
        }
    if kind == "tavily":
        return {
            "query": "test query",
            "results": [
                {
                    "url": hit["url"],
                    "title": hit["title"],
                    "content": hit["snippet"],
                    "published_date": hit["published_at"],
                }
                for hit in hits
            ],
        }
    return {
        "requestId": "req_1",
        "results": [
            {
                "url": hit["url"],
                "title": hit["title"],
                "publishedDate": hit["published_at"],
                "highlights": [hit["snippet"]] if hit["snippet"] else [],
            }
            for hit in hits
        ],
    }


def ok_response(kind, hits):
    return httpx.Response(200, json=success_payload(kind, hits))


def error_payload(kind, message):
    if kind == "searxng":
        return {"error": message}
    if kind == "tavily":
        return {"detail": {"error": message}}
    return {"requestId": "req_err", "error": message, "tag": "ERROR"}


def echo_key(kind, message="service refused"):
    return f"{message} {KEY}" if kind != "searxng" else message


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_maps_hits_and_limits_results(kind):
    seen = []

    def handler(request):
        seen.append(request)
        return ok_response(kind, HITS)

    adapter = make_adapter(kind, handler, price_micros=1000)
    assert adapter.price_micros == 1000
    hits = run_adapter(adapter, limit=2)

    assert len(hits) == 2
    for hit, expected in zip(hits, HITS[:2], strict=True):
        assert isinstance(hit, SearchHit)
        assert hit.url == expected["url"]
        assert hit.title == expected["title"]
        assert hit.snippet == expected["snippet"]
        assert hit.published_at == expected["published_at"]
    assert len(seen) == 1


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_sends_the_query_limit_and_language(kind):
    seen = []

    def handler(request):
        seen.append(request)
        return ok_response(kind, HITS)

    run_adapter(make_adapter(kind, handler), query="  test query  ", limit=2, language="en")
    sent = seen[0]
    assert sent.headers["user-agent"].startswith("Claimbound/")
    assert KEY not in sent.content.decode()

    if kind == "searxng":
        assert sent.method == "GET"
        assert sent.url.path == "/search"
        assert dict(sent.url.params) == {
            "q": "test query",
            "format": "json",
            "language": "en",
        }
    elif kind == "tavily":
        assert sent.method == "POST"
        assert sent.url.path == "/search"
        assert sent.headers["authorization"] == f"Bearer {KEY}"
        body = json.loads(sent.content)
        assert body == {
            "query": "test query",
            "max_results": 2,
            "search_depth": "basic",
            "include_published_date": True,
            "language": "en",
        }
    else:
        assert sent.method == "POST"
        assert sent.url.path == "/search"
        assert sent.headers["x-api-key"] == KEY
        body = json.loads(sent.content)
        assert body == {
            "query": "test query",
            "numResults": 2,
            "type": "auto",
            "contents": {"highlights": True},
        }
        assert "language" not in body


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_returns_an_empty_list_for_no_results(kind):
    def handler(request):
        return ok_response(kind, [])

    assert run_adapter(make_adapter(kind, handler)) == []


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_drops_entries_without_a_url(kind):
    bad_hits = [
        {"url": "", "title": "No URL", "snippet": "Ignored.", "published_at": None},
        {"url": "   ", "title": "Blank URL", "snippet": "Ignored.", "published_at": None},
        dict(HITS[0]),
    ]

    def handler(request):
        return ok_response(kind, bad_hits)

    hits = run_adapter(make_adapter(kind, handler), limit=5)
    assert [hit.url for hit in hits] == [HITS[0]["url"]]


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_auth_failure_raises_a_search_error_without_the_key(kind):
    payload = error_payload(kind, echo_key(kind, "Unauthorized key"))

    def handler(request):
        return httpx.Response(401, json=payload)

    with pytest.raises(SearchError) as caught:
        run_adapter(make_adapter(kind, handler))
    error = caught.value
    if kind == "searxng":
        assert isinstance(error, SearchBlocked)
    else:
        assert isinstance(error, SearchAuthError)
    assert KEY not in str(error)
    assert KEY not in repr(error)
    assert "401" in str(error)


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_rate_limit_is_temporary_with_retry_after(kind):
    payload = error_payload(kind, echo_key(kind, "Rate limited"))

    def handler(request):
        return httpx.Response(429, json=payload, headers={"retry-after": "2.5"})

    with pytest.raises(SearchTemporaryFailure) as caught:
        run_adapter(make_adapter(kind, handler))
    error = caught.value
    assert error.retry_after == 2.5
    assert KEY not in str(error)
    assert KEY not in repr(error)


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_server_error_is_temporary_and_redacts_the_key(kind):
    payload = error_payload(kind, echo_key(kind, "Internal server error"))

    def handler(request):
        return httpx.Response(503, json=payload)

    with pytest.raises(SearchTemporaryFailure) as caught:
        run_adapter(make_adapter(kind, handler))
    error = caught.value
    assert "503" in str(error)
    assert KEY not in str(error)
    assert KEY not in repr(error)


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_network_error_is_temporary_and_redacts_the_key(kind):
    def handler(request):
        message = f"connection failed for {KEY}" if kind != "searxng" else "connection failed"
        raise httpx.ConnectError(message, request=request)

    with pytest.raises(SearchTemporaryFailure) as caught:
        run_adapter(make_adapter(kind, handler))
    error = caught.value
    assert "connection failed" in str(error)
    assert KEY not in str(error)
    assert KEY not in repr(error)


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_timeout_is_temporary(kind):
    def handler(request):
        raise httpx.ReadTimeout("read timed out", request=request)

    with pytest.raises(SearchTemporaryFailure, match="timed out"):
        run_adapter(make_adapter(kind, handler))


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_non_json_and_malformed_successes_are_temporary(kind):
    def non_json_handler(request):
        return httpx.Response(200, content=b"<html>not json</html>")

    with pytest.raises(SearchTemporaryFailure):
        run_adapter(make_adapter(kind, non_json_handler))

    def malformed_handler(request):
        return httpx.Response(200, json={})

    with pytest.raises(SearchTemporaryFailure):
        run_adapter(make_adapter(kind, malformed_handler))


@pytest.mark.parametrize("kind", KINDS)
def test_shared_search_validates_arguments_before_any_request(kind):
    calls = []

    def handler(request):
        calls.append(request)
        return ok_response(kind, [])

    adapter = make_adapter(kind, handler)
    for query, limit, language in [
        ("", 1, None),
        ("   ", 1, None),
        ("question", 0, None),
        ("question", True, None),
        ("question", 1, 123),
    ]:
        with pytest.raises(ValueError):
            run_adapter(adapter, query=query, limit=limit, language=language)
    assert calls == []


def test_searxng_normalizes_urls_and_omits_empty_language():
    seen = []

    def handler(request):
        seen.append(request)
        return ok_response("searxng", [])

    run_adapter(
        SearxngSearch(
            "https://search.example.test/searxng/",
            transport=httpx.MockTransport(handler),
        ),
        query="hello",
        limit=1,
        language="  ",
    )
    run_adapter(
        SearxngSearch(
            "https://search.example.test/search",
            transport=httpx.MockTransport(handler),
        ),
        query="hello",
        limit=1,
        language=None,
    )
    assert str(seen[0].url).startswith("https://search.example.test/searxng/search?")
    assert str(seen[1].url).startswith("https://search.example.test/search?")
    for sent in seen:
        params = dict(sent.url.params)
        assert params["q"] == "hello"
        assert params["format"] == "json"
        assert "language" not in params


def test_searxng_blocked_engines_with_no_results_raise_blocked_failure():
    payload = {
        "results": [],
        "unresponsive_engines": [["google", "blocked"], ["brave", "CAPTCHA"]],
    }

    def handler(request):
        return httpx.Response(200, json=payload)

    with pytest.raises(SearchBlocked, match="blocked") as caught:
        run_adapter(make_adapter("searxng", handler))
    assert "google" in str(caught.value)
    assert "brave" in str(caught.value)


def test_searxng_failed_engines_without_a_blocked_reason_are_a_temporary_failure():
    payload = {
        "results": [],
        "unresponsive_engines": [["google", "connection timeout"]],
    }

    def handler(request):
        return httpx.Response(200, json=payload)

    with pytest.raises(SearchTemporaryFailure, match="engines failed"):
        run_adapter(make_adapter("searxng", handler))


def test_searxng_partial_results_are_kept_when_another_engine_is_blocked():
    payload = {
        "results": [
            {
                "url": HITS[0]["url"],
                "title": HITS[0]["title"],
                "content": HITS[0]["snippet"],
                "publishedDate": HITS[0]["published_at"],
            }
        ],
        "unresponsive_engines": [["google", "blocked"]],
    }

    def handler(request):
        return httpx.Response(200, json=payload)

    hits = run_adapter(make_adapter("searxng", handler), limit=5)
    assert [hit.url for hit in hits] == [HITS[0]["url"]]


def test_searxng_403_mentions_json_output_and_400_is_rejected():
    def forbidden(request):
        return httpx.Response(403, json={"error": "Forbidden"})

    with pytest.raises(SearchBlocked, match="JSON"):
        run_adapter(make_adapter("searxng", forbidden))

    def bad_request(request):
        return httpx.Response(400, json={"error": "Invalid limit"})

    with pytest.raises(SearchRequestRejected):
        run_adapter(make_adapter("searxng", bad_request))


def test_tavily_clamps_max_results_and_omits_language_when_none():
    seen = []

    def handler(request):
        seen.append(request)
        return ok_response("tavily", HITS)

    adapter = TavilySearch(
        api_key=KEY,
        price_micros=2500,
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert adapter.price_micros == 2500
    hits = run_adapter(adapter, limit=50, language=None)
    assert len(hits) == 3
    sent = seen[0]
    assert str(sent.url) == "https://api.tavily.com/search"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(sent.content)
    assert body["max_results"] == 20
    assert body["search_depth"] == "basic"
    assert body["include_published_date"] is True
    assert "language" not in body
    assert KEY not in sent.content.decode()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (432, SearchQuotaExhausted),
        (433, SearchQuotaExhausted),
        (434, SearchTemporaryFailure),
        (400, SearchRequestRejected),
        (422, SearchRequestRejected),
        (403, SearchAuthError),
        (500, SearchTemporaryFailure),
    ],
)
def test_tavily_maps_plan_quota_and_validation_errors(status, expected):
    payload = {"detail": {"error": f"failure {KEY}"}}

    def handler(request):
        return httpx.Response(status, json=payload)

    with pytest.raises(expected) as caught:
        run_adapter(make_adapter("tavily", handler))
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


def test_exa_clamps_num_results_joins_highlights_and_ignores_language():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200,
            json={
                "requestId": "req_1",
                "results": [
                    {
                        "url": "https://example.org/a",
                        "title": "First",
                        "publishedDate": "2026-01-02T00:00:00.000Z",
                        "highlights": ["First highlight.", "Second highlight."],
                    },
                    {
                        "url": "https://example.org/b",
                        "title": "Second",
                        "highlights": [],
                        "summary": "A summary fallback.",
                    },
                    {
                        "url": "https://example.org/c",
                        "title": "Third",
                    },
                ],
            },
        )

    adapter = ExaSearch(
        api_key=KEY,
        price_micros=3000,
        timeout_seconds=5.0,
        transport=httpx.MockTransport(handler),
    )
    assert adapter.price_micros == 3000
    hits = run_adapter(adapter, limit=150, language="en")
    sent = seen[0]
    assert str(sent.url) == "https://api.exa.ai/search"
    assert sent.headers["x-api-key"] == KEY
    body = json.loads(sent.content)
    assert body == {
        "query": "test query",
        "numResults": 100,
        "type": "auto",
        "contents": {"highlights": True},
    }
    assert "language" not in body
    assert KEY not in sent.content.decode()

    assert hits[0].snippet == "First highlight. Second highlight."
    assert hits[0].published_at == "2026-01-02T00:00:00.000Z"
    assert hits[1].snippet == "A summary fallback."
    assert hits[1].published_at is None
    assert hits[2].snippet == ""
    assert hits[2].title == "Third"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (402, SearchQuotaExhausted),
        (400, SearchRequestRejected),
        (403, SearchAuthError),
        (429, SearchTemporaryFailure),
        (503, SearchTemporaryFailure),
    ],
)
def test_exa_maps_quota_auth_and_validation_errors(status, expected):
    payload = {"requestId": "r", "error": f"failure {KEY}", "tag": "ERROR"}

    def handler(request):
        return httpx.Response(status, json=payload)

    with pytest.raises(expected) as caught:
        run_adapter(make_adapter("exa", handler))
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: SearxngSearch(""),
        lambda: SearxngSearch("ftp://search.example.test"),
        lambda: SearxngSearch("not-a-url"),
        lambda: TavilySearch(api_key="", price_micros=0),
        lambda: TavilySearch(api_key=KEY, price_micros=-1),
        lambda: ExaSearch(api_key="", price_micros=0),
        lambda: ExaSearch(api_key=KEY, price_micros=-1),
        lambda: ExaSearch(api_key=KEY, price_micros=0, timeout_seconds=0),
    ],
)
def test_search_constructors_validate_their_arguments(factory):
    with pytest.raises(ValueError):
        factory()
