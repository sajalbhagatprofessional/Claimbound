"""Shared states, value objects, and plug-in contracts.

This module imports nothing else from Claimbound so every other module can depend on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class RunStatus(StrEnum):
    AWAITING_APPROVAL = "awaiting_approval"
    QUEUED = "queued"
    RUNNING = "running"
    PAUSED = "paused"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class QuestionKind(StrEnum):
    LOOKUP = "lookup"
    COMPARE = "compare"
    LIST = "list"
    OPEN = "open"


class Depth(StrEnum):
    QUICK = "quick"
    STANDARD = "standard"
    DEEP = "deep"
    EXHAUSTIVE = "exhaustive"


class SubquestionStatus(StrEnum):
    OPEN = "open"
    PARTIAL = "partial"
    ANSWERED = "answered"
    DROPPED = "dropped"


class JobKind(StrEnum):
    PLAN = "plan"
    SEARCH = "search"
    FETCH = "fetch"
    READ = "read"
    CHECK = "check"
    REVIEW = "review"
    WRITE = "write"
    DRAFT = "draft"


class JobStatus(StrEnum):
    READY = "ready"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class SourceStatus(StrEnum):
    OK = "ok"
    BLOCKED = "blocked"
    ROBOTS = "robots"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


class ClaimVerdict(StrEnum):
    SUPPORTED = "supported"
    DISPUTED = "disputed"
    UNVERIFIED = "unverified"


class EvidenceJudgment(StrEnum):
    PENDING = "pending"
    SUPPORTS = "supports"
    CONTRADICTS = "contradicts"
    UNRELATED = "unrelated"
    NOT_SURE = "not_sure"


class SpendingState(StrEnum):
    RESERVED = "reserved"
    SETTLED = "settled"
    RELEASED = "released"
    UNKNOWN = "unknown"


def _require_positive(name: str, value: int | float) -> None:
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero")


def _require_non_negative(name: str, value: int | None) -> None:
    if value is not None and value < 0:
        raise ValueError(f"{name} must not be negative")


@dataclass(frozen=True)
class ModelRequest:
    system: str
    user: str
    schema: dict
    max_output_tokens: int
    timeout_seconds: float

    def __post_init__(self) -> None:
        _require_positive("max_output_tokens", self.max_output_tokens)
        _require_positive("timeout_seconds", self.timeout_seconds)


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int | None
    output_tokens: int | None
    cost_micros: int | None
    served_model: str

    def __post_init__(self) -> None:
        _require_non_negative("input_tokens", self.input_tokens)
        _require_non_negative("output_tokens", self.output_tokens)
        _require_non_negative("cost_micros", self.cost_micros)
        if not self.served_model:
            raise ValueError("served_model must not be empty")


class ModelProvider(Protocol):
    async def complete(self, model: str, request: ModelRequest) -> ModelReply: ...


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str
    published_at: str | None

    def __post_init__(self) -> None:
        if not self.url:
            raise ValueError("url must not be empty")


class SearchService(Protocol):
    price_micros: int

    async def search(self, query: str, limit: int, language: str | None) -> list[SearchHit]: ...


@dataclass(frozen=True)
class FetchedPage:
    status: str
    final_url: str
    http_status: int | None
    content_type: str | None
    body: bytes
    detail: str | None

    def __post_init__(self) -> None:
        if self.status not in {status.value for status in SourceStatus}:
            raise ValueError(f"unknown fetch status: {self.status!r}")
        if self.http_status is not None and not 100 <= self.http_status <= 599:
            raise ValueError("http_status must be between 100 and 599")
        if not self.final_url:
            raise ValueError("final_url must not be empty")


class Fetcher(Protocol):
    async def fetch(self, url: str, timeout_seconds: float) -> FetchedPage: ...


@dataclass(frozen=True)
class ExtractedText:
    text: str
    title: str | None
    published_at: str | None
    canonical_url: str | None


class Extractor(Protocol):
    def accepts(self, content_type: str) -> bool: ...

    def extract(self, body: bytes, url: str) -> ExtractedText: ...
