from __future__ import annotations

import asyncio
import json
import os
import stat

import pytest

from claimbound import cli
from claimbound.budget import ModelPrice
from claimbound.config import (
    ConfigError,
    Runtime,
    build_runtime,
    load_config,
    load_secrets,
    parse_config,
    parse_keys_env,
)
from claimbound.engine.pipeline import PipelineServices, RoleModel
from claimbound.store.database import Store
from claimbound.store.pages import write_page_text
from claimbound.types import FetchedPage, ModelReply, SearchHit

SECRET = "supersecretvalue123"
QUESTION = "What maintenance do Apache Iceberg tables need?"
PAGE_TEXT = (
    "Upkeep guide\n\n"
    "Apache Iceberg tables need regular compaction to stay fast and small. "
    "Small files slow down planning, so teams compact them into larger files each day. "
    "Regular maintenance keeps queries predictable and metadata small for growing tables.\n"
)
QUOTE = "Apache Iceberg tables need regular compaction to stay fast and small."

CONFIG_TOML = """
[limits]
max_usd = 0.5
max_seconds = 120
max_requests = 10

[accounts.test]
format = "openai"
base_url = "https://example.invalid/v1"
key_env = "TEST_API_KEY"

[models.free-test]
account = "test"
id = "provider/free-model"
free = true
max_output_tokens = 500

[roles]
planner = ["free-test"]
reader = ["free-test"]
checker = ["free-test"]
writer = ["free-test"]

[search.searxng]
url = "http://127.0.0.1:8890"
"""


def _env(tmp_path, config_text: str = CONFIG_TOML, keys_text: str = f"TEST_API_KEY={SECRET}\n"):
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(config_text, encoding="utf-8")
    if keys_text is not None:
        (config_dir / "keys.env").write_text(keys_text, encoding="utf-8")
        os.chmod(config_dir / "keys.env", 0o600)
    home = tmp_path / "home"
    return {
        "CLAIMBOUND_CONFIG_DIR": str(config_dir),
        "CLAIMBOUND_HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
    }


def test_load_config_and_secrets_without_putting_keys_in_config():
    config = parse_config(
        {
            "accounts": {"test": {"format": "openai", "key_env": "TEST_API_KEY"}},
            "models": {
                "m": {
                    "account": "test",
                    "id": "provider/model",
                    "free": True,
                    "max_output_tokens": 100,
                }
            },
            "roles": {"planner": ["m"], "reader": ["m"], "checker": ["m"]},
            "search": {"searxng": {"url": "http://127.0.0.1:8890"}},
            "limits": {"max_usd": 0, "max_seconds": 10, "max_requests": 3},
        }
    )
    assert config.limits.max_usd == 0.0
    assert config.limits.max_requests == 3
    assert config.models["m"].price.free is True
    assert config.roles["planner"] == ["m"]
    assert "TEST_API_KEY" in config.public_dict()["accounts"]["test"]["key_env"]


def test_keys_come_from_environment_then_keys_env_file(tmp_path):
    env = _env(tmp_path)
    config = load_config(environ=env)
    secrets = load_secrets(config, environ=env)
    assert secrets == {"TEST_API_KEY": SECRET}
    assert SECRET not in repr(config)
    assert SECRET not in json.dumps(config.public_dict())

    override = dict(env, TEST_API_KEY="from-env")
    assert load_secrets(config, environ=override) == {"TEST_API_KEY": "from-env"}


def test_parse_keys_env_accepts_comments_export_and_quotes():
    parsed = parse_keys_env(
        "# comment\nOTHER=one\n\nTEST_KEY=\"two words\"\nexport THIRD='three'\n"
    )
    assert parsed == {"OTHER": "one", "TEST_KEY": "two words", "THIRD": "three"}
    with pytest.raises(ConfigError):
        parse_keys_env("NOT A KEY VALUE")
    with pytest.raises(ConfigError):
        parse_keys_env("1BAD=value")


