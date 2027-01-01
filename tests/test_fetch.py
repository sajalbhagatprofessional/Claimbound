import asyncio
import gzip
import ipaddress

import httpx
import pytest

from claimbound.fetch import USER_AGENT, HttpFetcher, RobotsCache, RobotsRules
from claimbound.fetch.netguard import (
    UnsafeUrl,
    ascii_hostname,
    clean_url,
    connect_url,
    host_header,
    is_public_address,
    resolve_public,
)


def run(coro):
    return asyncio.run(coro)


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


def fixed_resolver(address: str = "93.184.216.34"):
    async def resolve(host: str, port: int):
        return [address]

    return resolve


def public_or_ip_resolver():
    async def resolve(host: str, port: int):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return ["93.184.216.34"]
        return [host]

    return resolve


def make_fetcher(
    handler,
    *,
    resolver=None,
    respect_robots: bool = False,
    clock: FakeClock | None = None,
):
    clock = clock or FakeClock()
    fetcher = HttpFetcher(
        transport=httpx.MockTransport(handler),
        resolver=resolver or fixed_resolver(),
        respect_robots=respect_robots,
        clock=clock,
        sleep=clock.sleep,
    )
    return fetcher, clock


def fetch_with(handler, url: str, *, timeout: float = 5.0, **options):
    async def scenario():
        fetcher, clock = make_fetcher(handler, **options)
        try:
            page = await fetcher.fetch(url, timeout)
        finally:
            await fetcher.aclose()
        return page, clock

    return run(scenario())


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://example.com", "https://example.com/"),
        ("HTTPS://Example.COM:443/a?q=1#part", "https://example.com:443/a?q=1"),
        ("http://example.com:80/x", "http://example.com:80/x"),
        ("http://example.com./x", "http://example.com./x"),
        ("  https://example.com/x  ", "https://example.com/x"),
        (
            "https://m\u00fcnich.example/x",
            "https://xn--mnich-kva.example/x",
        ),
        (
            "https://[2606:4700:4700::1111]:443/x",
            "https://[2606:4700:4700::1111]:443/x",
        ),
    ],
)
def test_clean_url_accepts_public_http_and_https_forms(raw, expected):
    assert clean_url(raw) == expected
    assert ascii_hostname("Example.COM") == "example.com"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "ftp://example.com/x",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://user@example.com/",
        "http://user:pass@example.com/",
        "http://example.com:8080/",
        "https://example.com:22/",
        "//example.com/x",
        "http:///x",
        "http://example.com/a b",
        "http://example.com/\n",
        "http://example.com\\@127.0.0.1/",
        "http://example.com:abc/",
        "http://example.com:99999/",
        "http://[::1/",
        "http://exa%6dple.com/",
    ],
)
def test_clean_url_rejects_unsafe_or_odd_forms(raw):
    with pytest.raises(UnsafeUrl):
        clean_url(raw)


def test_host_header_and_connect_url_keep_the_original_hostname():
    cleaned = clean_url("https://example.com:443/a?b=1")
    assert host_header(cleaned) == "example.com:443"
    assert connect_url(cleaned, "93.184.216.34") == "https://93.184.216.34:443/a?b=1"

    v6 = clean_url("https://[2606:4700:4700::1111]/x")
    assert host_header(v6) == "[2606:4700:4700::1111]"
    assert connect_url(v6, "2606:4700:4700::1118") == "https://[2606:4700:4700::1118]/x"


@pytest.mark.parametrize(
    "address",
    ["8.8.8.8", "1.1.1.1", "93.184.216.34", "2606:4700:4700::1111", "::ffff:8.8.8.8"],
)
def test_public_addresses_are_allowed(address):
    assert is_public_address(address)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "192.0.2.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "2002:7f00:1::",
        "not-an-ip",
    ],
)
def test_private_loopback_metadata_and_special_addresses_are_refused(address):
    assert not is_public_address(address)


