"""Model adapter for Anthropic's Messages API."""

from __future__ import annotations

from typing import Any

import httpx

from claimbound.errors import TemporaryFailure
from claimbound.providers.base import (
    HttpProvider,
    load_json,
    raise_provider_error,
    token_count,
)
from claimbound.types import ModelReply, ModelRequest

# Current Messages API version, as documented for structured outputs.
API_VERSION = "2026-10-21"
_AUTH_STYLES = ("bearer", "x-api-key")


class AnthropicProvider(HttpProvider):
    """Call an Anthropic ``/v1/messages`` endpoint."""

    supported_formats = ("json_schema", "plain")

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        api_version: str = API_VERSION,
        auth_style: str = "bearer",
        default_format: str = "json_schema",
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(api_key=api_key, base_url=base_url, transport=transport)
        if not api_version:
            raise ValueError("api_version must not be empty")
        if auth_style not in _AUTH_STYLES:
            raise ValueError(f"auth_style must be one of {_AUTH_STYLES}")
        if default_format not in self.supported_formats:
            raise ValueError(f"default_format must be one of {self.supported_formats}")
        self._api_version = api_version
        self._auth_style = auth_style
        self._default_format = default_format
        if self._base_url.endswith("/v1/messages"):
            self._endpoint = self._base_url
        elif self._base_url.endswith("/v1"):
            self._endpoint = f"{self._base_url}/messages"
        else:
            self._endpoint = f"{self._base_url}/v1/messages"

    async def complete(self, model: str, request: ModelRequest) -> ModelReply:
        return await self.complete_with_format(model, request, self._default_format)

    async def complete_with_format(
        self, model: str, request: ModelRequest, output_format: str
    ) -> ModelReply:
        if output_format not in self.supported_formats:
            raise ValueError(f"unsupported output format: {output_format!r}")

        body: dict[str, Any] = {
            "model": model,
            "max_tokens": request.max_output_tokens,
            "system": request.system,
            "messages": [{"role": "user", "content": request.user}],
        }
        if output_format == "json_schema":
            body["output_config"] = {
                "format": {"type": "json_schema", "schema": request.schema},
            }

        headers = {
            "Content-Type": "application/json",
            "anthropic-version": self._api_version,
        }
        if self._auth_style == "x-api-key":
            headers["x-api-key"] = self._api_key
        else:
            headers["Authorization"] = f"Bearer {self._api_key}"

        response = await self._post(
            self._endpoint,
            headers=headers,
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
            raise TemporaryFailure("provider returned a non-JSON message")
        if data.get("type") == "error" or data.get("error"):
            message, haystack = self._error_detail(response, data)
            message = message.replace("provider returned HTTP 200:", "provider reported an error:")
            raise_provider_error(
                status=response.status_code,
                headers=response.headers,
                haystack=haystack,
                message=self._clean(message),
                output_format=output_format,
            )

        content = data.get("content")
        text: str | None = None
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    value = block.get("text")
                    if isinstance(value, str):
                        parts.append(value)
            if parts:
                text = "".join(parts)
        if text is None:
            raise TemporaryFailure("provider returned no message text")

        usage = data.get("usage")
        if not isinstance(usage, dict):
            usage = {}
        token_fields = (
            token_count(usage.get("input_tokens")),
            token_count(usage.get("cache_creation_input_tokens")),
            token_count(usage.get("cache_read_input_tokens")),
        )
        known_tokens = [value for value in token_fields if value is not None]
        input_tokens = sum(known_tokens) if known_tokens else None
        output_tokens = token_count(usage.get("output_tokens"))
        served_model = data.get("model")
        if not isinstance(served_model, str) or not served_model:
            served_model = model
        return ModelReply(
            text=text,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_micros=None,
            served_model=served_model,
        )


__all__ = ["API_VERSION", "AnthropicProvider"]
