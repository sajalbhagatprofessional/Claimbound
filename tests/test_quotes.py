import random

import pytest

from claimbound.evidence.quotes import MAX_QUOTE_CHARS, MIN_QUOTE_CHARS, match_quote, normalize_text


@pytest.mark.parametrize(
    ("saved", "quote"),
    [
        (
            "She said \u201cthe plan works for everyone.\u201d",
            'She said "the plan works for everyone."',
        ),
        (
            "The range is 10\u201420 items per box.",
            "The range is 10-20 items per box.",
        ),
        (
            "The o\ufb03ce is e\ufb03cient enough.",
            "The office is efficient enough.",
        ),
        (
            "Line one\n  line two continues here.",
            "Line one line two continues here.",
        ),
        (
            "Price\u00a0is 50\u202fdollars\u2009today.",
            "Price is 50 dollars today.",
        ),
        (
            "The extra\u00adordinary plan works.",
            "The extraordinary plan works.",
        ),
        (
            "The zero\u200bwidth join\u2060er works.",
            "The zerowidth joiner works.",
        ),
        (
            "Caf\u00e9 culture is changing fast.",
            "Cafe\u0301 culture is changing fast.",
        ),
        (
            "Launch \U0001f680\U0001f469\u200d\U0001f4bb was a success.",
            "Launch \U0001f680\U0001f469\u200d\U0001f4bb was a success.",
        ),
        (
            "한국어 텍스트는 정확히 일치합니다.",
            "한국어 텍스트는 정확히 일치합니다.",
        ),
        (
            "الْعَرَبِيَّةُ لُغَةٌ جَمِيلَةٌ",
            "الْعَرَبِيَّةُ لُغَةٌ جَمِيلَةٌ",
        ),
        (
            "हिन्दी पाठ भी सटीक रूप से मिलता है।",
            "हिन्दी पाठ भी सटीक रूप से मिलता है।",
        ),
    ],
)
def test_typographic_and_unicode_forms_match(saved, quote):
    result = match_quote(saved, quote)
    assert result is not None
    assert result.quote == saved[result.start : result.end]
    assert normalize_text(result.quote) == normalize_text(quote.strip())


def test_changed_words_fail():
    saved = "The quick brown fox jumps over the lazy dog."
    quote = "The quick brown cat jumps over the lazy dog."
    assert match_quote(saved, quote) is None


def test_changed_case_fails():
    saved = "The Quick Brown Fox Jumps Over The Lazy Dog."
    quote = "the quick brown fox jumps over the lazy dog."
    assert match_quote(saved, quote) is None


def test_three_dots_are_not_a_wildcard():
    saved = "The quick brown fox jumps over the lazy dog."
    quote = "The quick brown ... jumps over the lazy dog."
    assert match_quote(saved, quote) is None


def test_a_literal_three_dots_still_matches():
    saved = "The quick brown ... jumps over the lazy dog."
    quote = "The quick brown ... jumps over the lazy dog."
    assert match_quote(saved, quote) is not None


def test_one_changed_letter_fails():
    saved = "Tables need regular compaction to stay fast."
    quote = "Tables need regular compacting to stay fast."
    assert match_quote(saved, quote) is None


def test_quote_returns_original_characters_and_positions():
    saved = "Start. \u201cQuoting is exact enough,\u201d she said. End."
    quote = '"Quoting is exact enough," she said.'
    result = match_quote(saved, quote)
    assert result is not None
    assert result.quote == "\u201cQuoting is exact enough,\u201d she said."
    assert result.start == saved.index(result.quote)
    assert result.end == result.start + len(result.quote)
    assert saved[result.start : result.end] == result.quote


def test_whitespace_runs_and_newlines_keep_an_exact_slice():
    saved = "Prefix.\r\n\r\nThe quick brown\n\tfox jumps.\r\n\r\nSuffix."
    result = match_quote(saved, "The quick brown fox jumps.")
    assert result is not None
    assert result.quote == "The quick brown\n\tfox jumps."
    assert saved[result.start : result.end] == result.quote


def test_outer_whitespace_in_the_supplied_quote_is_ignored():
    saved = "Intro. The passage is long enough to count. End."
    result = match_quote(saved, "  The passage is long enough to count.  ")
    assert result is not None
    assert result.quote == "The passage is long enough to count."


def test_the_first_exact_occurrence_is_used():
    saved = "First long repeated sentence. Middle. First long repeated sentence."
    result = match_quote(saved, "First long repeated sentence.")
    assert result is not None
    assert result.start == 0


@pytest.mark.parametrize("length", [MIN_QUOTE_CHARS, MAX_QUOTE_CHARS])
def test_quote_length_boundaries_are_accepted(length):
    saved = "a" * 700
    result = match_quote(saved, "a" * length)
    assert result is not None
    assert len(result.quote) == length


@pytest.mark.parametrize("length", [MIN_QUOTE_CHARS - 1, MAX_QUOTE_CHARS + 1])
def test_quotes_outside_the_length_limits_fail(length):
    assert match_quote("a" * 700, "a" * length) is None


@pytest.mark.parametrize("quote", ["", "   ", "\u200b" * 25, "short quote here"])
def test_empty_or_short_quotes_fail(quote):
    assert match_quote("A saved page with plenty of words in it.", quote) is None


def test_removed_characters_alone_do_not_make_a_quote():
    saved = "A saved page with plenty of words in it."
    assert match_quote(saved, "\u200b" * 30) is None


def test_normalize_text_collapses_whitespace_and_keeps_case():
    assert normalize_text("A\u00a0\tB\r\nC") == "A B C"
    assert normalize_text("A B") != normalize_text("a b")


def random_passage(rng: random.Random) -> tuple[str, str]:
    plain = ["office", "efficient", "well-known", "caf\u00e9", "alpha", "beta", "gamma", "delta"]
    variants = {
        "office": "o\ufb03ce",
        "efficient": "e\ufb03cient",
        "well-known": "well\u2014known",
        "caf\u00e9": "cafe\u0301",
    }
    spaces = [" ", "  ", "\n", "\t", "\u00a0", "\r\n", " \n "]
    count = rng.randint(4, 9)
    quote_words: list[str] = []
    saved_words: list[str] = []
    for _ in range(count):
        base = rng.choice(plain)
        digits = str(rng.randrange(1000))
        quote_words.append(base + digits)
        saved_words.append(variants.get(base, base) + digits)
    saved_passage = "".join(
        word + (rng.choice(spaces) if i + 1 < count else "") for i, word in enumerate(saved_words)
    )
    return saved_passage, " ".join(quote_words)


def test_one_thousand_random_passages_keep_exact_positions():
    rng = random.Random(20261231)
    for i in range(1000):
        saved_passage, quote = random_passage(rng)
        prefix = f"Unique start marker {i:04d}. "
        suffix = f" Unique end marker {i:04d}."
        saved = prefix + saved_passage + suffix

        result = match_quote(saved, quote)
        assert result is not None, f"passage {i} did not match: {quote!r}"
        assert result.quote == saved[result.start : result.end]
        assert result.start == len(prefix), f"passage {i} started at the wrong place"
        assert result.end == len(prefix) + len(saved_passage), f"passage {i} ended wrongly"
        assert normalize_text(result.quote) == normalize_text(quote)
