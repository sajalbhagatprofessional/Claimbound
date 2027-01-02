"""A small client for any OpenAI-format chat API, with quotas and saved replies."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx


class QuotaReached(RuntimeError):
    """The daily request limit is used up. Run the same command again later to continue."""


class ModelError(RuntimeError):
    """The provider refused the request or sent something unusable."""


def write_json(path: Path, value: object) -> None:
    """Replace a file in one step, so an interrupted run never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(partial, path)


class ChatModel:
    def __init__(
        self,
        model: str,
        base_url: str,
        api_key: str,
        state_dir: Path,
        *,
        per_minute: int = 20,
        per_day: int | None = None,
        attempts: int = 5,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.state_dir = state_dir
        self.per_day = per_day
        self.attempts = attempts
        self._gap = 60 / per_minute
        self._next = 0.0
        self._sleep = sleep
        self._clock = clock
        self._http = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=180,
            transport=transport,
            trust_env=False,
        )

    def _count_request(self) -> None:
        """Record a request before sending it, since failed requests can use quota too."""
        provider = hashlib.sha256(self.base_url.encode()).hexdigest()[:12]
        path = self.state_dir / "usage" / f"{provider}-{datetime.now(UTC):%Y-%m-%d}.json"
        used = json.loads(path.read_text())["requests"] if path.exists() else 0
        if self.per_day is not None and used >= self.per_day:
            raise QuotaReached(f"{used} requests already sent to {self.base_url} today (UTC)")
        write_json(path, {"base_url": self.base_url, "requests": used + 1})

    def ask(
        self,
        system: str,
        user: str,
        *,
        repeat: int = 0,
        usable: Callable[[str], bool] = lambda reply: True,
    ) -> str:
        """Return the reply, reusing a saved one. `repeat` asks the same thing independently.

        A reply that isn't `usable` is returned but not saved, so a later run asks again.
        """
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        key = hashlib.sha256(
            json.dumps([self.base_url, body, repeat], sort_keys=True).encode()
        ).hexdigest()
        saved = self.state_dir / "replies" / key[:2] / f"{key}.json"
        if saved.exists():
            return json.loads(saved.read_text(encoding="utf-8"))["reply"]
        reply = self._send(body)
        if usable(reply):
            write_json(saved, {"model": self.model, "repeat": repeat, "reply": reply})
        return reply

    def _send(self, body: dict) -> str:
        problem = ""
        for attempt in range(self.attempts):
            self._sleep(max(0.0, self._next - self._clock()))
            self._next = self._clock() + self._gap
            self._count_request()
            delay = min(60.0, 2.0**attempt)
            try:
                response = self._http.post(f"{self.base_url}/chat/completions", json=body)
            except httpx.TransportError as error:
                problem = repr(error)
            else:
                if response.status_code == 200:
                    try:
                        reply = response.json()["choices"][0]["message"]["content"]
                    except (ValueError, KeyError, IndexError, TypeError):
                        reply = None
                    if isinstance(reply, str) and reply.strip():
                        return reply
                    # Some providers report a failure inside a successful response.
                    problem = f"no usable reply: {response.text[:300]}"
                else:
                    problem = f"HTTP {response.status_code}: {response.text[:300]}"
                    if response.status_code not in (408, 409, 429) and response.status_code < 500:
                        break
                    retry_after = response.headers.get("retry-after", "")
                    if retry_after.isdigit():
                        delay = min(300.0, float(retry_after))
            if attempt + 1 < self.attempts:
                self._sleep(delay)
        raise ModelError(f"{self.model}: {problem}")
