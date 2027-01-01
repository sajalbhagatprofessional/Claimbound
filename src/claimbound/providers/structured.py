"""Get valid JSON from a model: parse, validate, and ask once more on failure."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from claimbound.providers.base import StructuredProvider, UnsupportedFormat
from claimbound.types import ModelProvider, ModelReply, ModelRequest


class StructuredError(RuntimeError):
    """A model reply stayed invalid after the allowed repair ask."""


class InvalidJSON(StructuredError):
    """A reply did not contain a complete JSON value."""


@dataclass(frozen=True)
class StructuredReply:
    value: Any
    reply: ModelReply
    method: str
    attempts: int


_THINK_RE = re.compile(r"<think\b[^>]*>.*?</think\s*>", re.IGNORECASE | re.DOTALL)
_FENCE_LINE_RE = re.compile(r"(?m)^[ \t]*```[^\n]*$")
_JSON_START_RE = re.compile(r"[\[{]")


def strip_think(text: str) -> str:
    """Remove paired <think> sections before looking for JSON."""
    return _THINK_RE.sub("", text)


def strip_code_fences(text: str) -> str:
    """Remove Markdown code-fence marker lines."""
    return _FENCE_LINE_RE.sub("", text)


def parse_json_reply(text: str) -> Any:
    """Return the first complete JSON object or array in a reply."""
    cleaned = strip_code_fences(strip_think(text))
    decoder = json.JSONDecoder()
    for match in _JSON_START_RE.finditer(cleaned):
        try:
            value, _ = decoder.raw_decode(cleaned, match.start())
        except ValueError:
            continue
        return value
    raise InvalidJSON("reply has no complete JSON value")


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False


_TYPE_NAMES = frozenset({"null", "boolean", "integer", "number", "string", "array", "object"})

# Fail closed instead of silently skipping a constraint we do not implement.
_UNSUPPORTED_SCHEMA_KEYWORDS = frozenset(
    {
        "$ref",
        "$dynamicRef",
        "not",
        "if",
        "then",
        "else",
        "patternProperties",
        "dependentSchemas",
        "dependentRequired",
        "propertyNames",
        "contains",
        "prefixItems",
        "additionalItems",
        "unevaluatedProperties",
        "unevaluatedItems",
    }
)


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _json_equal(left[key], right[key]) for key in left
        )
    return type(left) is type(right) and left == right


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def schema_errors(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Return human-readable schema violations; an empty list means valid."""
    errors: list[str] = []
    _validate(value, schema, path, errors)
    return errors


def _validate(value: Any, schema: Any, path: str, errors: list[str]) -> None:
    if schema is True:
        return
    if schema is False:
        errors.append(f"{path}: no value is allowed here")
        return
    if not isinstance(schema, dict):
        errors.append(f"{path}: schema must be an object or boolean")
        return

    for keyword in sorted(_UNSUPPORTED_SCHEMA_KEYWORDS):
        if keyword in schema:
            errors.append(f"{path}: schema uses unsupported keyword {keyword!r}")
            return

    if "type" in schema:
        declared = schema["type"]
        types = declared if isinstance(declared, list) else [declared]
        if not types or not all(isinstance(name, str) for name in types):
            errors.append(f"{path}: schema type must be a string or a list of strings")
            return
        for name in types:
            if name not in _TYPE_NAMES:
                errors.append(f"{path}: schema uses unsupported type {name!r}")
                return
        if not any(_matches_type(value, name) for name in types):
            expected = " or ".join(types)
            errors.append(f"{path}: expected {expected}, got {_json_type(value)}")

    if "enum" in schema:
        options = schema["enum"]
        if not isinstance(options, list):
            errors.append(f"{path}: schema enum must be a list")
        elif not any(_json_equal(value, option) for option in options):
            errors.append(f"{path}: value {value!r} is not one of {options!r}")

    if "const" in schema and not _json_equal(value, schema["const"]):
        errors.append(f"{path}: value must be {schema['const']!r}")

    for keyword in ("allOf", "anyOf", "oneOf"):
        if keyword not in schema:
            continue
        choices = schema[keyword]
        if not isinstance(choices, list) or not choices:
            errors.append(f"{path}: schema {keyword} must be a non-empty list")
            continue
        results = [schema_errors(value, choice, path) for choice in choices]
        if keyword == "allOf":
            for result in results:
                errors.extend(result)
        elif keyword == "anyOf":
            if not any(not result for result in results):
                errors.append(f"{path}: value does not match any allowed schema")
        else:
            matches = sum(1 for result in results if not result)
            if matches != 1:
                errors.append(f"{path}: value must match exactly one allowed schema")

    if isinstance(value, dict):
        _validate_object(value, schema, path, errors)
    if isinstance(value, list):
        _validate_array(value, schema, path, errors)
    if isinstance(value, str):
        _validate_string(value, schema, path, errors)
    if _is_number(value):
        _validate_number(value, schema, path, errors)


