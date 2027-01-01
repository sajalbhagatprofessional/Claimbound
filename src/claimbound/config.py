"""Read config.toml and keys from environment variables or the private keys file."""

from __future__ import annotations

import math
import os
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from claimbound.budget import ModelPrice
from claimbound.engine.pipeline import PipelineServices, RoleModel
from claimbound.fetch.http import HttpFetcher
from claimbound.providers.anthropic import AnthropicProvider
from claimbound.providers.openai_format import OpenAIFormatProvider
from claimbound.search.exa import ExaSearch
from claimbound.search.searxng import SearxngSearch
from claimbound.search.tavily import TavilySearch

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
DEFAULT_OPENAI_URL = "https://api.openai.com/v1"
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com"


class ConfigError(Exception):
    """Settings or keys are missing or not valid."""


@dataclass(frozen=True)
class AccountConfig:
    name: str
    format: str
    base_url: str | None
    key_env: str
    max_tokens_field: str | None = None
    auth_style: str | None = None


@dataclass(frozen=True)
class ModelConfig:
    name: str
    account: str
    model_id: str
    price: ModelPrice
    max_output_tokens: int
    context_tokens: int | None = None


@dataclass(frozen=True)
class SearchConfig:
    kind: str
    url: str | None = None
    key_env: str | None = None
    price_micros: int = 0
    base_url: str | None = None


@dataclass(frozen=True)
class LimitsConfig:
    max_usd: float = 1.0
    max_seconds: int = 900
    max_requests: int | None = None


@dataclass(frozen=True)
class Config:
    accounts: dict[str, AccountConfig]
    models: dict[str, ModelConfig]
    roles: dict[str, list[str]]
    search: SearchConfig
    limits: LimitsConfig

    def public_dict(self) -> dict:
        """Return settings safe to save in the database; never include key values."""
        accounts = {
            name: {
                "format": account.format,
                "base_url": account.base_url,
                "key_env": account.key_env,
            }
            for name, account in self.accounts.items()
        }
        models = {
            name: {
                "account": model.account,
                "id": model.model_id,
                "free": model.price.free,
                "input_usd_per_million": (
                    str(model.price.input_usd_per_million)
                    if model.price.input_usd_per_million is not None
                    else None
                ),
                "output_usd_per_million": (
                    str(model.price.output_usd_per_million)
                    if model.price.output_usd_per_million is not None
                    else None
                ),
                "max_output_tokens": model.max_output_tokens,
                "context_tokens": model.context_tokens,
            }
            for name, model in self.models.items()
        }
        search: dict[str, Any] = {"kind": self.search.kind}
        if self.search.url is not None:
            search["url"] = self.search.url
        if self.search.key_env is not None:
            search["key_env"] = self.search.key_env
        if self.search.base_url is not None:
            search["base_url"] = self.search.base_url
        search["price_micros"] = self.search.price_micros
        return {
            "limits": {
                "max_usd": self.limits.max_usd,
                "max_seconds": self.limits.max_seconds,
                "max_requests": self.limits.max_requests,
            },
            "accounts": accounts,
            "models": models,
            "roles": {role: list(names) for role, names in self.roles.items()},
            "search": search,
        }


@dataclass
class Runtime:
    """Built clients and roles for one command."""

    services: PipelineServices
    writer: RoleModel | None
    clients: list[Any]


