from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path
from typing import Optional

from .core.audit import audit_event
from .core.chat import ChatIO
from .core.config import (
    SUPPORTED_LLM_PROVIDERS,
    AppConfig,
    ConfigError,
    default_state_dir,
    insecure_api_key_warning,
    load_config,
    resolve_llm_name,
    save_config,
)
from .core.secrets import get_llm_api_key, store_llm_api_key
from .llm.openai_compatible import list_models


def _default_io() -> ChatIO:
    def plain_input(prompt: str = "", *, hint: str | None = None) -> str:
        del hint
        return input(prompt)

    return ChatIO(plain_input, print, getpass.getpass)


def _clean_path_input(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        value = value[1:-1].strip()
    # PowerShell drag/drop can prefix with & '...'
    if value.lower().startswith("& "):
        value = value[2:].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1].strip()
    return value


def _pick_json_file(*, title: str) -> str | None:
    """Open a native file picker when available. Returns selected path or None."""
    try:
        import tkinter as tk
        from tkinter import filedialog
    except Exception:
        return None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        selected = filedialog.askopenfilename(
            title=title,
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        return selected or None
    finally:
        try:
            root.destroy()  # type: ignore[name-defined]
        except Exception:
            pass


def _test_gmail_connection(provider_config) -> None:
    from .providers.gmail import GmailConfig, verify_gmail_connection

    verify_gmail_connection(
        GmailConfig(
            account_id=provider_config.account_id,
            credentials_file=provider_config.gmail_credentials_file,
            token_file=provider_config.gmail_token_file,
            user_id=provider_config.gmail_user_id or "me",
        )
    )


def _connect(
    config_path: Path,
    *,
    json_output: bool = False,
    io: Optional[ChatIO] = None,
) -> int:
    if json_output:
        raise ConfigError("connect is interactive and does not support --json.")
    if not sys.stdin.isatty():
        raise ConfigError("connect requires an interactive terminal.")

    io = io or _default_io()
    cfg = load_config(config_path) if config_path.exists() else AppConfig()
    io.output("Connect an AI model.")
    io.output("Choose OpenAI-compatible for a hosted API, or Ollama for an Ollama server.")

    current_llm_provider = cfg.llm.provider
    current_base_url = cfg.llm.base_url
    default_llm = cfg.llm.provider if cfg.llm.provider in SUPPORTED_LLM_PROVIDERS else "openai_compatible"
    llm_provider = io.ask(
        f"Provider: enter openai_compatible or ollama_external [{default_llm}]: ",
        hint=default_llm,
    ).strip() or default_llm
    if llm_provider not in SUPPORTED_LLM_PROVIDERS:
        raise ConfigError(f"Unsupported LLM provider: {llm_provider}")
    cfg.llm.provider = llm_provider

    default_base_url = (
        current_base_url
        if current_llm_provider == llm_provider and cfg.llm.model
        else ("http://localhost:11434/v1" if llm_provider == "ollama_external" else "")
    )
    base_url_hint = "http://localhost:11434/v1" if llm_provider == "ollama_external" else "https://api.example.com/v1"
    base_url = io.ask(
        f"Base URL: enter the provider URL ending in /v1 [{default_base_url}]: ",
        hint=base_url_hint,
    ).strip() or default_base_url
    if not base_url:
        raise ConfigError("An LLM base URL is required.")
    cfg.llm.base_url = base_url

    api_key = None
    api_key_was_entered = False
    if llm_provider == "openai_compatible":
        api_key = os.environ.get(cfg.llm.api_key_env)
        if api_key:
            io.output(f"Using API key from environment variable {cfg.llm.api_key_env}.")
        else:
            entered_key = io.password(
                "API key (stored in OS keyring; leave blank to reuse a saved key or if not required): "
            ).strip()
            api_key_was_entered = bool(entered_key)
            api_key = entered_key or get_llm_api_key(provider=llm_provider, env_name=cfg.llm.api_key_env)

    if api_key and llm_provider == "openai_compatible":
        warning = insecure_api_key_warning(cfg.llm.base_url)
        if warning:
            io.output(warning)

    io.output("Checking the provider and loading available models...")
    models = list_models(cfg.llm, api_key=api_key)
    io.output("Choose a model by entering its number:")
    for index, model_id in enumerate(models, start=1):
        io.output(f"{index}. {model_id}")
    selection = io.ask("Model number: ", hint="1").strip()
    if not selection.isdigit() or not 1 <= int(selection) <= len(models):
        raise ConfigError("Choose a model using one of the listed numbers.")
    cfg.llm.model = models[int(selection) - 1]

    if api_key_was_entered and api_key:
        store_llm_api_key(provider=llm_provider, secret=api_key)
    save_config(config_path, cfg)
    audit_event("connect.config_written", ok=True, details={"llm_provider": llm_provider})
    io.output(f"Connected to {llm_provider}; model: {cfg.llm.model}")
    io.output("Run 'mailer classify --limit 5' to preview classification.")
    return 0


def _login(
    config_path: Path,
    *,
    json_output: bool = False,
    io: Optional[ChatIO] = None,
) -> int:
    if json_output:
        raise ConfigError("login is interactive and does not support --json.")
    if not sys.stdin.isatty():
        raise ConfigError("login requires an interactive terminal.")

    io = io or _default_io()
    cfg = load_config(config_path) if config_path.exists() else AppConfig()
    io.output("Connect Gmail with Google OAuth. You'll need your OAuth Desktop app's credentials JSON.")

    is_gmail = cfg.provider.type == "gmail"
    default_account = cfg.provider.account_id if is_gmail else "default"
    cfg.provider.account_id = io.ask(
        f"Gmail account name (for example, personal) [{default_account}]: ",
        hint="personal",
    ).strip() or default_account
    default_credentials = cfg.provider.gmail_credentials_file if is_gmail else ""
    credentials_file = _clean_path_input(
        io.ask(
            f"Path to your downloaded OAuth credentials JSON (type 'browse' to choose a file) [{default_credentials}]: ",
            hint="browse",
        )
    )
    if credentials_file.lower() in {"browse", "pick", "file", "chooser"}:
        picked = _pick_json_file(title="Select Gmail OAuth credentials JSON")
        if not picked:
            raise ConfigError("No credentials file selected. Run /login again and choose a JSON file.")
        credentials_file = picked
    if not credentials_file:
        credentials_file = default_credentials
    credentials_path = Path(credentials_file).expanduser() if credentials_file else None
    if credentials_path is None or not credentials_path.is_file():
        raise ConfigError(
            "A readable Gmail OAuth credentials JSON file is required. "
            "Download a Google OAuth Desktop 'credentials.json' and provide its path (or type 'browse')."
        )
    cfg.provider.gmail_credentials_file = str(credentials_path.resolve())
    default_token = cfg.provider.gmail_token_file if is_gmail else str(default_state_dir() / "gmail-token.json")
    token_file = io.ask(
        f"Where to store the Gmail OAuth token [{default_token}]: ",
        hint="~/.local/state/mailer/gmail-token.json",
    ).strip() or default_token
    cfg.provider.gmail_token_file = str(Path(token_file).expanduser().resolve())
    cfg.provider.gmail_user_id = "me"
    cfg.provider.auth_method = "oauth"
    cfg.provider.type = "gmail"

    io.output("Checking Gmail OAuth and inbox access...")
    _test_gmail_connection(cfg.provider)
    save_config(config_path, cfg)
    audit_event("login.config_written", ok=True, details={"provider": "gmail", "account_id": cfg.provider.account_id})
    io.output(f"Gmail connected: {cfg.provider.account_id}")
    return 0


def _chat_status(config_path: Path) -> str:
    if not config_path.exists():
        return "Mail not configured | Model not configured"
    try:
        cfg = load_config(config_path)
    except ConfigError as exc:
        return f"Configuration error: {exc}"

    provider = cfg.provider
    mail_configured = (
        provider.type == "gmail" and bool(provider.gmail_credentials_file)
    ) or (
        provider.type == "imap" and bool(provider.host and provider.username)
    ) or (
        provider.type == "graph" and bool(provider.graph_client_id)
    )
    mail_status = f"Mail: {provider.type} ({provider.account_id})" if mail_configured else "Mail not configured"
    model_status = f"Model: {cfg.llm.model}" if resolve_llm_name(cfg) != "mock" else "Model not configured"
    return f"{mail_status} | {model_status}"