def _validate_object(
    value: dict[str, Any], schema: dict[str, Any], path: str, errors: list[str]
) -> None:
    properties = schema.get("properties")
    if properties is None:
        properties = {}
    if not isinstance(properties, dict):
        errors.append(f"{path}: schema properties must be an object")
        properties = {}

    required = schema.get("required")
    if required is not None:
        if not isinstance(required, list) or not all(isinstance(key, str) for key in required):
            errors.append(f"{path}: schema required must be a list of strings")
        else:
            for key in required:
                if key not in value:
                    errors.append(f"{path}: missing required key {key!r}")

    for key, subschema in properties.items():
        if key in value:
            _validate(value[key], subschema, f"{path}.{key}", errors)

    additional = schema.get("additionalProperties", True)
    if additional is False:
        for key in value:
            if key not in properties:
                errors.append(f"{path}: unexpected key {key!r}")
    elif additional is not True:
        for key, item in value.items():
            if key not in properties:
                _validate(item, additional, f"{path}.{key}", errors)

    for keyword, comparison in (("minProperties", "min"), ("maxProperties", "max")):
        if keyword not in schema:
            continue
        limit = schema[keyword]
        if not _is_count(limit):
            errors.append(f"{path}: schema {keyword} must be a whole number")
        elif comparison == "min" and len(value) < limit:
            errors.append(f"{path}: expected at least {limit} properties, got {len(value)}")
        elif comparison == "max" and len(value) > limit:
            errors.append(f"{path}: expected at most {limit} properties, got {len(value)}")


def _validate_array(value: list[Any], schema: dict[str, Any], path: str, errors: list[str]) -> None:
    for keyword, comparison in (("minItems", "min"), ("maxItems", "max")):
        if keyword not in schema:
            continue
        limit = schema[keyword]
        if not _is_count(limit):
            errors.append(f"{path}: schema {keyword} must be a whole number")
        elif comparison == "min" and len(value) < limit:
            errors.append(f"{path}: expected at least {limit} items, got {len(value)}")
        elif comparison == "max" and len(value) > limit:
            errors.append(f"{path}: expected at most {limit} items, got {len(value)}")
    if "items" in schema:
        items_schema = schema["items"]
        for index, item in enumerate(value):
            _validate(item, items_schema, f"{path}[{index}]", errors)


def _validate_string(value: str, schema: dict[str, Any], path: str, errors: list[str]) -> None:
    for keyword, comparison in (("minLength", "min"), ("maxLength", "max")):
        if keyword not in schema:
            continue
        limit = schema[keyword]
        if not _is_count(limit):
            errors.append(f"{path}: schema {keyword} must be a whole number")
        elif comparison == "min" and len(value) < limit:
            errors.append(f"{path}: expected at least {limit} characters, got {len(value)}")
        elif comparison == "max" and len(value) > limit:
            errors.append(f"{path}: expected at most {limit} characters, got {len(value)}")
    if "pattern" in schema:
        pattern = schema["pattern"]
        if not isinstance(pattern, str):
            errors.append(f"{path}: schema pattern must be a string")
        else:
            try:
                if re.search(pattern, value) is None:
                    errors.append(f"{path}: value does not match pattern {pattern!r}")
            except re.error:
                errors.append(f"{path}: schema pattern {pattern!r} is not valid")


def _validate_number(
    value: int | float, schema: dict[str, Any], path: str, errors: list[str]
) -> None:
    limits = (
        ("minimum", lambda actual, limit: actual >= limit, "below minimum"),
        ("maximum", lambda actual, limit: actual <= limit, "above maximum"),
        ("exclusiveMinimum", lambda actual, limit: actual > limit, "not above"),
        ("exclusiveMaximum", lambda actual, limit: actual < limit, "not below"),
    )
    for keyword, check, description in limits:
        if keyword not in schema:
            continue
        limit = schema[keyword]
        if not _is_number(limit):
            errors.append(f"{path}: schema {keyword} must be a number")
            continue
        if not check(value, limit):
            errors.append(f"{path}: value {value!r} is {description} {limit!r}")