def config_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    override = env.get("CLAIMBOUND_CONFIG_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    xdg = env.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg).expanduser() / "claimbound"
    return Path.home() / ".config" / "claimbound"


def config_path(environ: Mapping[str, str] | None = None) -> Path:
    return config_dir(environ) / "config.toml"


def keys_path(environ: Mapping[str, str] | None = None) -> Path:
    return config_dir(environ) / "keys.env"


def _require_table(value: Any, name: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a TOML table")
    return value


def _require_env_name(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where} needs a key_env variable name")
    name = value.strip()
    if not _ENV_NAME.fullmatch(name):
        raise ConfigError(f"{where} has an invalid key_env name")
    return name


def _require_text(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where} must not be empty")
    return value.strip()


def _require_int(
    value: Any, where: str, *, minimum: int = 0, allow_none: bool = False
) -> int | None:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{where} must be a whole number >= {minimum}")
    return value


def _parse_accounts(raw: Any) -> dict[str, AccountConfig]:
    table = _require_table(raw, "accounts")
    if not table:
        raise ConfigError("accounts must not be empty")
    accounts: dict[str, AccountConfig] = {}
    for name, value in table.items():
        item = _require_table(value, f"accounts.{name}")
        fmt = item.get("format")
        if fmt not in ("openai", "anthropic"):
            raise ConfigError(f"accounts.{name}.format must be 'openai' or 'anthropic'")
        key_env = _require_env_name(item.get("key_env"), f"accounts.{name}")
        base_url = item.get("base_url")
        if base_url is not None:
            base_url = _require_text(base_url, f"accounts.{name}.base_url")
        max_tokens_field = item.get("max_tokens_field")
        if max_tokens_field is not None and max_tokens_field not in (
            "max_completion_tokens",
            "max_tokens",
        ):
            raise ConfigError(
                f"accounts.{name}.max_tokens_field must be 'max_completion_tokens' or 'max_tokens'"
            )
        auth_style = item.get("auth_style")
        if auth_style is not None and auth_style not in ("bearer", "x-api-key"):
            raise ConfigError(f"accounts.{name}.auth_style must be 'bearer' or 'x-api-key'")
        accounts[name] = AccountConfig(
            name=name,
            format=fmt,
            base_url=base_url,
            key_env=key_env,
            max_tokens_field=max_tokens_field,
            auth_style=auth_style,
        )
    return accounts


def _parse_models(raw: Any, accounts: dict[str, AccountConfig]) -> dict[str, ModelConfig]:
    table = _require_table(raw, "models")
    if not table:
        raise ConfigError("models must not be empty")
    models: dict[str, ModelConfig] = {}
    for name, value in table.items():
        item = _require_table(value, f"models.{name}")
        account = item.get("account")
        if not isinstance(account, str) or account not in accounts:
            raise ConfigError(f"models.{name}.account must name an entry under [accounts]")
        model_id = _require_text(item.get("id"), f"models.{name}.id")
        free = item.get("free", False)
        if not isinstance(free, bool):
            raise ConfigError(f"models.{name}.free must be true or false")
        if free:
            price = ModelPrice(free=True)
        else:
            input_price = item.get("input_usd_per_million")
            output_price = item.get("output_usd_per_million")
            if input_price is None or output_price is None:
                raise ConfigError(
                    f"models.{name} needs input_usd_per_million and output_usd_per_million "
                    "or free = true"
                )
            try:
                price = ModelPrice(
                    input_usd_per_million=input_price,
                    output_usd_per_million=output_price,
                )
            except ValueError as exc:
                raise ConfigError(f"models.{name} has an invalid price: {exc}") from None
        max_output = _require_int(
            item.get("max_output_tokens"), f"models.{name}.max_output_tokens", minimum=1
        )
        context_tokens = item.get("context_tokens")
        if context_tokens is not None:
            context_tokens = _require_int(
                context_tokens, f"models.{name}.context_tokens", minimum=1
            )
        models[name] = ModelConfig(
            name=name,
            account=account,
            model_id=model_id,
            price=price,
            max_output_tokens=max_output,  # type: ignore[arg-type]
            context_tokens=context_tokens,
        )
    return models


def _parse_roles(raw: Any, models: dict[str, ModelConfig]) -> dict[str, list[str]]:
    table = _require_table(raw, "roles")
    known_roles = ("planner", "reader", "checker", "writer")
    unknown = [name for name in table if name not in known_roles]
    if unknown:
        raise ConfigError(f"unknown role: {unknown[0]}")
    roles: dict[str, list[str]] = {}
    for role in known_roles:
        if role not in table:
            if role in ("planner", "reader", "checker"):
                raise ConfigError(f"roles.{role} must list at least one model")
            continue
        names = table[role]
        if not isinstance(names, list) or not names:
            raise ConfigError(f"roles.{role} must be a non-empty list of model names")
        for name in names:
            if not isinstance(name, str) or name not in models:
                raise ConfigError(f"roles.{role} names an unknown model: {name!r}")
        roles[role] = list(names)
    return roles


def _parse_search(raw: Any) -> SearchConfig:
    table = _require_table(raw, "search")
    known = [kind for kind in ("searxng", "tavily", "exa") if kind in table]
    if len(known) != 1:
        raise ConfigError(
            "configure exactly one search service under [search.searxng], "
            "[search.tavily] or [search.exa]"
        )
    kind = known[0]
    item = _require_table(table[kind], f"search.{kind}")
    if kind == "searxng":
        url = _require_text(item.get("url"), "search.searxng.url")
        price_micros = _require_int(item.get("price_micros", 0), "search.searxng.price_micros")
        return SearchConfig(kind=kind, url=url, price_micros=price_micros)
    default_key = "TAVILY_API_KEY" if kind == "tavily" else "EXA_API_KEY"
    key_env = _require_env_name(item.get("key_env", default_key), f"search.{kind}")
    if item.get("price_micros") is None:
        raise ConfigError(
            f"search.{kind}.price_micros is required; an unknown search price is not free"
        )
    price_micros = _require_int(item["price_micros"], f"search.{kind}.price_micros")
    base_url = item.get("base_url")
    if base_url is not None:
        base_url = _require_text(base_url, f"search.{kind}.base_url")
    return SearchConfig(
        kind=kind,
        key_env=key_env,
        price_micros=price_micros,
        base_url=base_url,
    )


def _parse_limits(raw: Any) -> LimitsConfig:
    if raw is None:
        return LimitsConfig()
    table = _require_table(raw, "limits")
    max_usd = table.get("max_usd", 1.0)
    if (
        isinstance(max_usd, bool)
        or not isinstance(max_usd, (int, float))
        or not math.isfinite(max_usd)
        or max_usd < 0
    ):
        raise ConfigError("limits.max_usd must be a non-negative number")
    max_seconds = _require_int(table.get("max_seconds", 900), "limits.max_seconds", minimum=1)
    max_requests = table.get("max_requests")
    if max_requests is not None:
        max_requests = _require_int(max_requests, "limits.max_requests")
    return LimitsConfig(
        max_usd=float(max_usd),
        max_seconds=max_seconds,  # type: ignore[arg-type]
        max_requests=max_requests,
    )


def parse_config(data: dict) -> Config:
    """Validate decoded TOML settings and return a Config."""
    if not isinstance(data, dict):
        raise ConfigError("config must be a TOML document")
    accounts = _parse_accounts(data.get("accounts"))
    models = _parse_models(data.get("models"), accounts)
    roles = _parse_roles(data.get("roles"), models)
    search = _parse_search(data.get("search"))
    limits = _parse_limits(data.get("limits"))
    return Config(accounts=accounts, models=models, roles=roles, search=search, limits=limits)


def load_config(
    path: Path | str | None = None, *, environ: Mapping[str, str] | None = None
) -> Config:
    target = Path(path) if path is not None else config_path(environ)
    if not target.exists():
        raise ConfigError(f"config file not found: {target}; run 'claimbound setup'")
    try:
        data = tomllib.loads(target.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"could not read config file {target}: {exc}") from None
    return parse_config(data)


def parse_keys_env(text: str) -> dict[str, str]:
    """Parse NAME=VALUE lines without ever logging their values."""
    keys: dict[str, str] = {}
    for line_number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ConfigError(f"keys.env line {line_number} is not NAME=VALUE")
        name, value = line.split("=", 1)
        name = name.strip()
        value = value.strip()
        if not _ENV_NAME.fullmatch(name):
            raise ConfigError(f"keys.env line {line_number} has an invalid variable name")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if value:
            keys[name] = value
    return keys


def required_key_names(config: Config) -> set[str]:
    names = {account.key_env for account in config.accounts.values()}
    if config.search.key_env:
        names.add(config.search.key_env)
    return names


def load_secrets(
    config: Config,
    *,
    environ: Mapping[str, str] | None = None,
    path: Path | str | None = None,
) -> dict[str, str]:
    """Resolve required key values from the environment, then keys.env."""
    env = os.environ if environ is None else environ
    target = Path(path) if path is not None else keys_path(environ)
    file_values: dict[str, str] = {}
    if target.exists():
        try:
            file_values = parse_keys_env(target.read_text(encoding="utf-8"))
        except OSError as exc:
            raise ConfigError(f"could not read keys file {target}: {exc}") from None
    secrets: dict[str, str] = {}
    for name in required_key_names(config):
        value = env.get(name) or file_values.get(name)
        if value:
            secrets[name] = value
    return secrets


def missing_keys(config: Config, secrets: Mapping[str, str]) -> list[str]:
    return sorted(name for name in required_key_names(config) if not secrets.get(name))


def _provider_for(
    account: AccountConfig, secrets: Mapping[str, str], environ: Mapping[str, str] | None
) -> Any:
    secret = secrets.get(account.key_env)
    if not secret:
        raise ConfigError(
            f"missing key for account {account.name!r}: set environment variable "
            f"{account.key_env} or add {account.key_env}=... to {keys_path(environ)}"
        )
    if account.format == "openai":
        return OpenAIFormatProvider(
            api_key=secret,
            base_url=account.base_url or DEFAULT_OPENAI_URL,
            max_tokens_field=account.max_tokens_field or "max_completion_tokens",
        )
    return AnthropicProvider(
        api_key=secret,
        base_url=account.base_url or DEFAULT_ANTHROPIC_URL,
        auth_style=account.auth_style or "bearer",
    )


def _search_for(config: Config, secrets: Mapping[str, str]) -> Any:
    search = config.search
    if search.kind == "searxng":
        assert search.url is not None
        return SearxngSearch(search.url, price_micros=search.price_micros)
    key_name = search.key_env or ("TAVILY_API_KEY" if search.kind == "tavily" else "EXA_API_KEY")
    secret = secrets.get(key_name)
    if not secret:
        raise ConfigError(
            f"missing key for search.{search.kind}: set environment variable {key_name}"
        )
    if search.kind == "tavily":
        return TavilySearch(
            api_key=secret,
            price_micros=search.price_micros,
            base_url=search.base_url or "https://api.tavily.com",
        )
    return ExaSearch(
        api_key=secret,
        price_micros=search.price_micros,
        base_url=search.base_url or "https://api.exa.ai",
    )


def build_runtime(
    config: Config,
    secrets: Mapping[str, str],
    *,
    environ: Mapping[str, str] | None = None,
    today: Any = None,
    search: Any = None,
    fetcher: Any = None,
    providers: Mapping[str, Any] | None = None,
) -> Runtime:
    """Build model roles, the search adapter and the fetcher for one run."""
    clients: list[Any] = []
    provider_by_account: dict[str, Any] = {}

    def provider_for(account_name: str) -> Any:
        if providers is not None and account_name in providers:
            return providers[account_name]
        if account_name not in provider_by_account:
            provider = _provider_for(config.accounts[account_name], secrets, environ)
            provider_by_account[account_name] = provider
            clients.append(provider)
        return provider_by_account[account_name]

    def role_for(role_name: str, *, required: bool) -> RoleModel | None:
        names = config.roles.get(role_name)
        if not names:
            if required:
                raise ConfigError(f"roles.{role_name} must list at least one model")
            return None
        model = config.models[names[0]]
        return RoleModel(
            provider=provider_for(model.account),
            model_id=model.model_id,
            price=model.price,
            max_output_tokens=model.max_output_tokens,
            account=model.account,
        )

    planner = role_for("planner", required=True)
    reader = role_for("reader", required=True)
    checker = role_for("checker", required=True)
    writer = role_for("writer", required=False)
    if search is None:
        search = _search_for(config, secrets)
        clients.append(search)
    if fetcher is None:
        fetcher = HttpFetcher()
        clients.append(fetcher)
    assert planner is not None and reader is not None and checker is not None
    services = PipelineServices(
        planner=planner,
        reader=reader,
        checker=checker,
        search=search,
        fetcher=fetcher,
        today=today,
    )
    return Runtime(services=services, writer=writer, clients=clients)


__all__ = [
    "AccountConfig",
    "Config",
    "ConfigError",
    "LimitsConfig",
    "ModelConfig",
    "Runtime",
    "SearchConfig",
    "build_runtime",
    "config_dir",
    "config_path",
    "keys_path",
    "load_config",
    "load_secrets",
    "missing_keys",
    "parse_config",
    "parse_keys_env",
    "required_key_names",
]
