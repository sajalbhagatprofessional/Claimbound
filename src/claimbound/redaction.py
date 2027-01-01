"""Remove known secrets from text before it reaches a log, event, or error."""

from __future__ import annotations


def redact(text: str, *secrets: str) -> str:
    """Replace every known secret in text with ``[redacted]``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


__all__ = ["redact"]
