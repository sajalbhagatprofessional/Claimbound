"""Plain-text extraction."""

from __future__ import annotations

from claimbound.types import ExtractedText

from .base import media_type


class TextExtractor:
    def accepts(self, content_type: str) -> bool:
        return media_type(content_type) == "text/plain"

    def extract(self, body: bytes, url: str) -> ExtractedText:
        try:
            text = body.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = body.decode("utf-8", errors="replace")
        return ExtractedText(text=text, title=None, published_at=None, canonical_url=None)
