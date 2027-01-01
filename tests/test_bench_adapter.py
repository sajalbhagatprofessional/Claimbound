from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path

from claimbound.budget import ModelPrice
from claimbound.config import Runtime
from claimbound.engine.pipeline import PipelineServices, RoleModel
from claimbound.store.database import Store
from claimbound.types import FetchedPage, ModelReply, SearchHit

ADAPTER_PATH = Path("bench/adapters/run_claimbound.py")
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

[accounts.test]
format = "openai"
base_url = "https://example.invalid/v1"
key_env = "TEST_API_KEY"

[models.test-model]
account = "test"
id = "provider/free-model"
free = true
max_output_tokens = 500

[roles]
planner = ["test-model"]
reader = ["test-model"]
checker = ["test-model"]
writer = ["test-model"]

[search.searxng]
url = "http://127.0.0.1:8890"
"""


def _load_adapter():
    spec = importlib.util.spec_from_file_location("run_claimbound_adapter", ADAPTER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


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


def _setup(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(CONFIG_TOML, encoding="utf-8")
    (config_dir / "keys.env").write_text("TEST_API_KEY=test-secret\n", encoding="utf-8")
    os.chmod(config_dir / "keys.env", 0o600)
    return {
        "CLAIMBOUND_CONFIG_DIR": str(config_dir),
        "CLAIMBOUND_HOME": str(tmp_path / "home"),
    }


def _install_fake_runtime(monkeypatch, module):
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
            {"report": "Compaction is needed [E1]."},
            {
                "judgments": [
                    {"number": 1, "reason": "The quote states it.", "judgment": "supports"}
                ]
            },
        ]
    )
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
    calls = []

    def fake_build(config, secrets, *, environ=None, **kwargs):
        calls.append({"secrets": dict(secrets), "environ": dict(environ or {})})
        return Runtime(services=services, writer=role, clients=[])

    monkeypatch.setattr(module, "build_runtime", fake_build)
    return provider, calls


def test_adapter_follows_the_contract_and_writes_only_a_report(tmp_path, monkeypatch):
    module = _load_adapter()
    env = _setup(tmp_path)
    provider, calls = _install_fake_runtime(monkeypatch, module)
    request_path = tmp_path / "request.json"
    result_path = tmp_path / "result.json"
    request_path.write_text(
        json.dumps({"question": QUESTION, "model": "provider/free-model", "max_seconds": 30}),
        encoding="utf-8",
    )
    code = module.main([str(request_path), str(result_path)], environ=env)
    assert code == 0
    assert calls and calls[0]["secrets"] == {"TEST_API_KEY": "test-secret"}
    written = json.loads(result_path.read_text(encoding="utf-8"))
    assert list(written) == ["report"]
    assert "Compaction is needed" in written["report"]
    assert "https://example.org/upkeep" in written["report"]
    assert "test-secret" not in written["report"]

    # The question and time limit came from the request file.
    with Store(home=env["CLAIMBOUND_HOME"]) as store:
        run = store.connection.execute("SELECT question, limit_seconds FROM runs").fetchone()
        assert run["question"] == QUESTION
        assert run["limit_seconds"] == 30
    assert len(provider.requests) == 5


def test_adapter_refuses_a_model_that_does_not_match_the_config(tmp_path, monkeypatch):
    module = _load_adapter()
    env = _setup(tmp_path)
    _install_fake_runtime(monkeypatch, module)
    request_path = tmp_path / "request.json"
    result_path = tmp_path / "result.json"
    request_path.write_text(
        json.dumps({"question": QUESTION, "model": "other/model", "max_seconds": 30}),
        encoding="utf-8",
    )
    code = module.main([str(request_path), str(result_path)], environ=env)
    assert code == 1
    assert not result_path.exists()


def test_adapter_usage_error_without_two_paths():
    module = _load_adapter()
    assert module.main([]) == 2
