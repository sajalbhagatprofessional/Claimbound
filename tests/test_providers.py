import asyncio
import json
from datetime import UTC, datetime

import httpx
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
from claimbound.providers.anthropic import API_VERSION, AnthropicProvider
from claimbound.providers.base import UnsupportedFormat, redact
from claimbound.providers.openai_format import OpenAIFormatProvider
from claimbound.providers.structured import complete_json
from claimbound.types import ModelRequest

KEY = "sk-test-secret-9f8e7d6c5b4a"
ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}
REQUEST = ModelRequest(
    system="You answer briefly.",
    user="Say hi.",
    schema=ANSWER_SCHEMA,
    max_output_tokens=123,
    timeout_seconds=5.0,
)


def run_openai(handler, call, **kwargs):
    provider = OpenAIFormatProvider(
        api_key=KEY,
        base_url="https://api.example.test/v1",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )

    async def go():
        async with provider:
            return await call(provider)

    return asyncio.run(go())


def run_anthropic(handler, call, *, base_url="https://api.example.test", **kwargs):
    provider = AnthropicProvider(
        api_key=KEY,
        base_url=base_url,
        transport=httpx.MockTransport(handler),
        **kwargs,
    )

    async def go():
        async with provider:
            return await call(provider)

    return asyncio.run(go())


def openai_ok(content='{"answer":"ok"}', **extra):
    payload = {
        "id": "chatcmpl-1",
        "model": "served/model",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "cost": 0.0012},
    }
    payload.update(extra)
    return payload


def anthropic_ok():
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "claude-served",
        "content": [
            {"type": "thinking", "thinking": "private reasoning"},
            {"type": "text", "text": '{"answer":'},
            {"type": "text", "text": '"ok"}'},
        ],
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 20,
            "output_tokens": 8,
            "cache_creation_input_tokens": 2,
            "cache_read_input_tokens": 5,
        },
    }


def test_openai_complete_sends_expected_request_and_reads_reply():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=openai_ok())

    reply = run_openai(handler, lambda provider: provider.complete("requested/model", REQUEST))

    sent = seen[0]
    body = json.loads(sent.content)
    assert sent.method == "POST"
    assert str(sent.url) == "https://api.example.test/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["content-type"] == "application/json"
    assert KEY not in sent.content.decode()
    assert body["model"] == "requested/model"
    assert body["messages"] == [
        {"role": "system", "content": "You answer briefly."},
        {"role": "user", "content": "Say hi."},
    ]
    assert body["max_completion_tokens"] == 123
    assert "max_tokens" not in body
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "claimbound_reply",
            "strict": True,
            "schema": ANSWER_SCHEMA,
        },
    }
    assert reply.text == '{"answer":"ok"}'
    assert reply.input_tokens == 11
    assert reply.output_tokens == 7
    assert reply.cost_micros == 1200
    assert reply.served_model == "served/model"


def test_openai_uses_configured_max_tokens_field_and_formats():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=openai_ok())

    async def call(provider):
        replies = []
        for output_format in ("plain", "json_object", "json_schema"):
            replies.append(await provider.complete_with_format("m", REQUEST, output_format))
        return replies

    replies = run_openai(handler, call, max_tokens_field="max_tokens")
    assert [reply.text for reply in replies] == ['{"answer":"ok"}'] * 3
    bodies = [json.loads(sent.content) for sent in seen]
    assert all(body["max_tokens"] == 123 for body in bodies)
    assert all("max_completion_tokens" not in body for body in bodies)
    assert "response_format" not in bodies[0]
    assert bodies[1]["response_format"] == {"type": "json_object"}
    assert bodies[2]["response_format"]["type"] == "json_schema"


def test_openai_reads_content_parts_and_input_output_usage_names():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": [
                                {"type": "text", "text": '{"answer":'},
                                {"type": "text", "text": '"ok"}'},
                            ],
                        }
                    }
                ],
                "usage": {"input_tokens": 4, "output_tokens": 2},
            },
        )

    reply = run_openai(handler, lambda provider: provider.complete("requested/model", REQUEST))
    assert reply.text == '{"answer":"ok"}'
    assert reply.input_tokens == 4
    assert reply.output_tokens == 2
    assert reply.cost_micros is None
    assert reply.served_model == "requested/model"


