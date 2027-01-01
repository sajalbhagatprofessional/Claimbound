"""Safe HTTP fetching: pinned addresses, robots.txt, polite pacing, and size limits."""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from importlib.metadata import PackageNotFoundError, version
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx
from protego import Protego

from claimbound.types import FetchedPage

from .netguard import (
    UnsafeUrl,
    ascii_hostname,
    clean_url,
    connect_url,
    host_header,
    origin_key,
    resolve_public,
    system_resolver,
)
from .robots import RobotsCache, RobotsRules

try:
    _VERSION = version("claimbound")
except PackageNotFoundError:  # pragma: no cover - only when run without install metadata
    _VERSION = "0.0.1"

USER_AGENT = f"Claimbound/{_VERSION} (+https://github.com/sajalbhagatprofessional/Claimbound)"
MAX_RESPONSE_BYTES = 10_000_000
MAX_REDIRECTS = 5
MAX_CRAWL_DELAY_SECONDS = 10.0
ROBOTS_TTL_SECONDS = 86_400.0
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHALLENGE_TITLE = re.compile(
    r"<title[^>]*>[^<]*(?:just a moment|captcha|attention required|access denied|"
    r"checking your browser|verify you are human)[^<]*</title>",
    re.IGNORECASE,
)
_CHALLENGE_MARKERS = (
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
    "please enable javascript and cookies to continue",
    "verify you are human",
    "confirm you are human",
    "are you a robot",
    "solve the captcha",
    "complete the captcha",
    "cf_chl_opt",
    "cf-chl-",
    "cf-turnstile",
    "challenge-platform",
    "ddos-guard",
    "captcha-delivery.com",
    "px-captcha",
)


class _TooLarge(Exception):
    pass


@dataclass
class _Raw:
    kind: str
    final_url: str
    http_status: int | None = None
    content_type: str | None = None
    body: bytes = b""
    detail: str | None = None
    location: str | None = None
    retry_after: float | None = None