def _schema_text(schema: Mapping[str, Any]) -> str:
    return json.dumps(schema, ensure_ascii=False, separators=(",", ":"))


def _request_for_method(request: ModelRequest, method: str) -> ModelRequest:
    if method == "json_schema":
        return request
    suffix = "\n\nReturn one JSON value that matches this JSON Schema:\n" + _schema_text(
        request.schema
    )
    return replace(request, user=request.user + suffix)


def _retry_request(request: ModelRequest, method: str, failure: str) -> ModelRequest:
    note = (
        "\n\nYour previous reply was not accepted: "
        + failure
        + ". Return one JSON value that matches the JSON Schema, and nothing else."
    )
    return _request_for_method(replace(request, user=request.user + note), method)


def _check_reply(text: str, schema: Mapping[str, Any]) -> tuple[Any, str | None]:
    try:
        value = parse_json_reply(text)
    except InvalidJSON as exc:
        return None, str(exc)
    errors = schema_errors(value, schema)
    if not errors:
        return value, None
    shown = errors[:5]
    suffix = f" (and {len(errors) - 5} more)" if len(errors) > 5 else ""
    return value, "schema mismatch: " + "; ".join(shown) + suffix


class MethodMemory:
    """Remember the strongest structured-output method that worked per model."""

    def __init__(self, methods: Mapping[str, str] | None = None) -> None:
        self._methods = dict(methods or {})

    def order(self, model: str, supported: Sequence[str]) -> list[str]:
        unique = list(dict.fromkeys(supported))
        remembered = self._methods.get(model)
        if remembered in unique:
            return [remembered] + [name for name in unique if name != remembered]
        return unique

    def remember(self, model: str, method: str) -> None:
        self._methods[model] = method

    def forget(self, model: str) -> None:
        self._methods.pop(model, None)

    def method_for(self, model: str) -> str | None:
        return self._methods.get(model)

    def as_dict(self) -> dict[str, str]:
        return dict(self._methods)


async def complete_json(
    provider: ModelProvider | StructuredProvider,
    model: str,
    request: ModelRequest,
    *,
    memory: MethodMemory | None = None,
) -> StructuredReply:
    """Call a model with the strongest working format, then repair once if needed."""
    memory = memory if memory is not None else MethodMemory()
    supported = tuple(getattr(provider, "supported_formats", ("plain",)))
    if not supported:
        supported = ("plain",)
    ordered = memory.order(model, supported)
    sender = getattr(provider, "complete_with_format", None)
    attempts = 0
    reply: ModelReply | None = None
    method: str | None = None
    last_unsupported: UnsupportedFormat | None = None

    for candidate in ordered:
        candidate_request = _request_for_method(request, candidate)
        try:
            if callable(sender):
                reply = await sender(model, candidate_request, candidate)
            else:
                reply = await provider.complete(model, candidate_request)
        except UnsupportedFormat as exc:
            attempts += 1
            memory.forget(model)
            last_unsupported = exc
            continue
        attempts += 1
        method = candidate
        break

    if reply is None or method is None:
        if last_unsupported is not None:
            raise last_unsupported
        raise StructuredError("no structured-output format could be used")

    value, failure = _check_reply(reply.text, request.schema)
    if failure is None:
        memory.remember(model, method)
        return StructuredReply(value=value, reply=reply, method=method, attempts=attempts)

    retry = _retry_request(request, method, failure)
    if callable(sender):
        second_reply = await sender(model, retry, method)
    else:
        second_reply = await provider.complete(model, retry)
    attempts += 1
    value, second_failure = _check_reply(second_reply.text, request.schema)
    if second_failure is not None:
        raise StructuredError(f"model {model!r} returned invalid JSON twice: {second_failure}")
    memory.remember(model, method)
    return StructuredReply(value=value, reply=second_reply, method=method, attempts=attempts)


__all__ = [
    "InvalidJSON",
    "MethodMemory",
    "StructuredError",
    "StructuredReply",
    "complete_json",
    "parse_json_reply",
    "schema_errors",
    "strip_code_fences",
    "strip_think",
]