def test_resolve_public_requires_every_address_to_be_public():
    async def scenario():
        calls = []

        async def good(host, port):
            calls.append((host, port))
            return ["93.184.216.34", "2606:4700:4700::1111", "93.184.216.34"]

        cleaned, addresses = await resolve_public("https://Example.com/x#part", resolver=good)
        assert cleaned == "https://example.com/x"
        assert addresses == ("93.184.216.34", "2606:4700:4700::1111")
        assert calls == [("example.com", 443)]

        async def mixed(host, port):
            return ["93.184.216.34", "127.0.0.1"]

        for bad in ("127.0.0.1", "10.0.0.1", "169.254.169.254", "::1", "::ffff:10.0.0.1"):

            async def only_bad(host, port, bad=bad):
                return [bad]

            with pytest.raises(UnsafeUrl, match="non-public"):
                await resolve_public("https://example.com/", resolver=only_bad)
        with pytest.raises(UnsafeUrl):
            await resolve_public("https://example.com/", resolver=mixed)

        async def empty(host, port):
            return []

        with pytest.raises(UnsafeUrl, match="did not resolve"):
            await resolve_public("https://example.com/", resolver=empty)

        async def broken(host, port):
            raise OSError("no such host")

        with pytest.raises(UnsafeUrl, match="could not resolve"):
            await resolve_public("https://example.com/", resolver=broken)

    run(scenario())


def test_fetch_uses_the_checked_ip_with_original_host_and_user_agent():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(
            200, content=b"<html>ok</html>", headers={"content-type": "text/html"}
        )

    page, _ = fetch_with(handler, "https://Example.com/article#part")
    assert page.status == "ok"
    assert page.final_url == "https://example.com/article"
    assert page.body == b"<html>ok</html>"
    assert page.content_type == "text/html"

    request = seen[0]
    assert str(request.url) == "https://93.184.216.34/article"
    assert request.headers["host"] == "example.com"
    assert request.headers["user-agent"] == USER_AGENT
    assert request.headers["user-agent"].startswith("Claimbound/")
    assert "https://github.com/sajalbhagatprofessional/Claimbound" in USER_AGENT
    assert request.extensions["sni_hostname"] == "example.com"


def test_dns_change_after_the_check_is_not_used():
    resolver_calls = 0

    async def rebinding(host, port):
        nonlocal resolver_calls
        resolver_calls += 1
        return ["93.184.216.34"] if resolver_calls == 1 else ["127.0.0.1"]

    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b"ok")

    page, _ = fetch_with(handler, "https://rebind.example/page", resolver=rebinding)
    assert page.status == "ok"
    assert resolver_calls == 1
    assert len(seen) == 1
    assert seen[0].url.host == "93.184.216.34"


def test_private_target_is_refused_before_any_request():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, content=b"never")

    async def resolver(host, port):
        return ["169.254.169.254"]

    page, _ = fetch_with(handler, "http://metadata.example/latest", resolver=resolver)
    assert page.status == "failed"
    assert "non-public" in (page.detail or "")
    assert seen == []

    for raw in ("ftp://example.com/x", "http://user:pass@example.com/", "http://example.com:8080/"):
        bad, _ = fetch_with(handler, raw)
        assert bad.status == "failed"
    assert seen == []


def test_redirects_are_checked_again_and_followed_safely():
    seen = []

    async def resolver(host, port):
        if host == "start.example":
            return ["93.184.216.34"]
        if host == "other.example":
            return ["93.184.216.35"]
        return ["10.0.0.1"]

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "93.184.216.34":
            return httpx.Response(302, headers={"location": "https://other.example/new"})
        return httpx.Response(200, content=b"new page")

    page, _ = fetch_with(handler, "https://start.example/old", resolver=resolver)
    assert page.status == "ok"
    assert page.final_url == "https://other.example/new"
    assert page.body == b"new page"
    assert seen == ["https://93.184.216.34/old", "https://93.184.216.35/new"]


def test_redirect_to_a_private_address_is_refused():
    seen = []

    async def resolver(host, port):
        if host == "start.example":
            return ["93.184.216.34"]
        if host == "10.0.0.1":
            return ["10.0.0.1"]
        raise AssertionError(f"unexpected host {host}")

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "http://10.0.0.1/secret"})

    page, _ = fetch_with(handler, "https://start.example/go", resolver=resolver)
    assert page.status == "failed"
    assert "non-public" in (page.detail or "")
    assert seen == ["https://93.184.216.34/go"]