class _SiteLimiter:
    """At most two requests at once to a site, with a minimum gap between request starts."""

    def __init__(
        self,
        clock: Callable[[], float],
        sleep: Callable[[float], Awaitable[Any]],
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_start: dict[str, float] = {}
        self._intervals: dict[str, float] = {}
        self._slots: dict[str, asyncio.Semaphore] = {}

    def set_interval(self, site: str, seconds: float) -> None:
        current = self._intervals.get(site, 1.0)
        self._intervals[site] = max(current, 1.0, seconds)

    @asynccontextmanager
    async def slot(self, site: str):
        lock = self._locks.setdefault(site, asyncio.Lock())
        async with lock:
            now = self._clock()
            interval = self._intervals.get(site, 1.0)
            last = self._last_start.get(site)
            when = now if last is None else max(now, last + interval)
            self._last_start[site] = when
        delay = when - now
        if delay > 0:
            await self._sleep(delay)
        semaphore = self._slots.setdefault(site, asyncio.Semaphore(2))
        await semaphore.acquire()
        try:
            yield
        finally:
            semaphore.release()


async def _read_limited(response: httpx.Response, max_bytes: int) -> bytes:
    encoding = response.headers.get("content-encoding", "").strip().lower()
    if encoding in ("", "identity"):
        declared = response.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise _TooLarge
    chunks: list[bytes] = []
    total = 0
    async for chunk in response.aiter_bytes():
        total += len(chunk)
        if total > max_bytes:
            raise _TooLarge
        chunks.append(chunk)
    return b"".join(chunks)


def _looks_like_challenge(headers: httpx.Headers, content_type: str | None, body: bytes) -> bool:
    if headers.get("cf-mitigated", "").strip().lower() == "challenge":
        return True
    if content_type and "html" not in content_type.lower():
        return False
    text = body[:262_144].decode("utf-8", errors="replace")
    if _CHALLENGE_TITLE.search(text):
        return True
    lowered = text.lower()
    return any(marker in lowered for marker in _CHALLENGE_MARKERS)


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    candidate = value.strip()
    if candidate.isdigit():
        return float(candidate)
    try:
        parsed = parsedate_to_datetime(candidate)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return max(0.0, (parsed - datetime.now(UTC)).total_seconds())


class HttpFetcher:
    """Fetch one public page per call. Every redirect passes through the network guard again."""

    def __init__(
        self,
        *,
        respect_robots: bool = True,
        transport: httpx.AsyncBaseTransport | None = None,
        resolver: Callable[[str, int], Awaitable[Any]] = system_resolver,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        max_bytes: int = MAX_RESPONSE_BYTES,
        user_agent: str = USER_AGENT,
        robots_cache: RobotsCache | None = None,
    ) -> None:
        self.respect_robots = respect_robots
        self._resolver = resolver
        self._clock = clock
        self._sleep = sleep
        self._max_bytes = max_bytes
        self.user_agent = user_agent
        self._limiter = _SiteLimiter(clock, sleep)
        self._robots_cache = robots_cache or RobotsCache(
            ttl_seconds=ROBOTS_TTL_SECONDS, clock=clock
        )
        self._robots_locks: dict[str, asyncio.Lock] = {}
        self._client = httpx.AsyncClient(
            transport=transport,
            trust_env=False,
            follow_redirects=False,
            timeout=None,
            headers={"User-Agent": user_agent},
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> HttpFetcher:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def fetch(self, url: str, timeout_seconds: float) -> FetchedPage:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("url must not be empty")
        original = url.strip()
        if timeout_seconds <= 0:
            return FetchedPage("failed", original, None, None, b"", "time limit reached")
        deadline = self._clock() + timeout_seconds
        try:
            raw = await self._follow(
                url,
                deadline,
                check_robots=self.respect_robots,
                detect_challenges=True,
            )
        except UnsafeUrl as error:
            return FetchedPage("failed", original, None, None, b"", str(error))

        if raw.kind == "response":
            return FetchedPage(
                "ok",
                raw.final_url,
                raw.http_status,
                raw.content_type,
                raw.body,
                None,
            )
        status = {
            "blocked": "blocked",
            "robots": "robots",
            "failed": "failed",
        }.get(raw.kind, "failed")
        return FetchedPage(
            status,
            raw.final_url or original,
            raw.http_status,
            raw.content_type,
            b"",
            raw.detail or f"fetch failed with status {status}",
        )

    async def _follow(
        self,
        url: str,
        deadline: float,
        *,
        check_robots: bool,
        detect_challenges: bool,
    ) -> _Raw:
        current = clean_url(url)
        redirects = 0
        while True:
            if check_robots:
                blocked = await self._robots_decision(current, deadline)
                if blocked is not None:
                    return blocked
            raw = await self._request(current, deadline, detect_challenges=detect_challenges)
            if raw.kind != "redirect":
                return raw
            redirects += 1
            if redirects > MAX_REDIRECTS:
                return _Raw(
                    "failed",
                    current,
                    raw.http_status,
                    detail="too many redirects",
                )
            try:
                current = clean_url(urljoin(current, raw.location or ""))
            except UnsafeUrl as error:
                return _Raw("failed", current, raw.http_status, detail=str(error))

    async def _request(self, url: str, deadline: float, *, detect_challenges: bool) -> _Raw:
        retried = False
        while True:
            raw = await self._request_once(url, deadline, detect_challenges=detect_challenges)
            if raw.http_status != 429:
                return raw
            wait = raw.retry_after
            remaining = deadline - self._clock()
            if wait is not None and not retried and wait <= remaining:
                if wait > 0:
                    await self._sleep(wait)
                retried = True
                continue
            raw.kind = "blocked"
            raw.detail = "HTTP 429: rate limited"
            return raw

    async def _request_once(self, url: str, deadline: float, *, detect_challenges: bool) -> _Raw:
        remaining = deadline - self._clock()
        if remaining <= 0:
            return _Raw("failed", url, detail="request timed out")
        try:
            resolved, addresses = await asyncio.wait_for(
                resolve_public(url, resolver=self._resolver),
                timeout=remaining,
            )
        except TimeoutError:
            return _Raw("failed", url, detail="request timed out")
        except UnsafeUrl as error:
            return _Raw("failed", url, detail=str(error))

        parts = urlsplit(resolved)
        hostname = parts.hostname or ""
        site = ascii_hostname(hostname)
        address = addresses[0]
        request_url = connect_url(resolved, address)
        remaining = deadline - self._clock()
        if remaining <= 0:
            return _Raw("failed", resolved, detail="request timed out")

        try:
            async with self._limiter.slot(site):
                remaining = deadline - self._clock()
                if remaining <= 0:
                    return _Raw("failed", resolved, detail="request timed out")
                async with self._client.stream(
                    "GET",
                    request_url,
                    headers={"Host": host_header(resolved)},
                    extensions={"sni_hostname": ascii_hostname(hostname)},
                    timeout=httpx.Timeout(remaining),
                ) as response:
                    status = response.status_code
                    content_type = response.headers.get("content-type")
                    headers = response.headers
                    if status in _REDIRECT_STATUSES:
                        location = headers.get("location")
                        if not location:
                            return _Raw(
                                "failed",
                                resolved,
                                status,
                                content_type,
                                detail="redirect without a location",
                            )
                        return _Raw(
                            "redirect",
                            resolved,
                            status,
                            content_type,
                            location=urljoin(resolved, location),
                        )
                    if status in (401, 403):
                        return _Raw(
                            "blocked",
                            resolved,
                            status,
                            content_type,
                            detail=f"access blocked (HTTP {status})",
                        )
                    if status == 429:
                        return _Raw(
                            "blocked",
                            resolved,
                            status,
                            content_type,
                            detail="HTTP 429: rate limited",
                            retry_after=_retry_after_seconds(headers.get("retry-after")),
                        )
                    if 200 <= status < 300:
                        if headers.get("cf-mitigated", "").strip().lower() == "challenge":
                            return _Raw(
                                "blocked", resolved, status, content_type, detail="challenge page"
                            )
                        try:
                            body = await _read_limited(response, self._max_bytes)
                        except _TooLarge:
                            return _Raw(
                                "failed",
                                resolved,
                                status,
                                content_type,
                                detail="response body exceeds 10 MB",
                            )
                        if detect_challenges and _looks_like_challenge(headers, content_type, body):
                            return _Raw(
                                "blocked", resolved, status, content_type, detail="challenge page"
                            )
                        return _Raw("response", resolved, status, content_type, body=body)
                    if status == 503 and detect_challenges:
                        if headers.get("cf-mitigated", "").strip().lower() == "challenge":
                            return _Raw(
                                "blocked", resolved, status, content_type, detail="challenge page"
                            )
                        try:
                            body = await _read_limited(response, self._max_bytes)
                        except _TooLarge:
                            return _Raw(
                                "failed",
                                resolved,
                                status,
                                content_type,
                                detail="response body exceeds 10 MB",
                            )
                        if _looks_like_challenge(headers, content_type, body):
                            return _Raw(
                                "blocked", resolved, status, content_type, detail="challenge page"
                            )
                    return _Raw(
                        "failed",
                        resolved,
                        status,
                        content_type,
                        detail=f"HTTP {status}",
                    )
        except httpx.TimeoutException:
            return _Raw("failed", resolved, detail="request timed out")
        except httpx.HTTPError as error:
            return _Raw("failed", resolved, detail=f"network error ({type(error).__name__})")
        except _TooLarge:
            return _Raw("failed", resolved, detail="response body exceeds 10 MB")

    async def _robots_decision(self, url: str, deadline: float) -> _Raw | None:
        origin = origin_key(url)
        cached = self._robots_cache.get(origin)
        if cached is None:
            lock = self._robots_locks.setdefault(origin, asyncio.Lock())
            async with lock:
                cached = self._robots_cache.get(origin)
                if cached is None:
                    cached, failure = await self._load_robots(url, origin, deadline)
                    if failure is not None:
                        return failure
        assert cached is not None
        return self._apply_robots(url, cached)

    async def _load_robots(
        self, url: str, origin: str, deadline: float
    ) -> tuple[RobotsRules | None, _Raw | None]:
        robots_url = _robots_url(url)
        try:
            raw = await self._follow(
                robots_url,
                deadline,
                check_robots=False,
                detect_challenges=False,
            )
        except UnsafeUrl as error:
            return None, _Raw("robots", url, detail=f"robots.txt is not reachable safely: {error}")

        status = raw.http_status
        if raw.kind == "response" and status is not None and 200 <= status < 300:
            try:
                parser = Protego.parse(raw.body.decode("utf-8", errors="replace"))
            except Exception:
                return None, _Raw("robots", url, status, detail="robots.txt could not be parsed")
            rules = RobotsRules(parser)
            self._robots_cache.put(origin, rules)
            return rules, None
        if status is not None and 400 <= status < 500:
            rules = RobotsRules.allow_all()
            self._robots_cache.put(origin, rules)
            return rules, None
        return None, _Raw(
            "robots",
            url,
            status,
            raw.content_type,
            detail="robots.txt is unavailable, so this page was not fetched",
        )

    def _apply_robots(self, url: str, rules: RobotsRules) -> _Raw | None:
        if not rules.allows(url, self.user_agent):
            return _Raw("robots", url, detail="robots.txt disallows this URL")
        delay = rules.crawl_delay(self.user_agent)
        if delay is not None and delay > MAX_CRAWL_DELAY_SECONDS:
            return _Raw("robots", url, detail="site asks for a crawl delay over 10 seconds")
        if delay is not None:
            site = ascii_hostname(urlsplit(url).hostname or "")
            self._limiter.set_interval(site, max(1.0, delay))
        return None


def _robots_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, "/robots.txt", "", ""))
