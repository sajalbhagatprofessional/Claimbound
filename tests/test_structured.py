import asyncio
import copy
from typing import Any

import pytest

from claimbound.errors import RequestRejected
from claimbound.providers.base import UnsupportedFormat
from claimbound.providers.structured import (
    InvalidJSON,
    MethodMemory,
    StructuredError,
    complete_json,
    parse_json_reply,
    schema_errors,
)
from claimbound.types import ModelReply, ModelRequest

ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
}
READ_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claims"],
    "properties": {
        "claims": {
            "type": "array",
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["claim", "quote", "item"],
                "properties": {
                    "claim": {"type": "string"},
                    "quote": {"type": "string"},
                    "item": {"type": ["string", "null"]},
                },
            },
        }
    },
}
PLAN_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "depth", "subquestions"],
    "properties": {
        "kind": {"enum": ["lookup", "compare", "list", "open"]},
        "depth": {"enum": ["quick", "standard", "deep"]},
        "subquestions": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["text", "importance", "queries"],
                "properties": {
                    "text": {"type": "string"},
                    "importance": {"type": "integer", "minimum": 1, "maximum": 3},
                    "queries": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 2,
                        "items": {"type": "string"},
                    },
                },
            },
        },
    },
}
CHECK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["judgments"],
    "properties": {
        "judgments": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["number", "reason", "judgment"],
                "properties": {
                    "number": {"type": "integer"},
                    "reason": {"type": "string"},
                    "judgment": {"enum": ["supports", "contradicts", "unrelated", "not_sure"]},
                },
            },
        }
    },
}
VALID_READ = {
    "claims": [{"claim": "Tables compact.", "quote": "Tables compact now.", "item": None}]
}
VALID_PLAN = {
    "kind": "compare",
    "depth": "quick",
    "subquestions": [
        {"text": "Which is easier to maintain?", "importance": 3, "queries": ["a", "b"]}
    ],
}
VALID_CHECK = {
    "judgments": [
        {"number": 1, "reason": "The quote states it.", "judgment": "supports"},
    ]
}


def make_request(schema=ANSWER_SCHEMA):
    return ModelRequest(
        system="You do one step of a research task.",
        user="Return an answer.",
        schema=schema,
        max_output_tokens=200,
        timeout_seconds=10.0,
    )


def model_reply(text: str, model: str = "test/model") -> ModelReply:
    return ModelReply(
        text=text,
        input_tokens=3,
        output_tokens=5,
        cost_micros=None,
        served_model=model,
    )


class FakeProvider:
    supported_formats = ("json_schema", "json_object", "plain")

    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, ModelRequest, str]] = []

    async def complete(self, model: str, request: ModelRequest) -> ModelReply:
        return await self.complete_with_format(model, request, "plain")

    async def complete_with_format(
        self, model: str, request: ModelRequest, output_format: str
    ) -> ModelReply:
        self.calls.append((model, request, output_format))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class PlainOnlyProvider:
    def __init__(self, text: str) -> None:
        self.text = text
        self.requests: list[tuple[str, ModelRequest]] = []

    async def complete(self, model: str, request: ModelRequest) -> ModelReply:
        self.requests.append((model, request))
        return model_reply(self.text)


def assert_schema_error(value: Any, schema: dict, needle: str) -> None:
    errors = schema_errors(value, schema)
    assert errors, f"expected a schema error containing {needle!r}"
    assert any(needle in error for error in errors), errors


def test_parse_json_reply_handles_think_sections_code_fences_and_trailing_text():
    think_open = "<" + "think>"
    think_close = "</" + "think>"
    text = (
        f"{think_open}\nLet me check {{'answer':'fake'}} first.\n{think_close}\n"
        "Here is the result:\n```json\n"
        '{"answer":"real","note":"a } b"}\n'
        "```\nDone."
    )
    assert parse_json_reply(text) == {"answer": "real", "note": "a } b"}


def test_parse_json_reply_takes_the_first_complete_value():
    first = parse_json_reply('prefix {broken} then {"answer":"first"} and {"answer":"second"}')
    assert first == {"answer": "first"}
    assert parse_json_reply("```\n[1,2]\n```") == [1, 2]
    assert parse_json_reply('{"answer":"with a brace } inside"}') == {
        "answer": "with a brace } inside"
    }


@pytest.mark.parametrize(
    "text",
    [
        '{"answer": "unterminated',
        '```json\n{"claims": [{"claim": "cut',
        "No JSON here at all.",
        "",
    ],
)
def test_parse_json_reply_rejects_cut_short_or_missing_json(text):
    with pytest.raises(InvalidJSON, match="complete JSON"):
        parse_json_reply(text)


def test_schema_accepts_valid_replies_for_read_plan_and_check():
    assert schema_errors(VALID_READ, READ_SCHEMA) == []
    assert schema_errors(VALID_PLAN, PLAN_SCHEMA) == []
    assert schema_errors(VALID_CHECK, CHECK_SCHEMA) == []