def test_openai_reports_present_zero_cost_as_zero_not_missing():
    def handler(request):
        return httpx.Response(
            200,
            json={
                "model": "m",
                "choices": [{"message": {"content": '{"answer":"ok"}'}}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0, "cost": 0},
            },
        )

    reply = run_openai(handler, lambda provider: provider.complete("m", REQUEST))
    assert reply.input_tokens == 0
    assert reply.output_tokens == 0
    assert reply.cost_micros == 0


@pytest.mark.parametrize(
    ("status", "payload", "headers", "expected"),
    [
        pytest.param(
            401,
            {"error": {"message": f"Incorrect API key: {KEY}", "code": "invalid_api_key"}},
            {},
            BadKey,
            id="bad-key",
        ),
        pytest.param(403, {"error": {"message": "Forbidden"}}, {}, BadKey, id="forbidden"),
        pytest.param(
            404,
            {"error": {"message": "The model does not exist", "code": "model_not_found"}},
            {},
            ModelUnavailable,
            id="model-unavailable",
        ),
        pytest.param(
            400,
            {"error": {"message": "model is not available"}},
            {},
            ModelUnavailable,
            id="model-unavailable-on-400",
        ),
        pytest.param(
            400,
            {
                "error": {
                    "message": "maximum context length exceeded",
                    "code": "context_length_exceeded",
                }
            },
            {},
            RequestRejected,
            id="context-too-long",
        ),
        pytest.param(
            400,
            {"error": {"message": "response_format json_schema is not supported"}},
            {},
            UnsupportedFormat,
            id="format-unsupported",
        ),
        pytest.param(
            429,
            {"error": {"message": "Rate limit reached"}},
            {"retry-after": "2.5"},
            RateLimited,
            id="rate-limited",
        ),
        pytest.param(
            429,
            {
                "error": {
                    "message": "You exceeded your current quota",
                    "code": "insufficient_quota",
                }
            },
            {},
            QuotaExhausted,
            id="quota-exhausted",
        ),
        pytest.param(
            402,
            {"error": {"message": "Insufficient credits"}},
            {},
            QuotaExhausted,
            id="no-credits",
        ),
        pytest.param(
            500, {"error": {"message": "internal error"}}, {}, TemporaryFailure, id="server-error"
        ),
        pytest.param(
            503,
            {"error": {"message": "service unavailable"}},
            {},
            TemporaryFailure,
            id="service-unavailable",
        ),
        pytest.param(
            408,
            {"error": {"message": "request timeout"}},
            {},
            TemporaryFailure,
            id="timeout-status",
        ),
    ],
)
def test_openai_maps_recorded_http_errors_without_leaking_the_key(
    status, payload, headers, expected
):
    def handler(request):
        return httpx.Response(status, json=payload, headers=headers)

    with pytest.raises(expected) as caught:
        run_openai(handler, lambda provider: provider.complete("m", REQUEST))
    error = caught.value
    assert isinstance(error, ProviderError)
    assert str(status) in str(error)
    assert KEY not in str(error)
    assert KEY not in repr(error)
    if expected is RateLimited:
        assert error.retry_after == 2.5
    if expected is UnsupportedFormat:
        assert isinstance(error, RequestRejected)
    if expected is QuotaExhausted:
        assert error.resets_at is None


