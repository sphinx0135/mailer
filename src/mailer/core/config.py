from __future__ import annotations

import ipaddress
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .models import Category


FORBIDDEN_PERSISTED_KEYS = {
    "managed_ollama",
    "managed_ollama_host",
    "managed_ollama_port",
    "managed_ollama_model",
    "ollama_session",
}


class ConfigError(ValueError):
    pass


def default_config_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "mailer"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return Path(xdg) / "mailer" if xdg else Path.home() / ".config" / "mailer"


def default_state_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "mailer"
    xdg = os.environ.get("XDG_STATE_HOME")
    return Path(xdg) / "mailer" if xdg else Path.home() / ".local" / "state" / "mailer"


@dataclass(slots=True)
class ProviderConfig:
    type: str = "imap"  # imap | gmail | graph
    account_id: str = "default"
    host: str = ""
    port: int = 993
    security: str = "ssl"  # ssl | starttls | plain
    username: str = ""
    inbox_folder: str = "INBOX"
    archive_folder: str = "Archive"
    auth_method: str = "app_password"  # app_password | oauth
    # Gmail (BYO OAuth)
    gmail_credentials_file: str = ""
    gmail_token_file: str = ""
    gmail_user_id: str = "me"
    # Microsoft Graph (BYO OAuth)
    graph_tenant_id: str = "common"
    graph_client_id: str = ""
    graph_token_file: str = ""
    graph_user_id: str = "me"


@dataclass(slots=True)
class LLMConfig:
    provider: str = "openai_compatible"  # openai_compatible | ollama_external | ollama_managed
    base_url: str = "http://localhost:11434/v1"
    model: str = ""
    api_key_env: str = "mailer_LLM_API_KEY"
    timeout_seconds: int = 60
    max_retries: int = 3
    temperature: float = 0.0
    messages_per_call: int = 10


@dataclass(slots=True)
class BehaviorConfig:
    confidence_threshold: float = 0.7
    min_sender_count_for_cache: int = 3
    tag_prefix: str = "AI"
    auto_archive_categories: list[str] = field(
        default_factory=lambda: [c.value for c in Category if c.value in {"Receipts", "Notifications", "Newsletters", "Promotions", "Social"}]
    )
    dry_run_default: bool = True
    max_messages_per_run: int = 200


@dataclass(slots=True)
class RateLimitConfig:
    llm_rpm: int = 60
    provider_rpm: int = 120
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0


@dataclass(slots=True)
class AppConfig:
    provider: ProviderConfig = field(default_factory=ProviderConfig)
    llm: LLMConfig = field(default_factory=LLMConfig)
    behavior: BehaviorConfig = field(default_factory=BehaviorConfig)
    rate_limit: RateLimitConfig = field(default_factory=RateLimitConfig)
    exclusions: dict[str, list[str]] = field(default_factory=lambda: {"senders": [], "labels": []})


def _reject_forbidden_keys(data: Any, path: str = "config") -> None:
    if isinstance(data, dict):
        for k, v in data.items():
            key = str(k).lower()
            if key in FORBIDDEN_PERSISTED_KEYS or key.startswith("managed_ollama_"):
                raise ConfigError(f"Forbidden managed-Ollama runtime setting in persisted config: {path}.{k}")
            _reject_forbidden_keys(v, f"{path}.{k}")
    elif isinstance(data, list):
        for i, v in enumerate(data):
            _reject_forbidden_keys(v, f"{path}[{i}]")


