"""PDF text extraction with pypdf."""

from __future__ import annotations

from io import BytesIO

from claimbound.types import ExtractedText

from .base import ExtractionError, media_type


class PdfExtractor:
    def accepts(self, content_type: str) -> bool:
        return media_type(content_type) == "application/pdf"

    def extract(self, body: bytes, url: str) -> ExtractedText:
        try:
            from pypdf import PdfReader
        except Exception as error:  # pragma: no cover - only when the dependency is missing
            raise ExtractionError("PDF extraction is not available") from error
        try:
            with BytesIO(body) as stream:
                reader = PdfReader(stream)
                if reader.is_encrypted:
                    try:
                        unlocked = reader.decrypt("")
                    except Exception as error:
                        raise ExtractionError("PDF is encrypted") from error
                    if not unlocked:
                        raise ExtractionError("PDF is encrypted")
                parts: list[str] = []
                for page in reader.pages:
                    page_text = page.extract_text() or ""
                    if page_text.strip():
                        parts.append(page_text.strip())
                metadata = reader.metadata
                title = getattr(metadata, "title", None) if metadata is not None else None
        except ExtractionError:
            raise
        except Exception as error:
            raise ExtractionError(f"could not extract PDF: {error}") from error
        return ExtractedText(
            text="\n\n".join(parts),
            title=str(title).strip() if title and str(title).strip() else None,
            published_at=None,
            canonical_url=None,
        )
