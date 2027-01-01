"""The only errors a model provider adapter may raise."""

from __future__ import annotations

from datetime import datetime


class ProviderError(Exception):
    """Base class for errors that model provider adapters raise."""


class RateLimited(ProviderError):
    """The provider asked us to slow down for a short time."""

    def __init__(self, retry_after: float | None = None, message: str | None = None) -> None:
        if retry_after is not None and retry_after < 0:
            raise ValueError("retry_after must not be negative")
        self.retry_after = retry_after
        super().__init__(message or "provider rate limit reached")


class QuotaExhausted(ProviderError):
    """A daily or paid quota is used up."""

    def __init__(self, resets_at: datetime | None = None, message: str | None = None) -> None:
        if resets_at is not None and resets_at.tzinfo is None:
            raise ValueError("resets_at must include a time zone")
        self.resets_at = resets_at
        super().__init__(message or "provider quota is exhausted")


class TemporaryFailure(ProviderError):
    """A timeout, dropped connection, or server error."""

    def __init__(self, message: str = "temporary provider failure") -> None:
        super().__init__(message)


class BadKey(ProviderError):
    """The provider refused the account key."""

    def __init__(self, message: str = "provider refused the account key") -> None:
        super().__init__(message)


class ModelUnavailable(ProviderError):
    """The model was removed or the account may not use it."""

    def __init__(self, message: str = "model is unavailable") -> None:
        super().__init__(message)


class RequestRejected(ProviderError):
    """The provider rejected this request and would reject it again unchanged."""

    def __init__(self, message: str = "provider rejected the request") -> None:
        super().__init__(message)
