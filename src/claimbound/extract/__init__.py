"""Turn fetched bytes into clean text."""

from __future__ import annotations

from claimbound.types import ExtractedText, Extractor

from .base import (
    DEFAULT_TIMEOUT_SECONDS,
    MIN_TEXT_CHARS,
    ExtractionError,
    ExtractionTooShort,
    UnsupportedContent,
    media_type,
    run_in_worker,
)
from .html import HtmlExtractor
from .pdf import PdfExtractor
from .text import TextExtractor

_EXTRACTORS: tuple[Extractor, ...] = (HtmlExtractor(), PdfExtractor(), TextExtractor())


def select_extractor(content_type: str | None) -> Extractor | None:
    for extractor in _EXTRACTORS:
        if extractor.accepts(content_type or ""):
            return extractor
    return None


def extract_page(
    body: bytes,
    content_type: str | None,
    url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ExtractedText:
    """Select an extractor and run it in a timed worker process."""
    extractor = select_extractor(content_type)
    if extractor is None:
        raise UnsupportedContent(f"unsupported content type: {content_type!r}")
    return run_in_worker(extractor, body, url, timeout_seconds=timeout_seconds)


__all__ = [
    "DEFAULT_TIMEOUT_SECONDS",
    "MIN_TEXT_CHARS",
    "ExtractionError",
    "ExtractionTooShort",
    "ExtractedText",
    "Extractor",
    "HtmlExtractor",
    "PdfExtractor",
    "TextExtractor",
    "UnsupportedContent",
    "extract_page",
    "media_type",
    "run_in_worker",
    "select_extractor",
]
