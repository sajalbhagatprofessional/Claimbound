"""Shared extraction errors and the timed worker process wrapper."""

from __future__ import annotations

import multiprocessing
from typing import Any

from claimbound.types import ExtractedText, Extractor

MIN_TEXT_CHARS = 200
DEFAULT_TIMEOUT_SECONDS = 15.0


class ExtractionError(RuntimeError):
    """Extraction failed in a clean, reportable way."""


class ExtractionTooShort(ExtractionError):
    """The page yielded under 200 characters of text."""


class UnsupportedContent(ExtractionError):
    """No installed extractor accepts this content type."""


def media_type(content_type: str | None) -> str:
    return (content_type or "").split(";", 1)[0].strip().lower()


def _worker(extractor: Extractor, body: bytes, url: str, connection: Any) -> None:
    try:
        result = extractor.extract(body, url)
        connection.send(
            (
                "ok",
                (
                    result.text,
                    result.title,
                    result.published_at,
                    result.canonical_url,
                ),
            )
        )
    except BaseException as error:
        try:
            connection.send(("error", f"{type(error).__name__}: {error}"))
        except Exception:
            pass
    finally:
        connection.close()


def _stop(process: multiprocessing.Process) -> None:
    if process.is_alive():
        process.terminate()
        process.join(timeout=1.0)
    if process.is_alive():
        process.kill()
        process.join(timeout=1.0)


def run_in_worker(
    extractor: Extractor,
    body: bytes,
    url: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
) -> ExtractedText:
    """Run one extractor in its own process. Stop it at the time limit and fail cleanly."""
    if timeout_seconds <= 0:
        raise ExtractionError("extraction time limit reached")
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe(duplex=False)
    process = context.Process(
        target=_worker,
        args=(extractor, body, url, child),
        daemon=True,
    )
    try:
        process.start()
    except Exception as error:
        parent.close()
        child.close()
        raise ExtractionError(f"could not start extraction worker: {error}") from error
    child.close()

    status: str | None = None
    payload: Any = None
    try:
        if not parent.poll(timeout_seconds):
            raise ExtractionError(f"extraction timed out after {timeout_seconds:g} seconds")
        try:
            status, payload = parent.recv()
        except EOFError as error:
            raise ExtractionError("extraction worker stopped without a result") from error
    finally:
        parent.close()
        _stop(process)

    if status != "ok":
        raise ExtractionError(str(payload))
    text, title, published_at, canonical_url = payload
    result = ExtractedText(
        text=str(text),
        title=str(title) if title is not None else None,
        published_at=str(published_at) if published_at is not None else None,
        canonical_url=str(canonical_url) if canonical_url is not None else None,
    )
    if len(result.text.strip()) < MIN_TEXT_CHARS:
        raise ExtractionTooShort(
            f"page has under {MIN_TEXT_CHARS} characters of text; "
            "an optional browser add-on may help"
        )
    return result
