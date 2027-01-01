from dataclasses import FrozenInstanceError

import pytest

from claimbound.types import (
    ClaimVerdict,
    Depth,
    EvidenceJudgment,
    ExtractedText,
    FetchedPage,
    JobKind,
    JobStatus,
    ModelReply,
    ModelRequest,
    QuestionKind,
    RunStatus,
    SearchHit,
    SourceStatus,
    SpendingState,
    SubquestionStatus,
)


@pytest.mark.parametrize(
    ("enum", "values"),
    [
        (
            RunStatus,
            {
                "awaiting_approval",
                "queued",
                "running",
                "paused",
                "done",
                "failed",
                "cancelled",
            },
        ),
        (QuestionKind, {"lookup", "compare", "list", "open"}),
        (Depth, {"quick", "standard", "deep", "exhaustive"}),
        (SubquestionStatus, {"open", "partial", "answered", "dropped"}),
        (JobKind, {"plan", "search", "fetch", "read", "check", "review", "write", "draft"}),
        (JobStatus, {"ready", "running", "done", "failed"}),
        (SourceStatus, {"ok", "blocked", "robots", "failed", "unsupported"}),
        (ClaimVerdict, {"supported", "disputed", "unverified"}),
        (
            EvidenceJudgment,
            {"pending", "supports", "contradicts", "unrelated", "not_sure"},
        ),
        (SpendingState, {"reserved", "settled", "released", "unknown"}),
    ],
)
def test_states_match_the_store(enum, values):
    assert {item.value for item in enum} == values
    with pytest.raises(ValueError):
        enum("not-a-state")


def test_model_request_accepts_valid_values_and_is_frozen():
    request = ModelRequest("system", "user", {"type": "object"}, 100, 2.5)
    assert request.max_output_tokens == 100
    with pytest.raises(FrozenInstanceError):
        request.timeout_seconds = 3


@pytest.mark.parametrize(
    ("max_tokens", "timeout"),
    [(0, 1), (-1, 1), (1, 0), (1, -0.5)],
)
def test_model_request_rejects_invalid_limits(max_tokens, timeout):
    with pytest.raises(ValueError):
        ModelRequest("s", "u", {}, max_tokens, timeout)


def test_model_reply_allows_missing_counts_and_cost():
    reply = ModelReply("ok", None, None, None, "provider/model")
    assert reply.output_tokens is None
    assert ModelReply("ok", 0, 0, 0, "m").cost_micros == 0


@pytest.mark.parametrize("field", ["input_tokens", "output_tokens", "cost_micros"])
def test_model_reply_rejects_negative_numbers(field):
    values = {"input_tokens": 1, "output_tokens": 1, "cost_micros": 1, field: -1}
    with pytest.raises(ValueError):
        ModelReply(
            "ok", values["input_tokens"], values["output_tokens"], values["cost_micros"], "m"
        )


def test_model_reply_needs_served_model():
    with pytest.raises(ValueError):
        ModelReply("ok", 1, 1, 1, "")


def test_search_hit_needs_a_url():
    assert SearchHit("https://example.org", "Title", "Snippet", None).url
    with pytest.raises(ValueError):
        SearchHit("", "Title", "Snippet", None)


@pytest.mark.parametrize("status", ["ok", "blocked", "robots", "failed", "unsupported"])
def test_fetched_page_accepts_known_statuses(status):
    page = FetchedPage(status, "https://example.org", 200, "text/html", b"<p>x</p>", None)
    assert page.status == status


@pytest.mark.parametrize("status", ["", "done", "OK"])
def test_fetched_page_rejects_unknown_status(status):
    with pytest.raises(ValueError):
        FetchedPage(status, "https://example.org", None, None, b"", None)


@pytest.mark.parametrize("code", [99, 600, 0])
def test_fetched_page_rejects_invalid_http_status(code):
    with pytest.raises(ValueError):
        FetchedPage("failed", "https://example.org", code, None, b"", "bad gateway")


def test_fetched_page_rejects_empty_final_url():
    with pytest.raises(ValueError):
        FetchedPage("failed", "", None, None, b"", "no url")


def test_extracted_text_allows_missing_metadata():
    extracted = ExtractedText("body", None, None, None)
    assert extracted.text == "body"
