from datetime import UTC, datetime

import pytest

from claimbound.errors import (
    BadKey,
    ModelUnavailable,
    ProviderError,
    QuotaExhausted,
    RateLimited,
    RequestRejected,
    TemporaryFailure,
)


@pytest.mark.parametrize(
    "error_type",
    [RateLimited, QuotaExhausted, TemporaryFailure, BadKey, ModelUnavailable, RequestRejected],
)
def test_every_provider_error_exists_and_is_one_error_family(error_type):
    error = error_type()
    assert isinstance(error, ProviderError)
    assert isinstance(error, Exception)
    assert str(error)


def test_rate_limited_keeps_retry_after_and_message():
    error = RateLimited(7.5, "slow down")
    assert error.retry_after == 7.5
    assert str(error) == "slow down"
    with pytest.raises(ValueError):
        RateLimited(-1)


def test_quota_exhausted_keeps_reset_time():
    resets = datetime(2027, 1, 2, 0, 0, tzinfo=UTC)
    error = QuotaExhausted(resets)
    assert error.resets_at == resets
    assert str(error) == "provider quota is exhausted"


def test_quota_reset_time_must_have_a_time_zone():
    with pytest.raises(ValueError):
        QuotaExhausted(datetime(2027, 1, 2, 0, 0))


def test_simple_errors_keep_their_messages():
    assert str(BadKey("key refused")) == "key refused"
    assert str(ModelUnavailable("gone")) == "gone"
    assert str(RequestRejected("too long")) == "too long"
    assert str(TemporaryFailure("timeout")) == "timeout"