def test_read_schema_rejects_wrong_fields_and_extra_items():
    assert_schema_error({"claims": "not a list"}, READ_SCHEMA, "expected array")
    assert_schema_error(
        {"claims": [{"claim": "c", "quote": "q"}]}, READ_SCHEMA, "missing required key 'item'"
    )
    assert_schema_error(
        {"claims": [{"claim": "c", "quote": "q", "item": None, "extra": 1}]},
        READ_SCHEMA,
        "unexpected key 'extra'",
    )
    assert_schema_error(
        {"claims": [{"claim": "c", "quote": "q", "item": 3}]},
        READ_SCHEMA,
        "expected string or null, got integer",
    )
    assert_schema_error(
        {"claims": [{"claim": "c", "quote": "q", "item": None}] * 6},
        READ_SCHEMA,
        "expected at most 5 items",
    )
    assert_schema_error({"claims": [], "extra": True}, READ_SCHEMA, "unexpected key 'extra'")


def test_plan_schema_rejects_bad_enum_types_and_ranges():
    cases: list[tuple[dict, str]] = []

    plan = copy.deepcopy(VALID_PLAN)
    plan["kind"] = "other"
    cases.append((plan, "not one of"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["depth"] = "exhaustive"
    cases.append((plan, "not one of"))

    plan = copy.deepcopy(VALID_PLAN)
    del plan["depth"]
    cases.append((plan, "missing required key 'depth'"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"] = []
    cases.append((plan, "expected at least 1 items"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["importance"] = 4
    cases.append((plan, "above maximum 3"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["importance"] = 0
    cases.append((plan, "below minimum 1"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["importance"] = True
    cases.append((plan, "expected integer, got boolean"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["importance"] = 2.0
    cases.append((plan, "expected integer, got number"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["queries"] = []
    cases.append((plan, "expected at least 1 items"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["queries"] = ["a", "b", "c"]
    cases.append((plan, "expected at most 2 items"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["queries"] = [1]
    cases.append((plan, "expected string, got integer"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["subquestions"][0]["extra"] = "x"
    cases.append((plan, "unexpected key 'extra'"))

    plan = copy.deepcopy(VALID_PLAN)
    plan["extra"] = "x"
    cases.append((plan, "unexpected key 'extra'"))

    for value, needle in cases:
        assert_schema_error(value, PLAN_SCHEMA, needle)


def test_check_schema_rejects_a_bad_judgment_and_a_non_integer_number():
    bad = copy.deepcopy(VALID_CHECK)
    bad["judgments"][0]["judgment"] = "probably"
    assert_schema_error(bad, CHECK_SCHEMA, "not one of")

    bad = copy.deepcopy(VALID_CHECK)
    bad["judgments"][0]["number"] = "1"
    assert_schema_error(bad, CHECK_SCHEMA, "expected integer, got string")

    bad = copy.deepcopy(VALID_CHECK)
    del bad["judgments"][0]["reason"]
    assert_schema_error(bad, CHECK_SCHEMA, "missing required key 'reason'")


def test_schema_supports_any_of_string_limits_and_boolean_schemas():
    schema = {
        "anyOf": [
            {"type": "string", "minLength": 3},
            {"type": "integer", "minimum": 5},
        ]
    }
    assert schema_errors("abc", schema) == []
    assert schema_errors(5, schema) == []
    assert schema_errors("ab", schema) != []
    assert schema_errors(4, schema) != []
    assert schema_errors({"anything": 1}, True) == []
    assert schema_errors({"anything": 1}, False) != []


def test_schema_rejects_unsupported_keywords_instead_of_ignoring_them():
    errors = schema_errors({"x": 1}, {"type": "object", "$ref": "#/defs/x"})
    assert any("unsupported keyword '$ref'" in error for error in errors)


def test_method_memory_orders_the_remembered_method_first():
    memory = MethodMemory()
    supported = ("json_schema", "json_object", "plain")
    assert memory.order("m", supported) == ["json_schema", "json_object", "plain"]
    memory.remember("m", "json_object")
    assert memory.order("m", supported) == ["json_object", "json_schema", "plain"]
    memory.remember("m", "unknown")
    assert memory.order("m", supported) == ["json_schema", "json_object", "plain"]
    memory.forget("m")
    assert memory.method_for("m") is None


def test_complete_json_accepts_a_valid_fenced_reply_on_the_first_call():
    provider = FakeProvider([model_reply('```json\n{"answer":"ok"}\n```')])
    reply = asyncio.run(complete_json(provider, "free-model", make_request()))
    assert reply.value == {"answer": "ok"}
    assert reply.method == "json_schema"
    assert reply.attempts == 1
    assert len(provider.calls) == 1
    assert provider.calls[0][2] == "json_schema"
    assert provider.calls[0][1].user == "Return an answer."


def test_complete_json_repairs_one_invalid_reply_and_records_the_error():
    provider = FakeProvider(
        [
            model_reply('{"answer": 5}'),
            model_reply('{"answer":"fixed"}'),
        ]
    )
    reply = asyncio.run(complete_json(provider, "free-model", make_request()))
    assert reply.value == {"answer": "fixed"}
    assert reply.attempts == 2
    assert len(provider.calls) == 2
    assert provider.calls[0][2] == provider.calls[1][2] == "json_schema"
    retry_user = provider.calls[1][1].user
    assert "previous reply was not accepted" in retry_user
    assert "expected string, got integer" in retry_user
    assert retry_user.endswith("and nothing else.")


def test_complete_json_fails_after_a_second_invalid_reply():
    provider = FakeProvider(
        [
            model_reply('{"answer": 5}'),
            model_reply('{"answer": 6}'),
        ]
    )
    with pytest.raises(StructuredError, match="returned invalid JSON twice") as caught:
        asyncio.run(complete_json(provider, "free-model", make_request()))
    assert "expected string, got integer" in str(caught.value)
    assert len(provider.calls) == 2


def test_complete_json_fails_cleanly_on_a_reply_cut_short_twice():
    provider = FakeProvider(
        [
            model_reply('{"answer": "unterminated'),
            model_reply('{"answer": "still unterminated'),
        ]
    )
    with pytest.raises(StructuredError, match="complete JSON") as caught:
        asyncio.run(complete_json(provider, "free-model", make_request()))
    assert "returned invalid JSON twice" in str(caught.value)


def test_complete_json_reports_wrong_nested_fields_in_the_repair_ask():
    provider = FakeProvider(
        [
            model_reply('{"claims":[{"claim":"c","quote":"q"}]}'),
            model_reply('{"claims":[{"claim":"c","quote":"q","item":null}]}'),
        ]
    )
    reply = asyncio.run(complete_json(provider, "free-model", make_request(READ_SCHEMA)))
    assert reply.value == {"claims": [{"claim": "c", "quote": "q", "item": None}]}
    retry_user = provider.calls[1][1].user
    assert "missing required key 'item'" in retry_user


def test_complete_json_falls_back_to_json_mode_and_remembers_it():
    memory = MethodMemory()
    provider = FakeProvider(
        [
            UnsupportedFormat("json_schema is not supported"),
            model_reply('{"answer":"ok"}'),
        ]
    )
    first = asyncio.run(complete_json(provider, "free-model", make_request(), memory=memory))
    assert first.value == {"answer": "ok"}
    assert first.method == "json_object"
    assert first.attempts == 2
    assert [call[2] for call in provider.calls] == ["json_schema", "json_object"]
    second_user = provider.calls[1][1].user
    assert "JSON Schema" in second_user
    assert '"answer"' in second_user
    assert memory.method_for("free-model") == "json_object"

    next_provider = FakeProvider([model_reply('{"answer":"again"}')])
    second = asyncio.run(complete_json(next_provider, "free-model", make_request(), memory=memory))
    assert second.method == "json_object"
    assert second.attempts == 1
    assert [call[2] for call in next_provider.calls] == ["json_object"]


def test_complete_json_falls_back_to_plain_instructions_last():
    provider = FakeProvider(
        [
            UnsupportedFormat("no json schema"),
            UnsupportedFormat("no json mode"),
            model_reply('{"answer":"plain"}'),
        ]
    )
    reply = asyncio.run(complete_json(provider, "free-model", make_request()))
    assert reply.value == {"answer": "plain"}
    assert reply.method == "plain"
    assert reply.attempts == 3
    assert [call[2] for call in provider.calls] == [
        "json_schema",
        "json_object",
        "plain",
    ]
    assert "JSON Schema" in provider.calls[2][1].user
    assert '"answer"' in provider.calls[2][1].user


def test_complete_json_propagates_a_request_rejection_when_all_formats_are_refused():
    provider = FakeProvider(
        [
            UnsupportedFormat("no schema"),
            UnsupportedFormat("no json mode"),
            UnsupportedFormat("no plain"),
        ]
    )
    with pytest.raises(UnsupportedFormat) as caught:
        asyncio.run(complete_json(provider, "free-model", make_request()))
    assert isinstance(caught.value, RequestRejected)
    assert len(provider.calls) == 3


def test_complete_json_works_with_a_plain_model_provider_without_format_methods():
    provider = PlainOnlyProvider('{"answer":"plain"}')
    reply = asyncio.run(complete_json(provider, "simple-model", make_request()))
    assert reply.value == {"answer": "plain"}
    assert reply.method == "plain"
    assert reply.attempts == 1
    assert len(provider.requests) == 1
    sent_model, sent_request = provider.requests[0]
    assert sent_model == "simple-model"
    assert "JSON Schema" in sent_request.user
    assert '"answer"' in sent_request.user