def test_more_than_five_redirects_stop():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"location": "/again"})

    page, _ = fetch_with(handler, "https://site.example/start", timeout=30)
    assert page.status == "failed"
    assert "too many redirects" in (page.detail or "")
    assert len(seen) == 6  # the original request plus five followed redirects


@pytest.mark.parametrize("status", [401, 403])
def test_blocked_statuses_are_not_retried(status):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(status, text="no")

    page, clock = fetch_with(handler, "https://site.example/page")
    assert page.status == "blocked"
    assert page.http_status == status
    assert page.body == b""
    assert len(seen) == 1
    assert clock.sleeps == []


def test_429_retries_once_after_retry_after_then_succeeds():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "7"})
        return httpx.Response(200, content=b"ok")

    page, clock = fetch_with(handler, "https://site.example/page", timeout=30)
    assert page.status == "ok"
    assert page.body == b"ok"
    assert len(seen) == 2
    assert 7.0 in clock.sleeps


def test_429_retries_only_once_then_blocks():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(429, headers={"retry-after": "2"})

    page, clock = fetch_with(handler, "https://site.example/page", timeout=30)
    assert page.status == "blocked"
    assert page.http_status == 429
    assert len(seen) == 2
    assert 2.0 in clock.sleeps


def test_429_without_a_time_or_beyond_the_deadline_is_not_retried():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(429)

    page, _ = fetch_with(handler, "https://site.example/page")
    assert page.status == "blocked"
    assert len(seen) == 1

    seen.clear()

    def handler_with_wait(request):
        seen.append(str(request.url))
        return httpx.Response(429, headers={"retry-after": "60"})

    page, clock = fetch_with(handler_with_wait, "https://site.example/page", timeout=5)
    assert page.status == "blocked"
    assert len(seen) == 1
    assert clock.sleeps == []


def test_compressed_response_that_expands_past_ten_megabytes_stops():
    compressed = gzip.compress(b"a" * 10_000_001, compresslevel=1)
    assert len(compressed) < 10_000_000
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(
            200,
            content=compressed,
            headers={"content-type": "text/html", "content-encoding": "gzip"},
        )

    page, _ = fetch_with(handler, "https://site.example/big")
    assert page.status == "failed"
    assert "10 MB" in (page.detail or "")
    assert len(seen) == 1


def test_challenge_pages_are_blocked_without_a_retry():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if len(seen) == 1:
            return httpx.Response(
                200,
                text="<html><head><title>Just a moment...</title></head></html>",
                headers={"content-type": "text/html"},
            )
        return httpx.Response(200, text="<html>real</html>", headers={"content-type": "text/html"})

    page, _ = fetch_with(handler, "https://site.example/first")
    assert page.status == "blocked"
    assert page.detail == "challenge page"
    assert len(seen) == 1

    def header_challenge(request):
        seen.append(str(request.url))
        return httpx.Response(200, headers={"cf-mitigated": "challenge"})

    seen.clear()
    page, _ = fetch_with(header_challenge, "https://site.example/second")
    assert page.status == "blocked"
    assert len(seen) == 1


def test_server_errors_and_network_failures_are_failed_without_retry():
    seen = []

    def handler(request):
        seen.append(str(request.url))
        if request.url.path == "/slow":
            raise httpx.ReadTimeout("slow")
        return httpx.Response(500, text="broken")

    page, _ = fetch_with(handler, "https://site.example/error")
    assert page.status == "failed"
    assert page.http_status == 500
    assert len(seen) == 1

    page, _ = fetch_with(handler, "https://site.example/slow")
    assert page.status == "failed"
    assert "timed out" in (page.detail or "")


def test_robots_disallow_blocks_the_page_and_cache_is_reused():
    robots_seen = []
    pages_seen = []

    def handler(request):
        if request.url.path == "/robots.txt":
            robots_seen.append(request)
            return httpx.Response(
                200,
                text="User-agent: *\nDisallow: /private\n",
                headers={"content-type": "text/plain"},
            )
        pages_seen.append(request.url.path)
        return httpx.Response(200, content=b"ok", headers={"content-type": "text/html"})

    async def scenario():
        fetcher, clock = make_fetcher(handler, respect_robots=True)
        try:
            blocked = await fetcher.fetch("https://site.example/private", 10)
            allowed = await fetcher.fetch("https://site.example/public", 10)
        finally:
            await fetcher.aclose()
        return blocked, allowed, clock

    blocked, allowed, _ = run(scenario())
    assert blocked.status == "robots"
    assert "disallows" in (blocked.detail or "")
    assert allowed.status == "ok"
    assert allowed.final_url == "https://site.example/public"
    assert len(robots_seen) == 1
    assert pages_seen == ["/public"]


