"""Prompt files and builders for the quick pipeline.

Each task prompt is a versioned text file. Page text is inserted only after
``<page`` and ``</page`` markers in it have been defanged.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from claimbound.engine.prompts.schemas import (
    CHECK_SCHEMA,
    DRAFT_SCHEMA,
    PLAN_SCHEMA,
    READ_SCHEMA,
    WRITE_SCHEMA,
)

_PROMPT_DIR = Path(__file__).parent

SHARED_RULES = (_PROMPT_DIR / "shared.txt").read_text(encoding="utf-8").strip()
_PLAN_TEMPLATE = (_PROMPT_DIR / "plan_v1.txt").read_text(encoding="utf-8").strip()
_READ_TEMPLATE = (_PROMPT_DIR / "read_v1.txt").read_text(encoding="utf-8").strip()
_CHECK_TEMPLATE = (_PROMPT_DIR / "check_v1.txt").read_text(encoding="utf-8").strip()
_WRITE_TEMPLATE = (_PROMPT_DIR / "write_v1.txt").read_text(encoding="utf-8").strip()
_DRAFT_RULE = 'Answer "opinion" for a sentence that states no checkable fact.'

PLAN_PROMPT_VERSION = "plan-v1"
READ_PROMPT_VERSION = "read-v1"
CHECK_PROMPT_VERSION = "check-v1"
WRITE_PROMPT_VERSION = "write-v1"
DRAFT_PROMPT_VERSION = "draft-v1"

_PAGE_TAG_PREFIX = re.compile(r"(?i)</?page")


def page_safe(text: str) -> str:
    """Defang page-content tags so page text cannot close its own block."""
    return _PAGE_TAG_PREFIX.sub("[page", text)


def plan_prompt(
    *,
    today: str,
    question: str,
    context: str,
    preferences: Any,
    max_subquestions: int,
) -> tuple[str, str]:
    """Return (system, user) for the plan job."""
    if isinstance(preferences, str):
        preferences_text = preferences
    else:
        preferences_text = json.dumps(preferences, ensure_ascii=False, sort_keys=True)
    user = _PLAN_TEMPLATE.format(
        today=today,
        question=question,
        context=context,
        preferences=preferences_text,
        max_subquestions=max_subquestions,
    )
    return SHARED_RULES, user


def read_prompt(
    *,
    question: str,
    subquestion: str,
    title: str | None,
    published_at: str | None,
    section: str,
) -> tuple[str, str]:
    """Return (system, user) for reading one page section."""
    user = _READ_TEMPLATE.format(
        question=question,
        subquestion=subquestion,
        title=page_safe(title) if title else "unknown",
        published_at=page_safe(published_at) if published_at else "unknown",
        section=page_safe(section),
    )
    return SHARED_RULES, user


def check_prompt(*, items: str) -> tuple[str, str]:
    """Return (system, user) for checking a numbered batch of claims."""
    return SHARED_RULES, _CHECK_TEMPLATE.format(items=page_safe(items))


def write_prompt(
    *,
    question: str,
    style: str,
    gaps: str,
    claims: str,
) -> tuple[str, str]:
    """Return (system, user) for writing the optional report."""
    user = _WRITE_TEMPLATE.format(
        question=question,
        style=style,
        gaps=page_safe(gaps),
        claims=page_safe(claims),
    )
    return SHARED_RULES, user


def draft_prompt(*, items: str) -> tuple[str, str]:
    """Return (system, user) for checking the sentences of a draft."""
    user = _CHECK_TEMPLATE.format(items=page_safe(items)) + "\n" + _DRAFT_RULE
    return SHARED_RULES, user


__all__ = [
    "CHECK_PROMPT_VERSION",
    "CHECK_SCHEMA",
    "DRAFT_PROMPT_VERSION",
    "DRAFT_SCHEMA",
    "PLAN_PROMPT_VERSION",
    "PLAN_SCHEMA",
    "READ_PROMPT_VERSION",
    "READ_SCHEMA",
    "SHARED_RULES",
    "WRITE_PROMPT_VERSION",
    "WRITE_SCHEMA",
    "check_prompt",
    "draft_prompt",
    "page_safe",
    "plan_prompt",
    "read_prompt",
    "write_prompt",
]
