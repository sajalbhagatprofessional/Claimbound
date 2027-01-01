"""Command line for Claimbound: setup, doctor, ask and delete."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Mapping, Sequence
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from claimbound.budget import BudgetError, UnknownPrice
from claimbound.config import (
    ConfigError,
    Runtime,
    build_runtime,
    config_dir,
    config_path,
    keys_path,
    load_config,
    load_secrets,
    missing_keys,
)
from claimbound.engine.pipeline import run_quick
from claimbound.errors import ProviderError
from claimbound.providers.structured import StructuredError, complete_json
from claimbound.redaction import redact
from claimbound.results import build_result
from claimbound.search.base import SearchError
from claimbound.store.database import Store
from claimbound.store.paths import page_path
from claimbound.types import ModelRequest


def _safe(text: str, secrets: Mapping[str, str]) -> str:
    return redact(text, *secrets.values())


def _error_text(exc: BaseException, secrets: Mapping[str, str]) -> str:
    message = " ".join(str(exc).split()) or type(exc).__name__
    return _safe(message[:500], secrets)


def _usd_to_micros(amount: Any) -> int:
    if isinstance(amount, bool):
        raise ValueError("max_usd must be a number")
    try:
        value = Decimal(str(amount))
    except InvalidOperation:
        raise ValueError("max_usd must be a number") from None
    if not value.is_finite() or value < 0:
        raise ValueError("max_usd must be a non-negative number")
    return int((value * Decimal(1_000_000)).to_integral_value(rounding=ROUND_CEILING))


async def _run_and_close(runtime: Runtime, store: Store, run_id: str) -> None:
    try:
        await run_quick(store, run_id, runtime.services)
    finally:
        for client in runtime.clients:
            close = getattr(client, "aclose", None)
            if callable(close):
                try:
                    await close()
                except Exception:
                    pass


def _print_result(result: dict) -> None:
    print(f"Run {result['run_id']}: {result['status']} ({result['stop_reason'] or 'no reason'})")
    print(f"Question: {result['question']}")
    claims = result["claims"]
    if not claims:
        print("No claims found.")
    for claim in claims:
        print(f"\n[{claim['id']}] {claim['verdict']}: {claim['text']}")
        for evidence in claim["evidence"]:
            print(f'  {evidence["id"]} ({evidence["judgment"]}): "{evidence["quote"]}"')
            print(f"    {evidence['url']}")
    if result["gaps"]:
        print("\nGaps:")
        for gap in result["gaps"]:
            print(f"  {gap['kind']}: {gap['detail']}")
    receipt = result["receipt"]
    print(
        f"\nCost: ${receipt['cost_usd']:.6f} "
        f"({'exact' if receipt['cost_is_exact'] else 'upper bound'}), "
        f"searches: {receipt['searches']}, pages read: {receipt['pages_read']}, "
        f"pages blocked: {receipt['pages_blocked']}, "
        f"seconds: {receipt['seconds']:.1f}"
    )


def _ask(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    secrets: dict[str, str] = {}
    runtime: Runtime | None = None
    try:
        if args.depth != "quick":
            raise ConfigError("only --depth quick is available in this build")
        config = load_config(environ=env)
        secrets = load_secrets(config, environ=env)
        max_usd = args.max_usd if args.max_usd is not None else config.limits.max_usd
        max_seconds = (
            args.max_seconds if args.max_seconds is not None else config.limits.max_seconds
        )
        max_requests = (
            args.max_requests if args.max_requests is not None else config.limits.max_requests
        )
        if max_seconds <= 0:
            raise ConfigError("max_seconds must be greater than zero")
        limit_micros = _usd_to_micros(max_usd)
        runtime = build_runtime(config, secrets, environ=env)
        with Store(home=env.get("CLAIMBOUND_HOME") or None) as store:
            run_id = store.create_run(
                question=args.question,
                request={"context": None, "preferences": {"languages": ["en"]}},
                config=config.public_dict(),
                limit_micros=limit_micros,
                limit_seconds=max_seconds,
                limit_requests=max_requests,
            )
            asyncio.run(_run_and_close(runtime, store, run_id))
            result = build_result(store, run_id)
    except (ConfigError, ValueError, LookupError) as exc:
        print(f"error: {_error_text(exc, secrets)}", file=sys.stderr)
        return 2
    except (BudgetError, ProviderError, StructuredError, SearchError) as exc:
        print(f"error: {_error_text(exc, secrets)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("error: cancelled", file=sys.stderr)
        return 1
    except Exception as exc:  # keep keys out of unexpected error output too
        print(f"error: {_error_text(exc, secrets)}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_result(result)
    return 0 if result["status"] == "done" else 1


async def _close_runtime(runtime: Runtime) -> None:
    for client in runtime.clients:
        close = getattr(client, "aclose", None)
        if callable(close):
            try:
                await close()
            except Exception:
                pass


def _doctor(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    secrets: dict[str, str] = {}
    try:
        config = load_config(environ=env)
        secrets = load_secrets(config, environ=env)
    except ConfigError as exc:
        print(f"fail: {_error_text(exc, secrets)}")
        return 1

    failures = 0
    missing = missing_keys(config, secrets)
    for name in missing:
        print(f"fail: missing key {name} (set it in the environment or {keys_path(env)})")
        failures += 1
    for account in config.accounts.values():
        if account.key_env in secrets:
            print(f"ok: account {account.name} key {account.key_env} is present")
    if config.search.key_env:
        if config.search.key_env in secrets:
            print(f"ok: search {config.search.kind} key {config.search.key_env} is present")
    else:
        print(f"ok: search {config.search.kind} is configured at {config.search.url}")

    if failures and not args.offline:
        print("fail: fix missing keys before testing models and search")
        return 1
    if args.offline:
        return 0 if failures == 0 else 1

    runtime: Runtime | None = None
    try:
        runtime = build_runtime(config, secrets, environ=env)
    except ConfigError as exc:
        print(f"fail: {_error_text(exc, secrets)}")
        return 1

    async def probe() -> int:
        assert runtime is not None
        count = 0
        probe_schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["ok"],
            "properties": {"ok": {"type": "boolean"}},
        }
        seen: set[str] = set()
        for role_name in ("planner", "reader", "checker", "writer"):
            role = (
                getattr(runtime.services, role_name, None)
                if role_name != "writer"
                else runtime.writer
            )
            if role is None:
                continue
            key = f"{role.account}/{role.model_id}"
            if key in seen:
                continue
            seen.add(key)
            request = ModelRequest(
                system="You are checking a connection. Reply with JSON only.",
                user='Reply with {"ok": true}.',
                schema=probe_schema,
                max_output_tokens=min(64, role.max_output_tokens),
                timeout_seconds=min(30.0, role.timeout_seconds),
            )
            try:
                reply = await complete_json(role.provider, role.model_id, request)
            except (ProviderError, StructuredError, BudgetError, UnknownPrice) as exc:
                print(
                    f"fail: model {role.model_id} via {role.account}: {_error_text(exc, secrets)}"
                )
                count += 1
            else:
                print(
                    f"ok: model {role.model_id} via {role.account} responded "
                    f"({reply.reply.served_model}, {reply.method})"
                )
        try:
            hits = await runtime.services.search.search("Claimbound doctor check", 1, None)
        except Exception as exc:
            print(f"fail: search {config.search.kind}: {_error_text(exc, secrets)}")
            count += 1
        else:
            print(f"ok: search {config.search.kind} returned {len(hits)} result(s)")
        await _close_runtime(runtime)
        return 1 if count else 0

    try:
        return asyncio.run(probe())
    except Exception as exc:
        print(f"fail: {_error_text(exc, secrets)}")
        return 1


def _delete(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    with Store(home=env.get("CLAIMBOUND_HOME") or None) as store:
        row = store.connection.execute(
            "SELECT id FROM runs WHERE id = ?", (args.run_id,)
        ).fetchone()
        if row is None:
            print(f"error: run not found: {args.run_id}", file=sys.stderr)
            return 2
        shas = [
            source["text_sha256"]
            for source in store.connection.execute(
                "SELECT DISTINCT text_sha256 FROM sources "
                "WHERE run_id = ? AND text_sha256 IS NOT NULL",
                (args.run_id,),
            ).fetchall()
        ]
        with store.transaction() as db:
            db.execute("DELETE FROM runs WHERE id = ?", (args.run_id,))
        removed_pages = 0
        for digest in shas:
            still_used = store.connection.execute(
                "SELECT 1 FROM sources WHERE text_sha256 = ? LIMIT 1", (digest,)
            ).fetchone()
            if still_used is not None:
                continue
            try:
                target = page_path(store.home, digest)
            except ValueError:
                continue
            try:
                target.unlink()
            except FileNotFoundError:
                continue
            removed_pages += 1
        print(f"Deleted run {args.run_id}; removed {removed_pages} saved page(s).")
    return 0


def _ask_yes_no(prompt: str, default: bool) -> bool:
    suffix = " [Y/n] " if default else " [y/N] "
    answer = input(prompt + suffix).strip().lower()
    if not answer:
        return default
    return answer in ("y", "yes")


def _write_keys_file(target: Path, name: str, value: str) -> None:
    """Add or replace one key in keys.env with private permissions, without echoing it."""
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(target.parent, 0o700)
    lines: list[str] = []
    if target.exists():
        for raw in target.read_text(encoding="utf-8").splitlines():
            stripped = raw.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                existing = stripped.split("=", 1)[0].strip()
                if existing == name:
                    continue
            lines.append(raw)
    lines.append(f"{name}={value}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)


def _setup(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    target = config_path(env)
    if target.exists() and not args.force:
        if not _ask_yes_no(f"{target} exists. Overwrite?", False):
            print("Setup cancelled.")
            return 0
    folder = config_dir(env)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(folder, 0o700)
    print("Claimbound setup. Press Enter to keep the default in brackets.")

    fmt = input("Provider format (openai/anthropic) [openai]: ").strip().lower() or "openai"
    if fmt not in ("openai", "anthropic"):
        print("error: format must be openai or anthropic", file=sys.stderr)
        return 2
    default_url = "https://openrouter.ai/api/v1" if fmt == "openai" else "https://api.anthropic.com"
    default_key_env = "OPENROUTER_API_KEY" if fmt == "openai" else "ANTHROPIC_API_KEY"
    base_url = input(f"API base URL [{default_url}]: ").strip() or default_url
    key_env = input(f"Key variable name [{default_key_env}]: ").strip() or default_key_env
    model_id = input("Model ID (for example provider/model): ").strip()
    if not model_id:
        print("error: model ID is required", file=sys.stderr)
        return 2
    free = _ask_yes_no("Is this model free?", True)
    input_price = output_price = None
    if not free:
        raw_in = input("Input USD per million tokens: ").strip()
        raw_out = input("Output USD per million tokens: ").strip()
        try:
            input_price = float(raw_in)
            output_price = float(raw_out)
        except ValueError:
            print("error: prices must be numbers", file=sys.stderr)
            return 2
    raw_max = input("Max output tokens [4000]: ").strip() or "4000"
    try:
        max_output = int(raw_max)
    except ValueError:
        print("error: max_output_tokens must be a whole number", file=sys.stderr)
        return 2

    search_kind = (
        input("Search service (searxng/tavily/exa) [searxng]: ").strip().lower() or "searxng"
    )
    search_url = ""
    search_key_env = ""
    search_price = 0
    if search_kind == "searxng":
        search_url = (
            input("SearXNG URL [http://127.0.0.1:8890]: ").strip() or "http://127.0.0.1:8890"
        )
    elif search_kind in ("tavily", "exa"):
        default_search_key = "TAVILY_API_KEY" if search_kind == "tavily" else "EXA_API_KEY"
        search_key_env = (
            input(f"Search key variable name [{default_search_key}]: ").strip()
            or default_search_key
        )
        raw_price = input("Search price in micro-dollars per request (required): ").strip()
        try:
            search_price = int(raw_price)
        except ValueError:
            print("error: search price must be a whole number", file=sys.stderr)
            return 2
    else:
        print("error: search service must be searxng, tavily or exa", file=sys.stderr)
        return 2

    raw_usd = input("Default max USD per run [1.0]: ").strip() or "1.0"
    raw_seconds = input("Default max seconds per run [900]: ").strip() or "900"
    try:
        max_usd = float(raw_usd)
        max_seconds = int(raw_seconds)
    except ValueError:
        print("error: limits must be numbers", file=sys.stderr)
        return 2

    lines = [
        "[limits]",
        f"max_usd = {max_usd!r}",
        f"max_seconds = {max_seconds}",
        "",
        "[accounts.default]",
        f"format = {json.dumps(fmt)}",
        f"base_url = {json.dumps(base_url)}",
        f"key_env = {json.dumps(key_env)}",
        "",
        "[models.default-model]",
        'account = "default"',
        f"id = {json.dumps(model_id)}",
    ]
    if free:
        lines.append("free = true")
    else:
        lines.append(f"input_usd_per_million = {input_price!r}")
        lines.append(f"output_usd_per_million = {output_price!r}")
    lines.extend(
        [
            f"max_output_tokens = {max_output}",
            "",
            "[roles]",
            'planner = ["default-model"]',
            'reader = ["default-model"]',
            'checker = ["default-model"]',
            'writer = ["default-model"]',
            "",
            f"[search.{search_kind}]",
        ]
    )
    if search_kind == "searxng":
        lines.append(f"url = {json.dumps(search_url)}")
    else:
        lines.append(f"key_env = {json.dumps(search_key_env)}")
        lines.append(f"price_micros = {search_price}")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(target, 0o600)
    print(f"Wrote {target}")

    import getpass

    key = getpass.getpass(f"Paste {key_env} now (blank to skip): ").strip()
    if key:
        _write_keys_file(keys_path(env), key_env, key)
        print(f"Saved the key in {keys_path(env)} (mode 600).")
    if search_kind in ("tavily", "exa"):
        search_key = getpass.getpass(f"Paste {search_key_env} now (blank to skip): ").strip()
        if search_key:
            _write_keys_file(keys_path(env), search_key_env, search_key)
            print(f"Saved the search key in {keys_path(env)} (mode 600).")
    print("Run 'claimbound doctor' to test the settings.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claimbound", description="Evidence-first research.")
    sub = parser.add_subparsers(dest="command", required=True)

    setup = sub.add_parser("setup", help="choose providers, models, search and limits")
    setup.add_argument("--force", action="store_true", help="overwrite an existing config")
    setup.set_defaults(func=_setup)

    doctor = sub.add_parser("doctor", help="test settings, keys, models and search")
    doctor.add_argument("--offline", action="store_true", help="check settings and keys only")
    doctor.set_defaults(func=_doctor)

    ask = sub.add_parser("ask", help="run one quick research question")
    ask.add_argument("question")
    ask.add_argument("--depth", default="quick")
    ask.add_argument("--max-usd", type=float, default=None)
    ask.add_argument("--max-seconds", type=int, default=None)
    ask.add_argument("--max-requests", type=int, default=None)
    ask.add_argument("--json", action="store_true", dest="json")
    ask.set_defaults(func=_ask)

    delete = sub.add_parser("delete", help="delete a run and pages no other run uses")
    delete.add_argument("run_id")
    delete.set_defaults(func=_delete)
    return parser


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    return args.func(args, env)


__all__ = ["build_parser", "main"]