def test_openai_maps_200_error_bodies_and_rate_limits():
    def handler(request):
        return httpx.Response(
            200,
            json={"error": {"message": "Rate limit reached", "code": "rate_limit_exceeded"}},
            headers={"retry-after": "3"},
        )

    with pytest.raises(RateLimited) as caught:
        run_openai(handler, lambda provider: provider.complete("m", REQUEST))
    assert caught.value.retry_after == 3.0
    assert KEY not in str(caught.value)


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(httpx.Response(200, content=b"not json"), id="non-json"),
        pytest.param(httpx.Response(200, json={"choices": []}), id="no-choices"),
        pytest.param(
            httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
            id="no-content",
        ),
        pytest.param(
            httpx.Response(200, json={"choices": [{"message": "not an object"}]}),
            id="bad-message",
        ),
        pytest.param(
            httpx.Response(200, content=f'{{"choices": "bad {KEY}"}}'.encode()),
            id="malformed-body-with-key",
        ),
    ],
)
def test_openai_rejects_unusable_success_replies_as_temporary(response):
    def handler(request):
        return response

    with pytest.raises(TemporaryFailure) as caught:
        run_openai(handler, lambda provider: provider.complete("m", REQUEST))
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


def test_openai_maps_network_timeout_and_connection_errors():
    def timeout_handler(request):
        raise httpx.ReadTimeout("read timed out", request=request)

    with pytest.raises(TemporaryFailure, match="timed out"):
        run_openai(timeout_handler, lambda provider: provider.complete("m", REQUEST))

    def connect_handler(request):
        raise httpx.ConnectError(f"connection failed for {KEY}", request=request)

    with pytest.raises(TemporaryFailure) as caught:
        run_openai(connect_handler, lambda provider: provider.complete("m", REQUEST))
    assert "connection failed" in str(caught.value)
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


def test_anthropic_complete_sends_expected_request_and_reads_reply():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=anthropic_ok())

    reply = run_anthropic(handler, lambda provider: provider.complete("requested/claude", REQUEST))

    sent = seen[0]
    body = json.loads(sent.content)
    assert sent.method == "POST"
    assert str(sent.url) == "https://api.example.test/v1/messages"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    assert sent.headers["anthropic-version"] == API_VERSION
    assert "x-api-key" not in sent.headers
    assert sent.headers["content-type"] == "application/json"
    assert KEY not in sent.content.decode()
    assert body["model"] == "requested/claude"
    assert body["max_tokens"] == 123
    assert body["system"] == "You answer briefly."
    assert body["messages"] == [{"role": "user", "content": "Say hi."}]
    assert body["output_config"] == {"format": {"type": "json_schema", "schema": ANSWER_SCHEMA}}
    assert reply.text == '{"answer":"ok"}'
    assert reply.input_tokens == 27
    assert reply.output_tokens == 8
    assert reply.cost_micros is None
    assert reply.served_model == "claude-served"


def test_anthropic_plain_format_uses_v1_base_url_and_x_api_key_style():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json=anthropic_ok())

    reply = run_anthropic(
        handler,
        lambda provider: provider.complete_with_format("claude", REQUEST, "plain"),
        base_url="https://api.example.test/v1",
        auth_style="x-api-key",
    )
    assert reply.text == '{"answer":"ok"}'
    sent = seen[0]
    body = json.loads(sent.content)
    assert str(sent.url) == "https://api.example.test/v1/messages"
    assert sent.headers["x-api-key"] == KEY
    assert "authorization" not in sent.headers
    assert "output_config" not in body


def test_anthropic_rejects_the_openai_json_mode_format():
    provider = AnthropicProvider(
        api_key=KEY,
        base_url="https://api.example.test",
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )

    async def go():
        async with provider:
            with pytest.raises(ValueError, match="unsupported output format"):
                await provider.complete_with_format("claude", REQUEST, "json_object")

    asyncio.run(go())