def validate_config(cfg: AppConfig) -> None:
    if cfg.provider.type not in {"imap", "gmail", "graph"}:
        raise ConfigError(f"Unsupported provider type: {cfg.provider.type}")
    if not cfg.provider.account_id.strip():
        raise ConfigError("provider.account_id is required")
    if not (0.0 <= cfg.behavior.confidence_threshold <= 1.0):
        raise ConfigError("behavior.confidence_threshold must be between 0 and 1")
    if cfg.behavior.min_sender_count_for_cache < 1:
        raise ConfigError("behavior.min_sender_count_for_cache must be >= 1")
    if cfg.llm.messages_per_call < 1:
        raise ConfigError("llm.messages_per_call must be >= 1")
    if cfg.rate_limit.llm_rpm < 1 or cfg.rate_limit.provider_rpm < 1:
        raise ConfigError("rate limits must be >= 1")
    unknown = set(cfg.behavior.auto_archive_categories) - {c.value for c in Category}
    if unknown:
        raise ConfigError(f"Unknown categories in auto_archive_categories: {sorted(unknown)}")
    never = {c.value for c in (Category.NEEDS_ACTION, Category.PERSONAL, Category.UNKNOWN)}
    bad = set(cfg.behavior.auto_archive_categories) & never
    if bad:
        raise ConfigError(f"Safety categories cannot be auto-archived: {sorted(bad)}")


def config_to_dict(cfg: AppConfig) -> dict[str, Any]:
    return asdict(cfg)


def config_from_dict(data: dict[str, Any]) -> AppConfig:
    _reject_forbidden_keys(data)
    provider = ProviderConfig(**(data.get("provider") or {}))
    llm = LLMConfig(**(data.get("llm") or {}))
    behavior = BehaviorConfig(**(data.get("behavior") or {}))
    rate_limit = RateLimitConfig(**(data.get("rate_limit") or {}))
    exclusions = data.get("exclusions") or {"senders": [], "labels": []}
    cfg = AppConfig(provider=provider, llm=llm, behavior=behavior, rate_limit=rate_limit, exclusions=exclusions)
    validate_config(cfg)
    return cfg


def load_config(path: Path) -> AppConfig:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ConfigError("Config root must be a JSON object")
    return config_from_dict(raw)


def save_config(path: Path, cfg: AppConfig) -> None:
    validate_config(cfg)
    data = config_to_dict(cfg)
    _reject_forbidden_keys(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def default_config_path() -> Path:
    return default_config_dir() / "config.json"


SUPPORTED_LLM_PROVIDERS = frozenset({"openai_compatible", "ollama_external"})


def resolve_llm_name(cfg: AppConfig, override: str | None = None) -> str:
    """Resolve the classifier backend: explicit override, configured provider, or mock."""
    if override:
        return override
    if cfg.llm.model and cfg.llm.provider in SUPPORTED_LLM_PROVIDERS:
        return cfg.llm.provider
    return "mock"


def is_local_llm_host(host: str | None) -> bool:
    """True for localhost, 127.0.0.0/8, ::1, or empty (unparseable handled by caller)."""
    if not host:
        return False
    host = host.strip().lower().strip("[]")
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return addr in ipaddress.ip_network("127.0.0.0/8")
    return addr == ipaddress.IPv6Address("::1")


def remote_llm_host(base_url: str, *, managed: bool = False) -> str | None:
    """Return the non-local hostname for an LLM endpoint, or None if local/mock."""
    if managed or not base_url:
        return None
    try:
        host = urlsplit(base_url).hostname
    except ValueError:
        return None
    if is_local_llm_host(host):
        return None
    return host


def remote_llm_notice(base_url: str, *, managed: bool = False) -> str | None:
    host = remote_llm_host(base_url, managed=managed)
    if host is None:
        return None
    return (
        f"Notice: sender, subject and preview text are sent to `{host}`. "
        "Use a local Ollama model to keep everything on this machine."
    )


def insecure_api_key_warning(base_url: str, *, managed: bool = False) -> str | None:
    """Warn when an API key would be sent in cleartext to a non-local http:// host."""
    if managed or not base_url:
        return None
    try:
        parsed = urlsplit(base_url)
    except ValueError:
        return None
    host = remote_llm_host(base_url)
    if host is None or parsed.scheme.lower() != "http":
        return None
    return f"Warning: this plain http:// URL sends your API key unencrypted to `{host}`."
