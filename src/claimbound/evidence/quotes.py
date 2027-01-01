"""Find an exact quote in saved text after typographic normalization.

Matching is never fuzzy. The normal form drops letter case from nothing and keeps every
word and number. A position map turns a match in the normal form back into the exact
slice of saved text, which is what gets stored and shown.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass

MIN_QUOTE_CHARS = 20
MAX_QUOTE_CHARS = 600

_PLAIN = str.maketrans(
    {
        "\u2018": "'",  # left single quotation mark
        "\u2019": "'",  # right single quotation mark
        "\u201a": "'",  # single low-9 quotation mark
        "\u201b": "'",  # single high-reversed-9 quotation mark
        "\u201c": '"',  # left double quotation mark
        "\u201d": '"',  # right double quotation mark
        "\u201e": '"',  # double low-9 quotation mark
        "\u201f": '"',  # double high-reversed-9 quotation mark
        "\u2010": "-",  # hyphen
        "\u2011": "-",  # non-breaking hyphen
        "\u2012": "-",  # figure dash
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
        "\u2015": "-",  # horizontal bar
        "\u2212": "-",  # minus sign
        "\u2043": "-",  # hyphen bullet
        "\ufe58": "-",  # small em dash
        "\ufe63": "-",  # small hyphen-minus
    }
)
_REMOVED = frozenset(
    {
        "\u00ad",  # soft hyphen
        "\u180e",  # Mongolian vowel separator
        "\u200b",  # zero width space
        "\u200c",  # zero width non-joiner
        "\u200d",  # zero width joiner
        "\u2060",  # word joiner
        "\ufeff",  # zero width no-break space
    }
)


@dataclass(frozen=True)
class QuoteMatch:
    quote: str
    start: int
    end: int


def _is_continuation(previous: str, current: str) -> bool:
    """True when current belongs to the same composition group as previous."""
    if unicodedata.category(current).startswith("M"):
        return True
    code = ord(current)
    if 0xFE00 <= code <= 0xFE0F or 0xE0100 <= code <= 0xE01EF:  # variation selectors
        return True
    if 0x1F3FB <= code <= 0x1F3FF:  # emoji skin tone modifiers
        return True
    return _is_hangul_jamo(previous) and _is_hangul_jamo(current)


def _is_hangul_jamo(char: str) -> bool:
    code = ord(char)
    return 0x1100 <= code <= 0x11FF or 0xA960 <= code <= 0xA97F or 0xD7B0 <= code <= 0xD7FF


def _segments(text: str) -> list[tuple[int, int]]:
    """Group characters that Unicode composition may join into one character."""
    if not text:
        return []
    segments: list[tuple[int, int]] = []
    start = 0
    for index in range(1, len(text)):
        if not _is_continuation(text[index - 1], text[index]):
            segments.append((start, index))
            start = index
    segments.append((start, len(text)))
    return segments


def _with_positions(text: str) -> tuple[str, list[int], list[int]]:
    """Return normalized characters and the original span behind each one."""
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    for seg_start, seg_end in _segments(text):
        normalized = unicodedata.normalize("NFKC", text[seg_start:seg_end])
        for char in normalized:
            chars.append(char)
            starts.append(seg_start)
            ends.append(seg_end)
    return "".join(chars), starts, ends


def _normalize(text: str) -> tuple[str, list[int], list[int]]:
    """Apply the full normalization and keep positions for every output character."""
    raw, raw_starts, raw_ends = _with_positions(text)
    chars: list[str] = []
    starts: list[int] = []
    ends: list[int] = []
    space_start: int | None = None
    space_end: int | None = None

    def flush_space() -> None:
        nonlocal space_start, space_end
        if space_start is not None:
            chars.append(" ")
            starts.append(space_start)
            ends.append(space_end if space_end is not None else space_start + 1)
            space_start = None
            space_end = None

    for char, start, end in zip(raw, raw_starts, raw_ends, strict=True):
        if char in _REMOVED:
            continue
        char = char.translate(_PLAIN)
        if char.isspace():
            if space_start is None:
                space_start = start
            space_end = end
            continue
        flush_space()
        chars.append(char)
        starts.append(start)
        ends.append(end)
    flush_space()
    return "".join(chars), starts, ends


def normalize_text(text: str) -> str:
    """Return the exact form used for comparison. It is case-sensitive."""
    return _normalize(text)[0]


def match_quote(saved_text: str, quote: str) -> QuoteMatch | None:
    """Return the exact saved slice for quote, or None when no exact match exists."""
    supplied = quote.strip()
    if len(supplied) < MIN_QUOTE_CHARS or len(supplied) > MAX_QUOTE_CHARS:
        return None
    normalized_quote = normalize_text(supplied).strip()
    if not normalized_quote:
        return None

    normalized_page, starts, ends = _normalize(saved_text)
    index = normalized_page.find(normalized_quote)
    if index < 0:
        return None
    start = starts[index]
    end = ends[index + len(normalized_quote) - 1]
    return QuoteMatch(saved_text[start:end], start, end)
