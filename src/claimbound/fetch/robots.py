"""robots.txt rules and a one-day cache."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

from protego import Protego


@dataclass(frozen=True)
class RobotsRules:
    parser: Protego | None = field(default=None, repr=False, compare=False)

    @classmethod
    def allow_all(cls) -> RobotsRules:
        return cls(None)

    def allows(self, url: str, user_agent: str) -> bool:
        if self.parser is None:
            return True
        return bool(self.parser.can_fetch(url, user_agent))

    def crawl_delay(self, user_agent: str) -> float | None:
        if self.parser is None:
            return None
        delay = self.parser.crawl_delay(user_agent)
        return float(delay) if delay is not None else None


class RobotsCache:
    """Cache parsed rules by origin for one day."""

    def __init__(
        self, *, ttl_seconds: float = 86_400.0, clock: Callable[[], float] = time.monotonic
    ):
        self._ttl = ttl_seconds
        self._clock = clock
        self._entries: dict[str, tuple[float, RobotsRules]] = {}

    def get(self, origin: str) -> RobotsRules | None:
        entry = self._entries.get(origin)
        if entry is None:
            return None
        expires_at, rules = entry
        if self._clock() >= expires_at:
            del self._entries[origin]
            return None
        return rules

    def put(self, origin: str, rules: RobotsRules) -> None:
        self._entries[origin] = (self._clock() + self._ttl, rules)
