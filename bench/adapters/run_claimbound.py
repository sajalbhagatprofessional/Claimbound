"""Run Claimbound on one question: run_claimbound.py request.json result.json

Reads ``question``, ``model`` and ``max_seconds`` from the request file and writes
``{"report": "..."}`` to the result file, as the bench adapter contract requires.
Run it from the repository with ``uv run python bench/adapters/run_claimbound.py``.
The Claimbound settings must use the same model as the request.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Mapping, Sequence
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from claimbound.config import (
    Config,
    ConfigError,
    Runtime,
    build_runtime,
    load_config,
    load_secrets,
)
from claimbound.engine.pipeline import run_quick
from claimbound.redaction import redact
from claimbound.report import write_report
from claimbound.store.database import Store


def _usd_to_micros(amount: Any) -> int:
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise ValueError("max_usd must be a number") from None
    if not value.is_finite() or value < 0:
        raise ValueError("max_usd must be a non-negative number")
    return int((value * Decimal(1_000_000)).to_integral_value(rounding=ROUND_CEILING))


def _models_used(config: Config) -> set[str]:
    used: set[str] = set()
    for role in ("planner", "reader", "checker", "writer"):
        for name in config.roles.get(role, []):
            used.add(config.models[name].model_id)
    return used


async def _close(runtime: Runtime) -> None:
    for client in runtime.clients:
        close = getattr(client, "aclose", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass


async def _run_question(
    config: Config,
    secrets: Mapping[str, str],
    env: Mapping[str, str],
    *,
    question: str,
    max_seconds: float,
) -> str:
    runtime = build_runtime(config, secrets, environ=env)
    try:
        with Store(home=env.get("CLAIMBOUND_HOME") or None) as store:
            run_id = store.create_run(
                question=question,
                request={"context": None, "preferences": {"languages": ["en"]}},
                config=config.public_dict(),
                limit_micros=_usd_to_micros(config.limits.max_usd),
                limit_seconds=max(1, int(round(max_seconds))),
                limit_requests=config.limits.max_requests,
            )
            await run_quick(store, run_id, runtime.services)
            row = store.connection.execute(
                "SELECT status, stop_reason FROM runs WHERE id = ?", (run_id,)
            ).fetchone()
            if row["status"] != "done":
                raise RuntimeError(f"Claimbound run {row['status']}: {row['stop_reason']}")
            if runtime.writer is None:
                raise ConfigError("roles.writer must name a model to write a report")
            written = await write_report(
                store,
                run_id,
                writer=runtime.writer,
                checker=runtime.services.checker,
            )
            return written["report"]
    finally:
        await _close(runtime)


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: run_claimbound.py request.json result.json", file=sys.stderr)
        return 2
    request_path, result_path = Path(args[0]), Path(args[1])
    env = os.environ if environ is None else environ
    secrets: Mapping[str, str] = {}
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
        question = str(request["question"]).strip()
        model = str(request["model"]).strip()
        max_seconds = float(request["max_seconds"])
        if not question or not model or max_seconds <= 0:
            raise ValueError("request needs a question, model and positive max_seconds")
        config = load_config(environ=env)
        secrets = load_secrets(config, environ=env)
        used = _models_used(config)
        if model not in used:
            raise ConfigError(
                f"configured model(s) {sorted(used)} do not include request model {model!r}; "
                "set up Claimbound with the same model for a fair comparison"
            )
        report = asyncio.run(
            _run_question(
                config,
                secrets,
                env,
                question=question,
                max_seconds=max_seconds,
            )
        )
    except (KeyError, ValueError, OSError, ConfigError, RuntimeError) as exc:
        message = redact(str(exc), *secrets.values())
        print(f"claimbound adapter: {message}", file=sys.stderr)
        return 1
    except Exception as exc:  # keep keys out of unexpected error text too
        message = redact(str(exc), *secrets.values())
        print(f"claimbound adapter: {message}", file=sys.stderr)
        return 1
    result_path.write_text(json.dumps({"report": report}, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
