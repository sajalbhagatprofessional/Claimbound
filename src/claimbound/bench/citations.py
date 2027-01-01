"""Find the links in a report, test whether they exist, and sample claims for hand checking."""

from __future__ import annotations

import ipaddress
import random
import re
import socket
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

import httpx

_URL = re.compile(r"https?://[^\s<>\"'`\]|\\]+", re.IGNORECASE)
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z\"“(*])|\n+")


def find_urls(text: str) -> list[str]:
    """Return each link once, in order, without the punctuation that surrounds it."""
    found = []
    for match in _URL.finditer(text):
        url = match.group().rstrip(".,;:!?*_")
        while url.endswith(")") and url.count(")") > url.count("("):
            url = url[:-1].rstrip(".,;:!?*_")
        # "[text](https://a.com)(https://b.com)" and similar runs
        found.append(url.split(")(")[0])
    return list(dict.fromkeys(found))


def _is_public(url: str) -> bool:
    """Reports are untrusted, so a link in one must not reach the local network."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    port = parts.port or (443 if parts.scheme == "https" else 80)
    addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    return all(ipaddress.ip_address(a[4][0].split("%")[0]).is_global for a in addresses)


def check_url(url: str, client: httpx.Client, is_public: Callable[[str], bool] = _is_public) -> str:
    """Return "exists", "missing" or "unknown".

    Only a missing host or a 404/410 counts as missing. Sites that refuse automated visits,
    time out or fail are "unknown", because that says nothing about whether the page is real.
    """
    try:
        for _ in range(6):
            if not is_public(url):
                return "unknown"
            with client.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["location"])
                    continue
                if response.status_code in (404, 410):
                    return "missing"
                return "exists" if response.is_success else "unknown"
    except socket.gaierror as error:
        return "missing" if error.errno == socket.EAI_NONAME else "unknown"
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, OSError):
        return "unknown"
    return "unknown"


def cited_sentences(report: str) -> list[tuple[str, str]]:
    """Return (sentence, link) pairs for sentences that contain a link themselves."""
    pairs = []
    for sentence in _SENTENCE_END.split(report):
        words = re.sub(r"\W+", " ", _URL.sub("", sentence)).split()
        if len(words) >= 5:  # skips bare entries in a list of references
            pairs += [(sentence.strip(), url) for url in find_urls(sentence)]
    return list(dict.fromkeys(pairs))


def sample(rows: list[dict], size: int, seed: int = 1) -> list[dict]:
    return random.Random(seed).sample(rows, min(size, len(rows)))
