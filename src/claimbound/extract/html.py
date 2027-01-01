"""HTML extraction with trafilatura."""

from __future__ import annotations

from claimbound.types import ExtractedText

from .base import ExtractionError, media_type

_HTML_TYPES = frozenset({"text/html", "application/xhtml+xml"})


class HtmlExtractor:
    def accepts(self, content_type: str) -> bool:
        return media_type(content_type) in _HTML_TYPES

    def extract(self, body: bytes, url: str) -> ExtractedText:
        try:
            import trafilatura
        except Exception as error:  # pragma: no cover - only when the dependency is missing
            raise ExtractionError("HTML extraction is not available") from error
        try:
            document = trafilatura.load_html(body)
            if document is None:
                return ExtractedText("", None, None, None)
            text = (
                trafilatura.extract(
                    document,
                    url=url,
                    output_format="txt",
                    include_comments=False,
                    include_tables=True,
                )
                or ""
            )
            metadata = trafilatura.extract_metadata(document, default_url=url)
        except Exception as error:
            raise ExtractionError(f"could not extract HTML: {error}") from error

        title = getattr(metadata, "title", None) if metadata is not None else None
        published_at = getattr(metadata, "date", None) if metadata is not None else None
        found_url = getattr(metadata, "url", None) if metadata is not None else None
        # trafilatura falls back to the page URL when no canonical link exists.
        canonical = found_url if found_url and found_url != url else None
        return ExtractedText(
            text=text,
            title=str(title) if title else None,
            published_at=str(published_at) if published_at else None,
            canonical_url=str(canonical) if canonical else None,
        )
