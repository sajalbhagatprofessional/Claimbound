"""Compare the numbers and dates in a claim with the quoted passage and its surroundings.

This is a gate, not a judge. When a claim value is missing, the checker returns "not_sure"
without spending a model call. When it is present, the model still decides support.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from claimbound.types import EvidenceJudgment

_MONTHS = {
    "january": 1,
    "jan": 1,
    "february": 2,
    "feb": 2,
    "march": 3,
    "mar": 3,
    "april": 4,
    "apr": 4,
    "may": 5,
    "june": 6,
    "jun": 6,
    "july": 7,
    "jul": 7,
    "august": 8,
    "aug": 8,
    "september": 9,
    "sept": 9,
    "sep": 9,
    "october": 10,
    "oct": 10,
    "november": 11,
    "nov": 11,
    "december": 12,
    "dec": 12,
}
_MONTH = (
    r"(?:january|jan|february|feb|march|mar|april|apr|may|june|jun|july|jul|"
    r"august|aug|september|sept|sep|october|oct|november|nov|december|dec)"
)
_MONTH_DAY_YEAR = re.compile(
    rf"\b({_MONTH})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,\s*|\s+)(\d{{4}})(?!\d)",
    re.IGNORECASE,
)
_DAY_MONTH_YEAR = re.compile(
    rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH})\.?(?:\s*,\s*|\s+)(\d{{4}})(?!\d)",
    re.IGNORECASE,
)
_YEAR_MONTH_DAY = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_NUMERIC_DAY_FIRST = re.compile(r"(?<!\d)(\d{1,2})([-/.])(\d{1,2})\2(\d{4})(?!\d)")
_MONTH_YEAR = re.compile(rf"\b({_MONTH})\.?\s+(\d{{4}})(?!\d)", re.IGNORECASE)
_YEAR_MONTH = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})(?!\d)")

_SPELLED = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}
_PERCENT = r"(?P<percent>\s*(?:%|percent\b|per\s+cent\b))"
_NUMBER = re.compile(
    r"(?<![\d.,])(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)" + _PERCENT + "?",
    re.IGNORECASE,
)
_WORD_NUMBER = re.compile(
    r"(?<![\w-])(?P<word>zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)"
    r"(?![\w-])" + _PERCENT + "?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class DateValue:
    raw: str
    year: int | None = None
    month: int | None = None
    day: int | None = None
    # Ambiguous numeric dates such as 01/05/2026 only match the same digit order.
    ambiguous_key: tuple[int, int, int] | None = None


DateSpan = tuple[int, int, DateValue]


def _month_number(name: str) -> int:
    return _MONTHS[name.lower().rstrip(".")]


def _full_date(year: int, month: int, day: int, raw: str) -> DateValue | None:
    try:
        date(year, month, day)
    except ValueError:
        return None
    return DateValue(raw=raw, year=year, month=month, day=day)


def _month_date(year: int, month: int, raw: str) -> DateValue | None:
    if not 1 <= year <= 9999 or not 1 <= month <= 12:
        return None
    return DateValue(raw=raw, year=year, month=month)


def _without_overlaps(candidates: list[DateSpan], accepted: list[DateSpan]) -> list[DateSpan]:
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    result = list(accepted)
    for candidate in candidates:
        start, end, _ = candidate
        if all(end <= other[0] or other[1] <= start for other in result):
            result.append(candidate)
    return result


def _full_dates(text: str) -> list[DateSpan]:
    candidates: list[DateSpan] = []
    for match in _MONTH_DAY_YEAR.finditer(text):
        value = _full_date(
            int(match.group(3)), _month_number(match.group(1)), int(match.group(2)), match.group(0)
        )
        if value is not None:
            candidates.append((match.start(), match.end(), value))
    for match in _DAY_MONTH_YEAR.finditer(text):
        value = _full_date(
            int(match.group(3)), _month_number(match.group(2)), int(match.group(1)), match.group(0)
        )
        if value is not None:
            candidates.append((match.start(), match.end(), value))
    for match in _YEAR_MONTH_DAY.finditer(text):
        value = _full_date(
            int(match.group(1)), int(match.group(2)), int(match.group(3)), match.group(0)
        )
        if value is not None:
            candidates.append((match.start(), match.end(), value))
    for match in _NUMERIC_DAY_FIRST.finditer(text):
        first, second, year = int(match.group(1)), int(match.group(3)), int(match.group(4))
        raw = match.group(0)
        day_first = _full_date(year, second, first, raw)
        month_first = _full_date(year, first, second, raw)
        if day_first is not None and month_first is not None:
            if (day_first.year, day_first.month, day_first.day) == (
                month_first.year,
                month_first.month,
                month_first.day,
            ):
                value = day_first
            else:
                value = DateValue(raw=raw, ambiguous_key=(year, first, second))
        else:
            value = day_first or month_first
        if value is not None:
            candidates.append((match.start(), match.end(), value))
    return _without_overlaps(candidates, [])


def _all_dates(text: str) -> list[DateSpan]:
    accepted = _full_dates(text)
    short: list[DateSpan] = []
    for match in _MONTH_YEAR.finditer(text):
        value = _month_date(int(match.group(2)), _month_number(match.group(1)), match.group(0))
        if value is not None:
            short.append((match.start(), match.end(), value))
    for match in _YEAR_MONTH.finditer(text):
        value = _month_date(int(match.group(1)), int(match.group(2)), match.group(0))
        if value is not None:
            short.append((match.start(), match.end(), value))
    accepted = _without_overlaps(short, accepted)
    accepted.sort(key=lambda item: item[0])
    return accepted


def _same_date(claim: DateValue, context: DateValue) -> bool:
    if claim.ambiguous_key is not None or context.ambiguous_key is not None:
        return claim.ambiguous_key is not None and claim.ambiguous_key == context.ambiguous_key
    if (claim.year, claim.month) != (context.year, context.month):
        return False
    return claim.day is None or claim.day == context.day


def _mask(text: str, spans: list[DateSpan]) -> str:
    chars = list(text)
    for start, end, _ in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _ascii_number(raw: str) -> str | None:
    result: list[str] = []
    for char in raw:
        if char in ",.":
            result.append(char)
        else:
            try:
                result.append(str(unicodedata.decimal(char)))
            except (TypeError, ValueError):
                return None
    return "".join(result).replace(",", "")


def _number_tokens(text: str) -> list[tuple[Decimal, bool, str]]:
    tokens: list[tuple[Decimal, bool, str]] = []
    for match in _NUMBER.finditer(text):
        raw = _ascii_number(match.group("number"))
        if raw is None:
            continue
        tokens.append((Decimal(raw), bool(match.group("percent")), match.group(0).strip()))
    for match in _WORD_NUMBER.finditer(text):
        tokens.append(
            (
                Decimal(_SPELLED[match.group("word").lower()]),
                bool(match.group("percent")),
                match.group(0).strip(),
            )
        )
    return tokens


def missing_values(claim: str, context: str) -> tuple[str, ...]:
    """Return claim values that are absent from the context, in first-seen order."""
    claim_dates = _all_dates(claim)
    context_dates = _all_dates(context)
    missing: list[str] = []

    def add(label: str) -> None:
        if label not in missing:
            missing.append(label)

    for claim_date in (span[2] for span in claim_dates):
        if not any(_same_date(claim_date, other) for other in (span[2] for span in context_dates)):
            add(claim_date.raw)

    context_numbers = {(value, percent) for value, percent, _ in _number_tokens(context)}
    masked_claim = _mask(claim, claim_dates)
    for value, percent, label in _number_tokens(masked_claim):
        if (value, percent) not in context_numbers:
            add(label)
    return tuple(missing)


def number_gate(claim: str, context: str) -> EvidenceJudgment | None:
    """Return not_sure for a missing claim value. Return None when the checker may run."""
    if missing_values(claim, context):
        return EvidenceJudgment.NOT_SURE
    return None