@pytest.mark.parametrize(
    "config",
    [
        {
            "accounts": {"a": {"format": "openai", "key_env": "K"}},
            "models": {"m": {"account": "a", "id": "x", "max_output_tokens": 100}},
            "roles": {"planner": ["m"], "reader": ["m"], "checker": ["m"]},
            "search": {"searxng": {"url": "http://127.0.0.1:8890"}},
        },
        {
            "accounts": {"a": {"format": "bad", "key_env": "K"}},
            "models": {"m": {"account": "a", "id": "x", "free": True, "max_output_tokens": 100}},
            "roles": {"planner": ["m"], "reader": ["m"], "checker": ["m"]},
            "search": {"searxng": {"url": "http://127.0.0.1:8890"}},
        },
        {
            "accounts": {"a": {"format": "openai", "key_env": "K"}},
            "models": {"m": {"account": "a", "id": "x", "free": True, "max_output_tokens": 100}},
            "roles": {"planner": ["m"], "reader": ["m"], "checker": ["m"]},
            "search": {"tavily": {"key_env": "T"}},
        },
        {
            "accounts": {"a": {"format": "openai", "key_env": "K"}},
            "models": {"m": {"account": "a", "id": "x", "free": True, "max_output_tokens": 100}},
            "roles": {"planner": ["missing"], "reader": ["m"], "checker": ["m"]},
            "search": {"searxng": {"url": "http://127.0.0.1:8890"}},
        },
    ],
)
def test_bad_config_is_refused(config):
    with pytest.raises(ConfigError):
        parse_config(config)


def test_build_runtime_builds_roles_search_and_fetcher_without_exposing_keys(tmp_path):
    env = _env(tmp_path)
    config = load_config(environ=env)
    secrets = load_secrets(config, environ=env)
    runtime = build_runtime(config, secrets, environ=env)
    try:
        assert runtime.services.planner.model_id == "provider/free-model"
        assert runtime.services.reader.account == "test"
        assert runtime.services.search.service_name == "SearXNG"
        assert runtime.writer is not None
        assert len(runtime.clients) == 3
    finally:
        asyncio.run(cli._close_runtime(runtime))


def test_runtime_ignores_proxy_environment(tmp_path, monkeypatch):
    # A malformed proxy variable in the environment must not crash startup,
    # and provider/search traffic must not be routed through an env proxy:
    # keys go only to the chosen provider and a local SearXNG stays local.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.setenv(name, "http://[::1")
        monkeypatch.setenv(name.lower(), "http://[::1")
    env = _env(tmp_path)
    config = load_config(environ=env)
    secrets = load_secrets(config, environ=env)
    runtime = build_runtime(config, secrets, environ=env)
    try:
        assert runtime.services.planner.model_id == "provider/free-model"
        assert runtime.services.search.service_name == "SearXNG"
    finally:
        asyncio.run(cli._close_runtime(runtime))


def test_write_keys_file_updates_one_key_with_private_permissions(tmp_path):
    target = tmp_path / "keys.env"
    cli._write_keys_file(target, "FIRST_KEY", "one")
    cli._write_keys_file(target, "SECOND_KEY", "two")
    cli._write_keys_file(target, "FIRST_KEY", "one-changed")
    text = target.read_text(encoding="utf-8")
    assert text.count("FIRST_KEY=") == 1
    assert "FIRST_KEY=one-changed" in text
    assert "SECOND_KEY=two" in text
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


class ScriptedProvider:
    def __init__(self, replies):
        self.replies = [json.dumps(reply) for reply in replies]
        self.requests = []

    async def complete(self, model, request):
        self.requests.append(request)
        return ModelReply(
            text=self.replies.pop(0),
            input_tokens=10,
            output_tokens=5,
            cost_micros=None,
            served_model="provider/free-model",
        )


class FakeSearch:
    service_name = "fake-search"
    price_micros = 2500

    async def search(self, query, limit, language):
        return [SearchHit("https://example.org/upkeep", "Upkeep guide", "", None)]


class FakeFetcher:
    async def fetch(self, url, timeout_seconds):
        return FetchedPage("ok", url, 200, "text/plain; charset=utf-8", PAGE_TEXT.encode(), None)


