"""Split page text into overlapping sections and pick sections for a sub-question."""

from __future__ import annotations

import re

from claimbound.evidence.quotes import normalize_text

TARGET_CHARS = 12_000
OVERLAP_CHARS = 500
_WORD = re.compile(r"\w+", re.UNICODE)


def _preferred_cut(text: str, start: int, end: int) -> int:
    """Prefer a paragraph break, then a newline, then a space in the second half."""
    floor = start + (end - start) // 2
    for separator in ("\n\n", "\n", " "):
        position = text.rfind(separator, floor, end)
        if position > start:
            return position + len(separator)
    return end


def split_sections(
    text: str,
    *,
    target_chars: int = TARGET_CHARS,
    overlap_chars: int = OVERLAP_CHARS,
) -> list[str]:
    """Split text into sections of about target_chars with overlap_chars overlap."""
    if not isinstance(target_chars, int) or target_chars <= 0:
        raise ValueError("target_chars must be a positive whole number")
    if not isinstance(overlap_chars, int) or overlap_chars < 0:
        raise ValueError("overlap_chars must be a non-negative whole number")
    if overlap_chars >= target_chars:
        raise ValueError("overlap_chars must be smaller than target_chars")
    if not text:
        return []
    if len(text) <= target_chars:
        return [text]

    sections: list[str] = []
    start = 0
    length = len(text)
    while start < length:
        end = min(length, start + target_chars)
        cut = _preferred_cut(text, start, end) if end < length else end
        sections.append(text[start:cut])
        if cut >= length:
            break
        next_start = cut - overlap_chars
        if next_start <= start:
            next_start = start + 1
        start = next_start
    return sections


def _words(text: str) -> set[str]:
    return {word for word in _WORD.findall(normalize_text(text).casefold()) if len(word) > 1}


def select_sections(
    text: str,
    subquestion: str,
    *,
    limit: int = 2,
    target_chars: int = TARGET_CHARS,
    overlap_chars: int = OVERLAP_CHARS,
) -> list[str]:
    """Return up to limit sections sharing the most words with the sub-question.

    Selected sections keep their document order.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive whole number")
    sections = split_sections(text, target_chars=target_chars, overlap_chars=overlap_chars)
    if len(sections) <= limit:
        return sections
    wanted = _words(subquestion)
    scored = sorted(
        enumerate(sections),
        key=lambda pair: (-len(wanted & _words(pair[1])), pair[0]),
    )
    chosen = sorted(index for index, _ in scored[:limit])
    return [sections[index] for index in chosen]


__all__ = ["OVERLAP_CHARS", "TARGET_CHARS", "select_sections", "split_sections"]
