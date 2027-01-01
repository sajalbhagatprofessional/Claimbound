"""Model adapter for OpenAI's chat-completions format and compatible servers."""

from __future__ import annotations

from typing import Any

import httpx

from claimbound.errors import TemporaryFailure
from claimbound.providers.base import (
    HttpProvider,
    cost_micros,
    load_json,
    raise_provider_error,
    token_count,
)
from claimbound.types import ModelReply, ModelRequest

_MAX_TOKENS_FIELDS = ("max_completion_tokens", "max_tokens")


def _first_usage(usage: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = usage.get(name)
        if value is not None:
            return value
    return None


def _content_text(content: Any) -> str | None:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        if parts:
            return "".join(parts)
    return None


class OpenAIFormatProvider(HttpProvider):
    """Call an OpenAI-compatible ``/chat/completions`` endpoint.

    The constructor accepts the API root, such as ``https://openrouter.ai/api/v1``.
    """

    supported_formats = ("json_schema", "json_object", "plain")

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        max_tokens_field: str = "max_completion_tokens",
        default_format: str = "json_schema",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(api_key=api_key, base_url=base_url, transport=transport)
        if max_tokens_field not in _MAX_TOKENS_FIELDS:
            raise ValueError(f"max_tokens_field must be one of {_MAX_TOKENS_FIELDS}")
        if default_format not in self.supported_formats:
            raise ValueError(f"default_format must be one of {self.supported_formats}")
        self._max_tokens_field = max_tokens_field
        self._default_format = default_format
        self._endpoint = f"{self._base_url}/chat/completions"

    async def complete(self, model: str, request: ModelRequest) -> ModelReply:
        return await self.complete_with_format(model, request, self._default_format)

    async def complete_with_format(
        self, model: str, request: ModelRequest, output_format: str
    ) -> ModelReply:
        if output_format not in self.supported_formats:
            raise ValueError(f"unsupported output format: {output_format!r}")

        body: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.user},
            ],
            self._max_tokens_field: request.max_output_tokens,
        }
        if output_format == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "claimbound_reply",
                    "strict": True,
                    "schema": request.schema,
                },
            }
        elif output_format == "json_object":
            body["response_format"] = {"type": "json_object"}

        response = await self._post(
            self._endpoint,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            body=body,
            timeout_seconds=request.timeout_seconds,
        )
        data = load_json(response)

        if response.status_code >= 400:
            message, haystack = self._error_detail(response, data)
            raise_provider_error(
                status=response.status_code,
                headers=response.headers,
                haystack=haystack,
                message=self._clean(message),
                output_format=output_format,
            )
        if not isinstance(data, dict):
            raise TemporaryFailure("provider returned a non-JSON completion")
        if data.get("error"):
            message, haystack = self._error_detail(response, data)
            message = message.replace("provider returned HTTP 200:", "provider reported an error:")
            raise_provider_error(
                status=response.status_code,
                headers=response.headers,
                haystack=haystack,
                message=self._clean(message),
                output_format=output_format,
            )

        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise TemporaryFailure("provider returned no completion choices")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise TemporaryFailure("provider returned a malformed completion choice")
        if choice.get("error"):
            message, haystack = self._error_detail(response, {"error": choice["error"]})
            message = message.replace("provider returned HTTP 200:", "provider reported an error:")
            raise_provider_error(
                status=200,
                headers=response.headers,
                haystack=haystack,
                message=self._clean(message),
                output_format=output_format,
            )

        message = choice.get("message")
        if not isinstance(message, dict):
            raise TemporaryFailure("provider returned no assistant message")
        text = _content_text(message.get("content"))
        if text is None:
            raise TemporaryFailure("provider returned no message text")

        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        served_model = data.get("model")
        if not isinstance(served_model, str) or not served_model:
            served_model = model
        return ModelReply(
            text=text,
            input_tokens=token_count(_first_usage(usage, "prompt_tokens", "input_tokens")),
            output_tokens=token_count(_first_usage(usage, "completion_tokens", "output_tokens")),
            cost_micros=cost_micros(usage.get("cost")),
            served_model=served_model,
        )


__all__ = ["OpenAIFormatProvider"]
