"""JSON schemas for model replies, copied from docs/prompts.md."""

import copy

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

WRITE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["report"],
    "properties": {"report": {"type": "string"}},
}

DRAFT_SCHEMA = copy.deepcopy(CHECK_SCHEMA)
DRAFT_SCHEMA["properties"]["judgments"]["items"]["properties"]["judgment"]["enum"] = [
    "supports",
    "contradicts",
    "unrelated",
    "not_sure",
    "opinion",
]

__all__ = ["CHECK_SCHEMA", "DRAFT_SCHEMA", "PLAN_SCHEMA", "READ_SCHEMA", "WRITE_SCHEMA"]