@pytest.mark.parametrize("robots_status", [404, 403])
def test_robots_4xx_allows_the_page(robots_status):
    pages_seen = []

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(robots_status, text="no robots")
        pages_seen.append(request.url.path)
        return httpx.Response(200, content=b"ok", headers={"content-type": "text/html"})

    page, _ = fetch_with(handler, "https://site.example/page", respect_robots=True)
    assert page.status == "ok"
    assert pages_seen == ["/page"]


def test_robots_5xx_or_timeout_blocks_the_page():
    for mode in ("500", "timeout"):

        def handler(request, mode=mode):
            if request.url.path == "/robots.txt":
                if mode == "timeout":
                    raise httpx.ReadTimeout("slow robots")
                return httpx.Response(500, text="broken robots")
            raise AssertionError("the page must not be requested")

        page, _ = fetch_with(handler, "https://site.example/page", respect_robots=True)
        assert page.status == "robots"
        assert "unavailable" in (page.detail or "")


def test_robots_crawl_delay_over_ten_seconds_skips_the_site():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 11\n")
        raise AssertionError("the page must not be requested")

    page, _ = fetch_with(handler, "https://site.example/page", respect_robots=True)
    assert page.status == "robots"
    assert "crawl delay" in (page.detail or "")
    assert seen == ["/robots.txt"]


def test_robots_crawl_delay_within_the_limit_is_honored():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nCrawl-delay: 3\n")
        return httpx.Response(200, content=b"ok")

    page, clock = fetch_with(handler, "https://site.example/page", respect_robots=True)
    assert page.status == "ok"
    assert seen == ["/robots.txt", "/page"]
    assert 3.0 in clock.sleeps


def test_robots_cache_expires_after_one_day():
    clock = FakeClock()
    cache = RobotsCache(ttl_seconds=86_400, clock=clock)
    cache.put("https://site.example:443", RobotsRules.allow_all())
    assert cache.get("https://site.example:443") is not None
    clock.now += 86_399
    assert cache.get("https://site.example:443") is not None
    clock.now += 1
    assert cache.get("https://site.example:443") is None


def test_site_limiter_allows_at_most_two_requests_at_once():
    clock = FakeClock()
    active = 0
    peak = 0

    async def handler(request):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.03)
            return httpx.Response(200, content=b"ok")
        finally:
            active -= 1

    async def scenario():
        fetcher = HttpFetcher(
            transport=httpx.MockTransport(handler),
            resolver=fixed_resolver(),
            respect_robots=False,
            clock=clock,
            sleep=clock.sleep,
        )
        try:
            pages = await asyncio.gather(
                *(fetcher.fetch(f"https://site.example/{i}", 10) for i in range(4))
            )
        finally:
            await fetcher.aclose()
        return pages

    pages = run(scenario())
    assert all(page.status == "ok" for page in pages)
    assert peak <= 2


def test_site_limiter_spaces_sequential_requests_by_one_second():
    clock = FakeClock()
    started = []

    def handler(request):
        started.append(clock.now)
        return httpx.Response(200, content=b"ok")

    async def scenario():
        fetcher = HttpFetcher(
            transport=httpx.MockTransport(handler),
            resolver=fixed_resolver(),
            respect_robots=False,
            clock=clock,
            sleep=clock.sleep,
        )
        try:
            for i in range(3):
                page = await fetcher.fetch(f"https://site.example/{i}", 10)
                assert page.status == "ok"
        finally:
            await fetcher.aclose()

    run(scenario())
    assert started == [0.0, 1.0, 2.0]


def test_a_request_after_the_time_limit_is_not_sent():
    seen = []

    def handler(request):
        seen.append(request.url)
        return httpx.Response(200, content=b"too late")

    page, _ = fetch_with(handler, "https://site.example/page", timeout=0)
    assert page.status == "failed"
    assert seen == []
