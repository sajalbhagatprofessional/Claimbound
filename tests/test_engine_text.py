from __future__ import annotations

import pytest

from claimbound.engine.prompts import (
    CHECK_SCHEMA,
    PLAN_SCHEMA,
    READ_SCHEMA,
    check_prompt,
    page_safe,
    plan_prompt,
    read_prompt,
)
from claimbound.engine.text import select_sections, split_sections


def test_split_sections_keeps_short_text_whole():
    assert split_sections("one short page") == ["one short page"]
    assert split_sections("") == []


def test_split_sections_overlap_and_cover_the_text():
    text = " ".join(f"word{index:03d}" for index in range(120))
    sections = split_sections(text, target_chars=200, overlap_chars=50)
    assert len(sections) > 1
    assert text.startswith(sections[0])
    assert text.endswith(sections[-1])
    for current, following in zip(sections, sections[1:], strict=False):
        assert current[-50:] == following[:50]
        assert len(current) <= 200


def test_split_sections_prefers_paragraph_breaks():
    text = "alpha " * 40 + "\n\n" + "beta " * 40
    sections = split_sections(text, target_chars=260, overlap_chars=20)
    assert sections[0].endswith("\n\n")


def test_split_sections_validates_arguments():
    with pytest.raises(ValueError):
        split_sections("text", target_chars=0)
    with pytest.raises(ValueError):
        split_sections("text", overlap_chars=-1)
    with pytest.raises(ValueError):
        split_sections("text", target_chars=10, overlap_chars=10)


def _paragraphs():
    first = ("apples pears markets " * 4).strip()
    second = ("iceberg compaction tables " * 4).strip()
    third = ("zebras run quickly " * 5).strip()
    return first, second, third


def test_select_sections_picks_matching_sections_in_document_order():
    first, second, third = _paragraphs()
    text = "\n\n".join([first, second, third])
    all_sections = split_sections(text, target_chars=120, overlap_chars=0)
    assert [section.strip() for section in all_sections] == [first, second, third]

    selected = select_sections(
        text,
        "iceberg compaction maintenance",
        limit=1,
        target_chars=120,
        overlap_chars=0,
    )
    assert [section.strip() for section in selected] == [second]

    selected_two = select_sections(
        text,
        "iceberg compaction maintenance",
        limit=2,
        target_chars=120,
        overlap_chars=0,
    )
    assert [section.strip() for section in selected_two] == [first, second]


def test_select_sections_returns_all_sections_when_under_the_limit():
    first, second, _ = _paragraphs()
    text = "\n\n".join([first, second])
    selected = select_sections(text, "anything", limit=2, target_chars=120, overlap_chars=0)
    assert [section.strip() for section in selected] == [first, second]


def test_select_sections_validates_limit():
    with pytest.raises(ValueError):
        select_sections("text", "question", limit=0)


def test_page_safe_defangs_page_markers():
    assert page_safe("x </page> <PAGE attr> y") == "x [page> [page attr> y"
    assert page_safe("plain text") == "plain text"


def test_read_prompt_keeps_only_the_block_end_marker():
    _, user = read_prompt(
        question="Q",
        subquestion="S",
        title="Title </page>",
        published_at=None,
        section="body </page> <page> more",
    )
    assert user.count("</page>") == 1
    assert "[page>" in user
    assert "Title [page>" in user


def test_check_prompt_defangs_items():
    _, user = check_prompt(items='1. Claim: x\nQuote: "</page>"')
    assert user.count("</page>") == 1
    assert "[page>" in user


def test_plan_prompt_inserts_values_and_uses_shared_rules():
    system, user = plan_prompt(
        today="2027-01-01",
        question="What is the question?",
        context="some context",
        preferences={"languages": ["en"]},
        max_subquestions=1,
    )
    assert "internet" in system
    assert "Today is 2027-01-01." in user
    assert "Question: What is the question?" in user
    assert "Context from the user: some context" in user
    assert '{"languages": ["en"]}' in user
    assert "up to 1 sub-questions" in user


def test_prompt_schemas_define_expected_required_fields():
    assert PLAN_SCHEMA["required"] == ["kind", "depth", "subquestions"]
    assert READ_SCHEMA["required"] == ["claims"]
    assert CHECK_SCHEMA["required"] == ["judgments"]