@pytest.mark.parametrize(
    ("status", "error", "headers", "expected"),
    [
        pytest.param(
            401,
            {"type": "authentication_error", "message": f"invalid key {KEY}"},
            {},
            BadKey,
            id="bad-key",
        ),
        pytest.param(
            403, {"type": "permission_error", "message": "not allowed"}, {}, BadKey, id="forbidden"
        ),
        pytest.param(
            404,
            {"type": "not_found_error", "message": "model: claude-x not found"},
            {},
            ModelUnavailable,
            id="model-unavailable",
        ),
        pytest.param(
            400,
            {
                "type": "invalid_request_error",
                "message": "output_config.format is not supported for this model",
            },
            {},
            UnsupportedFormat,
            id="format-unsupported",
        ),
        pytest.param(
            400,
            {"type": "invalid_request_error", "message": "prompt is too long"},
            {},
            RequestRejected,
            id="prompt-too-long",
        ),
        pytest.param(
            413,
            {"type": "request_too_large", "message": "request exceeds limit"},
            {},
            RequestRejected,
            id="request-too-large",
        ),
        pytest.param(
            429,
            {"type": "rate_limit_error", "message": "Rate limit exceeded"},
            {"retry-after": "4"},
            RateLimited,
            id="rate-limited",
        ),
        pytest.param(
            429,
            {
                "type": "rate_limit_error",
                "message": "You have reached your API usage limits",
                "details": {"error_code": "enforced_spend_limit_reached"},
            },
            {"anthropic-ratelimit-requests-reset": "2027-01-01T00:00:00Z"},
            QuotaExhausted,
            id="quota-exhausted",
        ),
        pytest.param(
            500,
            {"type": "api_error", "message": "internal error"},
            {},
            TemporaryFailure,
            id="server-error",
        ),
        pytest.param(
            529,
            {"type": "overloaded_error", "message": "Overloaded"},
            {},
            TemporaryFailure,
            id="overloaded",
        ),
    ],
)
def test_anthropic_maps_recorded_http_errors_without_leaking_the_key(
    status, error, headers, expected
):
    def handler(request):
        return httpx.Response(status, json={"type": "error", "error": error}, headers=headers)

    with pytest.raises(expected) as caught:
        run_anthropic(handler, lambda provider: provider.complete("claude", REQUEST))
    value = caught.value
    assert isinstance(value, ProviderError)
    assert str(status) in str(value)
    assert KEY not in str(value)
    assert KEY not in repr(value)
    if expected is RateLimited:
        assert value.retry_after == 4.0
    if expected is QuotaExhausted:
        assert value.resets_at == datetime(2027, 1, 1, tzinfo=UTC)
    if expected is UnsupportedFormat:
        assert isinstance(value, RequestRejected)


def test_anthropic_maps_a_200_error_body_as_temporary_failure():
    def handler(request):
        return httpx.Response(
            200,
            json={"type": "error", "error": {"type": "api_error", "message": f"failed {KEY}"}},
        )

    with pytest.raises(TemporaryFailure) as caught:
        run_anthropic(handler, lambda provider: provider.complete("claude", REQUEST))
    assert KEY not in str(caught.value)
    assert KEY not in repr(caught.value)


def test_anthropic_rejects_missing_content_as_temporary_failure():
    def handler(request):
        return httpx.Response(200, json={"type": "message", "content": [], "usage": {}})

    with pytest.raises(TemporaryFailure):
        run_anthropic(handler, lambda provider: provider.complete("claude", REQUEST))


def test_structured_json_falls_back_from_schema_to_json_mode_on_the_openai_adapter():
    seen = []

    def handler(request):
        seen.append(request)
        body = json.loads(request.content)
        if body["response_format"]["type"] == "json_schema":
            return httpx.Response(
                400,
                json={"error": {"message": "response_format json_schema is not supported"}},
            )
        return httpx.Response(200, json=openai_ok(content='```json\n{"answer":"ok"}\n```'))

    result = run_openai(
        handler,
        lambda provider: complete_json(provider, "requested/model", REQUEST),
        max_tokens_field="max_tokens",
    )
    assert result.value == {"answer": "ok"}
    assert result.method == "json_object"
    assert result.attempts == 2
    assert [json.loads(sent.content)["response_format"]["type"] for sent in seen] == [
        "json_schema",
        "json_object",
    ]


def test_redact_removes_every_known_key():
    text = redact(f"first {KEY} and second other-secret", KEY, "other-secret")
    assert text == "first [redacted] and second [redacted]"