def _fake_runtime(monkeypatch, captured: dict):
    provider = ScriptedProvider(
        [
            {
                "kind": "lookup",
                "depth": "quick",
                "subquestions": [
                    {
                        "text": QUESTION,
                        "importance": 3,
                        "queries": ["iceberg table maintenance"],
                    }
                ],
            },
            {"claims": [{"claim": QUOTE, "quote": QUOTE, "item": None}]},
            {
                "judgments": [
                    {"number": 1, "reason": "The quote states it.", "judgment": "supports"}
                ]
            },
        ]
    )

    def fake_build(config, secrets, *, environ=None, **kwargs):
        captured.update(secrets)
        role = RoleModel(
            provider=provider,
            model_id="provider/free-model",
            price=ModelPrice(free=True),
            max_output_tokens=500,
            timeout_seconds=5.0,
            account="test",
        )
        services = PipelineServices(
            planner=role,
            reader=role,
            checker=role,
            search=FakeSearch(),
            fetcher=FakeFetcher(),
            today="2027-01-01",
        )
        return Runtime(services=services, writer=None, clients=[])

    monkeypatch.setattr(cli, "build_runtime", fake_build)
    return provider


def test_ask_cli_keeps_keys_out_of_database_output_and_logs(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path)
    captured: dict = {}
    _fake_runtime(monkeypatch, captured)
    code = cli.main(["ask", QUESTION, "--json"], environ=env)
    output = capsys.readouterr()
    assert code == 0
    assert captured == {"TEST_API_KEY": SECRET}
    result = json.loads(output.out)
    assert result["status"] == "done"
    assert result["claims"][0]["verdict"] == "supported"
    assert result["claims"][0]["evidence"][0]["quote"] == QUOTE
    assert SECRET not in output.out
    assert SECRET not in output.err

    home = tmp_path / "home"
    blobs = [output.out.encode(), output.err.encode()]
    for path in [home / "claimbound.db", home / "claimbound.db-wal"]:
        if path.exists():
            blobs.append(path.read_bytes())
    for page in (home / "pages").glob("*.txt"):
        blobs.append(page.read_bytes())
    config_text = (tmp_path / "config" / "config.toml").read_bytes()
    for blob in blobs:
        assert SECRET.encode() not in blob
    assert SECRET.encode() not in config_text


def test_ask_cli_redacts_keys_from_unexpected_errors(tmp_path, monkeypatch, capsys):
    env = _env(tmp_path)

    def failing_build(config, secrets, *, environ=None, **kwargs):
        raise ConfigError(f"provider failed with key {secrets['TEST_API_KEY']}")

    monkeypatch.setattr(cli, "build_runtime", failing_build)
    code = cli.main(["ask", QUESTION], environ=env)
    output = capsys.readouterr()
    assert code == 2
    assert SECRET not in output.err
    assert SECRET not in output.out
    assert "[redacted]" in output.err


def test_doctor_offline_checks_keys_without_printing_them(tmp_path, capsys):
    env = _env(tmp_path)
    code = cli.main(["doctor", "--offline"], environ=env)
    output = capsys.readouterr()
    assert code == 0
    assert "TEST_API_KEY" in output.out
    assert SECRET not in output.out
    assert SECRET not in output.err

    no_keys = _env(tmp_path / "second", keys_text="# no keys\n")
    code = cli.main(["doctor", "--offline"], environ=no_keys)
    output = capsys.readouterr()
    assert code == 1
    assert "missing key TEST_API_KEY" in output.out
    assert SECRET not in output.out


def test_delete_removes_run_and_only_unused_pages(tmp_path, capsys):
    env = _env(tmp_path)
    home = tmp_path / "home"
    with Store(home=home) as store:
        digest = write_page_text(store.home, PAGE_TEXT)
        page_file = store.home / "pages" / f"{digest}.txt"
        assert page_file.exists()
        run_one = store.create_run(
            question="one", request={}, config={}, limit_micros=0, limit_seconds=10
        )
        run_two = store.create_run(
            question="two", request={}, config={}, limit_micros=0, limit_seconds=10
        )
        with store.transaction() as db:
            db.execute(
                "INSERT INTO subquestions (run_id, text, importance, added_in_round) "
                "VALUES (?, 'q', 1, 0)",
                (run_one,),
            )
            for run_id in (run_one, run_two):
                db.execute(
                    "INSERT INTO sources (run_id, url, status, fetched_at, text_sha256, site) "
                    "VALUES (?, ?, 'ok', '2027-01-01T00:00:00Z', ?, 'example.org')",
                    (run_id, f"https://example.org/{run_id}", digest),
                )
    assert cli.main(["delete", run_one], environ=env) == 0
    assert page_file.exists()
    assert cli.main(["delete", run_two], environ=env) == 0
    assert not page_file.exists()
    assert cli.main(["delete", "run_missing"], environ=env) == 2
    capsys.readouterr()
