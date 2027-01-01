"""Private folders and paths for the local store."""

from __future__ import annotations

import os
import re
from pathlib import Path

_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def home_dir(home: Path | str | None = None) -> Path:
    """Return the claimbound home folder, create it, and keep it private."""
    if home is None:
        raw = os.environ.get("CLAIMBOUND_HOME", "")
        path = Path(raw).expanduser() if raw else Path.home() / ".local" / "share" / "claimbound"
    else:
        path = Path(home).expanduser()
    return _private_dir(path)


def pages_dir(home: Path | str, *, create: bool = True) -> Path:
    path = Path(home).expanduser() / "pages"
    if not create:
        return path
    return _private_dir(path)


def _private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def validate_sha256(digest: str) -> str:
    if not _SHA256.fullmatch(digest):
        raise ValueError("page text name must be a lowercase SHA-256 hex digest")
    return digest


def page_path(home: Path | str, digest: str) -> Path:
    return pages_dir(home, create=False) / f"{validate_sha256(digest)}.txt"
