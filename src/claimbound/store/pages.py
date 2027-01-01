"""Saved page text, stored unchanged in files named by their SHA-256 hash."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from .paths import home_dir, page_path, pages_dir, validate_sha256


def write_page_text(home: Path | str, text: str) -> str:
    """Save text and return its SHA-256 digest. Existing text is never rewritten."""
    data = text.encode("utf-8")
    digest = hashlib.sha256(data).hexdigest()
    home_dir(home)
    folder = pages_dir(home)
    target = folder / f"{digest}.txt"
    if target.exists():
        os.chmod(target, 0o600)
        return digest

    handle, temporary = tempfile.mkstemp(prefix=".page-", dir=folder)
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, target)
        os.chmod(target, 0o600)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return digest


def read_page_text(home: Path | str, digest: str) -> str:
    """Read saved text without newline conversion, so positions stay exact."""
    path = page_path(home, validate_sha256(digest))
    return path.read_bytes().decode("utf-8")
