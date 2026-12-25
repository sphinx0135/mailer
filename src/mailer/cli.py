from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Optional, Sequence

from . import __version__
from .core.config import AppConfig, ConfigError, config_to_dict, default_config_path, default_state_dir, insecure_api_key_warning, load_config, remote_llm_notice, save_config
from .core.audit import audit_event
from .core.doctor import run_doctor
from .core.engine import TAGGING_MODE, apply_chat_overrides, apply_planned_actions, classify_messages, plan_apply, preview_chat_overrides, undo_run
from .core.chat import (
    ApplyPreview, ApplyResult, ChatPolicy, ClassifyResult, CleanTrashPreview, CleanTrashResult,
    CleanTrashSpec, OverrideApplyResult, OverridePreviewResult, ReportResult, ReviewResult, ReviewRow,
    UndoResult, parse_clean_trash_spec,
)
from .core.models import IntendedAction, Category, NormalizedMessage
from .llm.mock import MockClassifier
from .llm.openai_compatible import OpenAICompatibleClassifier, list_models
from .runtime.ollama import OllamaConfig, OllamaRuntime, cleanup_stale_lockfiles
from .providers.imap import IMAPConfig, IMAPProvider
from .core.secrets import get_llm_api_key, get_secret, redact_error_text, store_llm_api_key
from .storage.db import connect, default_db_path, delete_sender_rule, get_message, init_db, list_messages_for_run_view, list_sender_rules, upsert_sender_rule


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--plain", action="store_true", default=argparse.SUPPRESS, help="Plain text output (no color/animation).")
    parser.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS, help="Disable color output.")
    parser.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Emit machine-readable JSON where supported.")
    parser.add_argument("--quiet", action="store_true", default=argparse.SUPPRESS, help="Reduce non-essential output.")
    parser.add_argument("--verbose", action="store_true", default=argparse.SUPPRESS, help="Increase diagnostic output.")


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    _add_common_args(common)

    parser = argparse.ArgumentParser(
        prog="mailer",
        description="Inbox triage CLI. See inboxtriage-spec.md.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command")
    p_init = sub.add_parser("init", help="Run setup wizard.", parents=[common])
    p_init.add_argument("--force", action="store_true", help="Overwrite existing config with defaults in non-interactive mode.")
    sub.add_parser("connect", help="Configure an LLM provider and model.", parents=[common])
    sub.add_parser("login", help="Connect a Gmail account with OAuth.", parents=[common])
    sub.add_parser("doctor", help="Run diagnostics.", parents=[common])

    p_classify = sub.add_parser("classify", help="Classify messages (dry-run by default).", parents=[common])
    p_classify.add_argument("--limit", type=int, default=None, help="Max messages to process.")
    p_classify.add_argument("--input-json", help="Classify from a JSON fixture file (no mail provider calls).")
    p_classify.add_argument("--llm", choices=["mock", "openai_compatible", "ollama_external"], default=None, help="Classifier backend (defaults to the configured provider, or mock if none is configured).")
    p_classify.add_argument("--use-local-model", action="store_true", help="Start a session-scoped managed Ollama instance (stops on exit).")
    p_classify.add_argument("--llm-model", help="Model name (overrides config.llm.model for this command).")
    p_classify.add_argument("--ollama-path", help="Path to ollama binary for managed mode.")
    p_classify.add_argument("--keep-model-loaded", action="store_true", help="Keep managed Ollama model loaded after run (sets keep_alive).")
    p_classify.add_argument("--run-id", help="Resume/continue a specific classify run id.")
    p_classify.add_argument("--reclassify-unknown", action="store_true", help="Reclassify messages previously marked Unknown.")
    p_classify.add_argument("--reclassify-errors", action="store_true", help="Reclassify messages previously marked error.")
    p_classify.add_argument("--dry-run", action="store_true", help="Dry-run mode (default behavior).")

    p_review = sub.add_parser("review", help="Show pending classified actions.", parents=[common])
    p_review.add_argument("--limit", type=int, default=50)

    p_apply = sub.add_parser("apply", help="Apply approved actions (requires confirmation).", parents=[common])
    p_apply.add_argument("--limit", type=int, default=None)
    p_apply.add_argument("--confirm-apply", action="store_true", help="Required non-interactive confirmation to mutate mailbox.")
    p_apply.add_argument("--yes", action="store_true", help=argparse.SUPPRESS)
    p_apply.add_argument("--run-id", help="Resume a specific apply run id.")

    p_report = sub.add_parser("report", help="Show latest run/message summary.", parents=[common])
    p_report.add_argument("--limit", type=int, default=50)

    p_undo = sub.add_parser("undo", help="Undo a previous apply run.", parents=[common])
    p_undo.add_argument("run_id", help="Run id returned by apply")

    p_explain = sub.add_parser("explain", help="Explain a message classification.", parents=[common])
    p_explain.add_argument("message_id")

    p_rules = sub.add_parser("rules", help="Manage sender rules.", parents=[common])
    rules_sub = p_rules.add_subparsers(dest="rules_command")
    rules_sub.add_parser("list", help="List sender rules.", parents=[common])
    p_rules_add = rules_sub.add_parser("add", help="Add/update a sender rule.", parents=[common])
    p_rules_add.add_argument("sender")
    p_rules_add.add_argument("category")
    p_rules_add.add_argument("--confidence", type=float, default=1.0)
    p_rules_rm = rules_sub.add_parser("remove", help="Remove a sender rule.", parents=[common])
    p_rules_rm.add_argument("sender")

    p_accounts = sub.add_parser("accounts", help="List configured accounts.", parents=[common])
    p_config = sub.add_parser("config", help="Show config path/info.", parents=[common])
    p_config.add_argument("action", nargs="?", choices=["show", "path"], default="show")

    sub.add_parser("version", help="Show version.", parents=[common])
    p_chat = sub.add_parser("chat", help="Interactive triage chat/agent REPL.", parents=[common])
    p_chat.add_argument("--limit", type=int, default=None, help="Max messages per /classify.")
    p_chat.add_argument("--llm", choices=["mock", "openai_compatible", "ollama_external"], default=None, help="Classifier backend for /classify (defaults to the configured provider, or mock if none is configured).")
    p_trash = sub.add_parser("trash", help="Manage provider Trash.", parents=[common])
    trash_sub = p_trash.add_subparsers(dest="trash_command")
    p_trash_clean = trash_sub.add_parser("clean", help="Permanently delete messages already in Trash.", parents=[common])
    _add_clean_trash_options(p_trash_clean)

    return parser


def _clean_trash_args_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(add_help=False)
    _add_clean_trash_options(parser)
    return parser


def _emit(payload: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return
    # Human-friendly default: prefer compact summaries; keep full dict fallback minimal.
    if "messages" in payload and isinstance(payload.get("messages"), list) and len(payload) <= 3:
        for m in payload["messages"]:
            if isinstance(m, dict):
                print("\t".join(str(m.get(k, "")) for k in ("message_id", "category", "intended_action", "status", "subject")))
        return
    for k, v in payload.items():
        if k in {"messages", "sample", "decisions"}:
            continue
        if k == "config" and isinstance(v, dict):
            print("config:")
            print(json.dumps(v, indent=2, ensure_ascii=False))
            continue
        if isinstance(v, (dict, list)):
            print(f"{k}: {json.dumps(v, ensure_ascii=False)}")
        else:
            print(f"{k}: {v}")


def _load_or_init_config(path: Path) -> AppConfig:
    if path.exists():
        return load_config(path)
    # Do not silently create config on arbitrary commands; require init.
    raise ConfigError(f"Config not found: {path}. Run 'python -m mailer init' first.")


def _load_fixture_messages(path: Path, *, provider: str, account_id: str) -> list[NormalizedMessage]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ConfigError("Fixture must be a JSON array of message objects")
    out: list[NormalizedMessage] = []
    for item in data:
        if not isinstance(item, dict):
            raise ConfigError("Fixture entries must be objects")
        out.append(NormalizedMessage(provider=provider, account_id=account_id, **item))
    return out



def _make_provider(cfg: AppConfig):
    if cfg.provider.type == "imap":
        secret = get_secret(account_id=cfg.provider.account_id, username=cfg.provider.username)
        return IMAPProvider(
            IMAPConfig(
                host=cfg.provider.host,
                port=cfg.provider.port,
                security=cfg.provider.security,
                username=cfg.provider.username,
                password=secret.value,
                inbox_folder=cfg.provider.inbox_folder,
                archive_folder=cfg.provider.archive_folder,
                account_id=cfg.provider.account_id,
            )
        )
    if cfg.provider.type == "gmail":
        from .providers.gmail import GmailConfig, GmailProvider
        return GmailProvider(
            GmailConfig(
                account_id=cfg.provider.account_id,
                credentials_file=cfg.provider.gmail_credentials_file,
                token_file=cfg.provider.gmail_token_file,
                user_id=cfg.provider.gmail_user_id or "me",
            )
        )
    if cfg.provider.type == "graph":
        from .providers.graph import GraphConfig, GraphProvider
        return GraphProvider(
            GraphConfig(
                account_id=cfg.provider.account_id,
                tenant_id=cfg.provider.graph_tenant_id or "common",
                client_id=cfg.provider.graph_client_id,
                token_cache_file=cfg.provider.graph_token_file,
                user_id=cfg.provider.graph_user_id or "me",
            )
        )
    raise ConfigError(f"Provider not implemented: {cfg.provider.type}")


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
    input_fn=None,
    output_fn=None,
    password_fn=None,
) -> int:
    if json_output:
        raise ConfigError("connect is interactive and does not support --json.")
    if not sys.stdin.isatty():
        raise ConfigError("connect requires an interactive terminal.")

    input_fn = input_fn or input
    output_fn = output_fn or print
    password_fn = password_fn or getpass.getpass
    cfg = load_config(config_path) if config_path.exists() else AppConfig()
    output_fn("Connect an AI model.")
    output_fn("Choose OpenAI-compatible for a hosted API, or Ollama for an Ollama server.")

    current_llm_provider = cfg.llm.provider
    current_base_url = cfg.llm.base_url
    supported = {"openai_compatible", "ollama_external"}
    default_llm = cfg.llm.provider if cfg.llm.provider in supported else "openai_compatible"
    llm_provider = input_fn(
        f"Provider: enter openai_compatible or ollama_external [{default_llm}]: "
    ).strip() or default_llm
    if llm_provider not in supported:
        raise ConfigError(f"Unsupported LLM provider: {llm_provider}")
    cfg.llm.provider = llm_provider

    default_base_url = (
        current_base_url
        if current_llm_provider == llm_provider and cfg.llm.model
        else ("http://localhost:11434/v1" if llm_provider == "ollama_external" else "")
    )
    base_url = input_fn(
        f"Base URL: enter the provider URL ending in /v1 [{default_base_url}]: "
    ).strip() or default_base_url
    if not base_url:
        raise ConfigError("An LLM base URL is required.")
    cfg.llm.base_url = base_url

    api_key = None
    api_key_was_entered = False
    if llm_provider == "openai_compatible":
        api_key = os.environ.get(cfg.llm.api_key_env)
        if api_key:
            output_fn(f"Using API key from environment variable {cfg.llm.api_key_env}.")
        else:
            entered_key = password_fn(
                "API key (stored in OS keyring; leave blank to reuse a saved key or if not required): "
            ).strip()
            api_key_was_entered = bool(entered_key)
            api_key = entered_key or get_llm_api_key(provider=llm_provider, env_name=cfg.llm.api_key_env)

    if api_key and llm_provider == "openai_compatible":
        warning = insecure_api_key_warning(cfg.llm.base_url)
        if warning:
            output_fn(warning)

    output_fn("Checking the provider and loading available models...")
    models = list_models(cfg.llm, api_key=api_key)
    output_fn("Choose a model by entering its number:")
    for index, model_id in enumerate(models, start=1):
        output_fn(f"{index}. {model_id}")
    selection = input_fn("Model number: ").strip()
    if not selection.isdigit() or not 1 <= int(selection) <= len(models):
        raise ConfigError("Choose a model using one of the listed numbers.")
    cfg.llm.model = models[int(selection) - 1]

    if api_key_was_entered and api_key:
        store_llm_api_key(provider=llm_provider, secret=api_key)
    save_config(config_path, cfg)
    audit_event("connect.config_written", ok=True, details={"llm_provider": llm_provider})
    output_fn(f"Connected to {llm_provider}; model: {cfg.llm.model}")
    output_fn("Run 'mailer classify --limit 5' to preview classification.")
    return 0


def _login(config_path: Path, *, json_output: bool = False, input_fn=None, output_fn=None) -> int:
    if json_output:
        raise ConfigError("login is interactive and does not support --json.")
    if not sys.stdin.isatty():
        raise ConfigError("login requires an interactive terminal.")

    input_fn = input_fn or input
    output_fn = output_fn or print
    cfg = load_config(config_path) if config_path.exists() else AppConfig()
    output_fn("Connect Gmail with Google OAuth. You'll need your OAuth Desktop app's credentials JSON.")

    is_gmail = cfg.provider.type == "gmail"
    default_account = cfg.provider.account_id if is_gmail else "default"
    cfg.provider.account_id = input_fn(
        f"Gmail account name (for example, personal) [{default_account}]: "
    ).strip() or default_account
    default_credentials = cfg.provider.gmail_credentials_file if is_gmail else ""
    credentials_file = input_fn(
        f"Path to your downloaded OAuth credentials JSON [{default_credentials}]: "
    ).strip() or default_credentials
    credentials_path = Path(credentials_file).expanduser() if credentials_file else None
    if credentials_path is None or not credentials_path.is_file():
        raise ConfigError("A readable Gmail OAuth credentials JSON file is required.")
    cfg.provider.gmail_credentials_file = str(credentials_path.resolve())
    default_token = cfg.provider.gmail_token_file if is_gmail else str(default_state_dir() / "gmail-token.json")
    token_file = input_fn(
        f"Where to store the Gmail OAuth token [{default_token}]: "
    ).strip() or default_token
    cfg.provider.gmail_token_file = str(Path(token_file).expanduser().resolve())
    cfg.provider.gmail_user_id = "me"
    cfg.provider.auth_method = "oauth"
    cfg.provider.type = "gmail"

    output_fn("Checking Gmail OAuth and inbox access...")
    _test_gmail_connection(cfg.provider)
    save_config(config_path, cfg)
    audit_event("login.config_written", ok=True, details={"provider": "gmail", "account_id": cfg.provider.account_id})
    output_fn(f"Gmail connected: {cfg.provider.account_id}")
    return 0


def _remote_notice(cfg: AppConfig, llm_name: str) -> str | None:
    if llm_name == "mock" or cfg.llm.provider == "ollama_managed":
        return None
    return remote_llm_notice(cfg.llm.base_url)


def _emit_remote_notice(cfg: AppConfig, llm_name: str, *, as_json: bool, progress=None) -> None:
    notice = _remote_notice(cfg, llm_name)
    if notice is None:
        return
    if as_json:
        print(notice, file=sys.stderr)
    elif progress is not None:
        progress("remote_llm_notice", {"notice": notice})
    else:
        print(notice)


def _make_classifier(cfg: AppConfig, name: str, *, policy_text: str = ""):
    if name == "mock":
        return MockClassifier(model=cfg.llm.model or "mock-model")
    if name in {"openai_compatible", "ollama_external"}:
        if not cfg.llm.model:
            raise ConfigError("llm.model is required for openai_compatible/ollama_external classifier")
        return OpenAICompatibleClassifier(cfg.llm, policy_text=policy_text)
    raise ConfigError(f"Unsupported classifier: {name}")


class _ManagedRuntimeSession:
    def __init__(self, runtime: OllamaRuntime, *, model: str):
        self.runtime = runtime
        self.model = model
        self.status = None

    def __enter__(self):
        self.status = self.runtime.start_session(model=self.model)
        return self.status

    def __exit__(self, exc_type, exc, tb):
        # Decision 1A: stop managed instance on command exit. Never touch external.
        if self.status and self.status.managed:
            self.runtime.stop_session()
        return False



def _fetch_provider_messages(cfg: AppConfig, limit: Optional[int]) -> list[NormalizedMessage]:
    provider = _make_provider(cfg)
    from .core.contracts import TargetFilter
    provider.authenticate()
    try:
        page = provider.list_targets(TargetFilter(mailbox=cfg.provider.inbox_folder, unread_only=True, max_messages=limit))
        return provider.fetch_summaries(page.message_ids)
    finally:
        try:
            provider.close()
        except Exception:
            pass


def _filter_classify_messages(
    conn, cfg: AppConfig, messages: Sequence[NormalizedMessage], *,
    reclassify_unknown: bool = False,
    reclassify_errors: bool = False,
    include_other_statuses: bool = True,
) -> tuple[list[NormalizedMessage], int]:
    filtered: list[NormalizedMessage] = []
    skipped_existing = 0
    for m in messages:
        row = get_message(conn, cfg.provider.type, cfg.provider.account_id, m.message_id)
        if row and row.get("status") == "classified":
            if reclassify_unknown and (row.get("category") or "").lower() == "unknown":
                filtered.append(m)
            else:
                skipped_existing += 1
        elif row and row.get("status") == "error":
            if reclassify_errors:
                filtered.append(m)
            else:
                skipped_existing += 1
        elif row is None or include_other_statuses:
            filtered.append(m)
        else:
            skipped_existing += 1
    return filtered, skipped_existing


def _run_classify_path(
    *, conn, cfg: AppConfig, messages: Sequence[NormalizedMessage], classifier,
    run_id: str, llm_label: str, skipped_existing: int, fetched: int,
    progress=None, overrides=None, should_stop=None,
) -> dict[str, Any]:
    """Single classify implementation shared by the CLI command and the chat adapter."""
    audit_event("classify.start", details={"run_id": run_id, "total": len(messages), "skipped_existing": skipped_existing, "fetched": fetched, "llm": llm_label})
    result = classify_messages(
        conn=conn, cfg=cfg, messages=messages, classifier=classifier,
        tagging_mode=TAGGING_MODE, mode="classify-dry-run", run_id=run_id,
        progress=progress, overrides=overrides, should_stop=should_stop,
    )
    conn.commit()
    audit_event(
        "classify.result", ok=True,
        details={"run_id": result["run_id"], "counts": result.get("counts", {}), "interrupted": bool(result.get("interrupted")), "skipped_existing": skipped_existing},
    )
    return result


def _add_clean_trash_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--older-than", type=int, default=None, metavar="DAYS", help="Only delete Trash items older than DAYS.")
    parser.add_argument("--sender", default=None, help="Only delete Trash items from this sender.")
    parser.add_argument("--limit", type=int, default=None, help="Max Trash items to delete.")
    parser.add_argument("--confirm-delete", action="store_true", help="Confirm permanent deletion without an interactive prompt.")


def _clean_trash_spec_from_args(args: argparse.Namespace) -> CleanTrashSpec:
    return CleanTrashSpec(
        older_than_days=getattr(args, "older_than", None),
        sender=getattr(args, "sender", None),
        limit=getattr(args, "limit", None),
    )


def _supports_clean_trash(cfg: AppConfig, provider) -> bool:
    caps = provider.declare_capabilities()
    return bool(caps.supports_permanent_delete) and hasattr(provider, "list_trash_ids") and hasattr(provider, "empty_trash")


def _preview_clean_trash_ids(provider, spec: CleanTrashSpec) -> list[str]:
    return provider.list_trash_ids(older_than_days=spec.older_than_days, sender=spec.sender, limit=spec.limit)


def _delete_clean_trash(provider, spec: CleanTrashSpec) -> dict[str, Any]:
    return provider.empty_trash(older_than_days=spec.older_than_days, sender=spec.sender, limit=spec.limit)


def _preview_clean_trash_with_provider(cfg: AppConfig, provider, spec: CleanTrashSpec) -> CleanTrashPreview:
    if not _supports_clean_trash(cfg, provider):
        return CleanTrashPreview(ok=False, supported=False, error=f"Permanent Trash cleaning is not supported by {cfg.provider.type}")
    ids = _preview_clean_trash_ids(provider, spec)
    return CleanTrashPreview(ok=True, supported=True, count=len(ids))


def _apply_clean_trash_with_provider(provider, spec: CleanTrashSpec) -> CleanTrashResult:
    result = _delete_clean_trash(provider, spec)
    ok = bool(result.get("ok"))
    return CleanTrashResult(ok=ok, deleted=int(result.get("deleted", 0) or 0), count=int(result.get("deleted", 0) or 0) + len(result.get("errors", []) or []), errors=[str(e) for e in (result.get("errors", []) or [])], error="" if ok else "Some messages could not be deleted")


class CliChatRunner:
    def __init__(self, *, config_path: Path, db_path: Path, json_output: bool = False, plain: bool = True, quiet: bool = False, verbose: bool = False, no_color: bool = True, llm: str | None = None):
        import threading
        self.config_path = config_path
        self.db_path = db_path
        self.json_output = json_output
        self.plain = plain
        self.quiet = quiet
        self.verbose = verbose
        self.no_color = no_color
        self.llm = llm
        self._closed = False
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def _reset_stop(self) -> None:
        self._stop_event.clear()

    def _should_stop(self) -> bool:
        return self._stop_event.is_set()

    def _cfg(self):
        return _load_or_init_config(self.config_path)

    def _conn(self):
        conn = connect(self.db_path)
        init_db(conn)
        return conn

    def close(self) -> None:
        # Adapter opens/closes config, DB connections and provider handles per call;
        # it owns no managed runtime (decisions 1A/2A) and no persistent handles.
        self._closed = True

    def classify(self, policy_text: str, overrides: dict[Category, IntendedAction] | None, limit: Optional[int], *, progress: Any = None) -> ClassifyResult:
        import uuid as _uuid
        self._reset_stop()
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return ClassifyResult(ok=False, error=f"Config error: {e}")
        run_id = str(_uuid.uuid4())
        try:
            messages = _fetch_provider_messages(cfg, limit)
        except Exception as e:
            return ClassifyResult(ok=False, run_id=run_id, error=redact_error_text(f"{type(e).__name__}: {e}"))
        conn = self._conn()
        try:
            original_total = len(messages)
            messages, skipped_existing = _filter_classify_messages(
                conn, cfg, messages, reclassify_errors=True, include_other_statuses=False,
            )
        finally:
            conn.close()
        # managed model runtime is not auto-started in chat; adapter owns state if started externally later.
        llm_name = self.llm or (
            cfg.llm.provider if cfg.llm.model and cfg.llm.provider in {"openai_compatible", "ollama_external"} else "mock"
        )
        classifier = _make_classifier(cfg, llm_name, policy_text=policy_text)
        _emit_remote_notice(cfg, llm_name, as_json=self.json_output, progress=progress)
        conn = self._conn()
        try:
            result = _run_classify_path(
                conn=conn, cfg=cfg, messages=messages, classifier=classifier,
                run_id=run_id, llm_label="chat", skipped_existing=skipped_existing,
                fetched=original_total, progress=progress, overrides=overrides, should_stop=self._should_stop,
            )
        except Exception as e:
            return ClassifyResult(ok=False, run_id=run_id, error=redact_error_text(f"{type(e).__name__}: {e}"))
        finally:
            conn.close()
        return ClassifyResult(ok=True, run_id=result["run_id"], counts=dict(result.get("counts", {})), fetched=original_total, interrupted=bool(result.get("interrupted")))

    def review(self, limit: Optional[int]) -> ReviewResult:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return ReviewResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        try:
            from .storage.db import list_pending_actions
            rows = list_pending_actions(conn, cfg.provider.type, cfg.provider.account_id, limit=limit)
        finally:
            conn.close()
        return ReviewResult(ok=True, rows=[ReviewRow(message_id=str(r.get('message_id') or ''), category=str(r.get('category') or ''), intended_action=str(r.get('intended_action') or ''), subject=str(r.get('subject') or '')) for r in rows])

    def report(self, limit: Optional[int]) -> ReportResult:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return ReportResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        try:
            rows = list_messages_for_run_view(conn, cfg.provider.type, cfg.provider.account_id, limit=limit or 50)
        finally:
            conn.close()
        by_cat: dict[str, int] = {}
        by_action: dict[str, int] = {}
        for r in rows:
            cat = r.get("category") or "Unclassified"
            by_cat[cat] = by_cat.get(cat, 0) + 1
            act = r.get("intended_action") or "none"
            by_action[act] = by_action.get(act, 0) + 1
        return ReportResult(ok=True, counts={"total": len(rows), "by_category": dict(sorted(by_cat.items())), "by_action": dict(sorted(by_action.items()))})

    def preview_apply(self, limit: Optional[int]) -> ApplyPreview:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return ApplyPreview(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        try:
            plan = plan_apply(conn, cfg=cfg, limit=limit)
        finally:
            conn.close()
        by_action: dict[str, int] = {}
        for p in plan:
            a = str(p.get('intended_action') or 'noop')
            by_action[a] = by_action.get(a, 0) + 1
        return ApplyPreview(ok=True, pending=len(plan), by_action=by_action)

    def apply(self, limit: Optional[int], *, confirmed: bool = False, progress: Any = None) -> ApplyResult:
        if not confirmed:
            return ApplyResult(ok=False, error="Refusing to apply without confirmation.")
        self._reset_stop()
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return ApplyResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        provider = _make_provider(cfg)
        try:
            provider.authenticate()
            plan = plan_apply(conn, cfg=cfg, limit=limit)
            if not plan:
                return ApplyResult(ok=True, counts={"planned": 0, "applied": 0, "skipped": 0, "errors": 0, "refused": 0})
            result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan, mode="apply", progress=progress, should_stop=self._should_stop)
            conn.commit()
            return ApplyResult(ok=True, run_id=str(result.get("run_id") or ""), counts=dict(result.get("counts", {})), interrupted=bool(result.get("interrupted")), resumed=bool(result.get("resumed")))
        except Exception as e:
            return ApplyResult(ok=False, error=redact_error_text(f"{type(e).__name__}: {e}"))
        finally:
            try:
                provider.close()
            except Exception:
                pass
            conn.close()

    def undo(self, run_id: str) -> UndoResult:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return UndoResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        provider = _make_provider(cfg)
        try:
            provider.authenticate()
            result = undo_run(conn=conn, cfg=cfg, provider=provider, run_id=run_id)
            conn.commit()
            return UndoResult(ok=True, counts=dict(result.get("counts", {})))
        except Exception as e:
            return UndoResult(ok=False, error=redact_error_text(f"{type(e).__name__}: {e}"))
        finally:
            try:
                provider.close()
            except Exception:
                pass
            conn.close()

    def preview_override(self, action: IntendedAction, filters) -> OverridePreviewResult:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return OverridePreviewResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        try:
            from .core.engine import preview_chat_overrides
            preview = preview_chat_overrides(conn, cfg=cfg, action=action, filters=filters)
            counts = {k: int(v) for k, v in preview["counts"].items()}
            return OverridePreviewResult(ok=True, action=action.value, category=filters.category.value, filters=filters.as_dict(), counts=counts, selected_ids=list(preview["selected_ids"]))
        finally:
            conn.close()

    def apply_override(self, action: IntendedAction, filters, *, confirmed: bool = False) -> OverrideApplyResult:
        if not confirmed:
            return OverrideApplyResult(ok=False, action=action.value, category=filters.category.value, filters=filters.as_dict(), error="Refusing to rewrite without confirmation.")
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return OverrideApplyResult(ok=False, error=f"Config error: {e}")
        conn = self._conn()
        try:
            from .core.engine import preview_chat_overrides
            preview = preview_chat_overrides(conn, cfg=cfg, action=action, filters=filters)
            selected_ids = list(preview["selected_ids"])
            counts = {k: int(v) for k, v in preview["counts"].items()}
            if not selected_ids:
                return OverrideApplyResult(ok=True, action=action.value, category=filters.category.value, filters=filters.as_dict(), counts=counts)
            apply_counts = apply_chat_overrides(conn, cfg=cfg, action=action, selected_ids=selected_ids)
            conn.commit()
            audit_event("chat.override", details={"action": action.value, "category": filters.category.value, "filters": filters.as_dict(), "counts": {**counts, "updated": int(apply_counts.get("updated", 0))}})
            out = {**counts, **{k: int(v) for k, v in apply_counts.items()}}
            return OverrideApplyResult(ok=True, action=action.value, category=filters.category.value, filters=filters.as_dict(), counts=out)
        finally:
            conn.close()

    def preview_clean_trash(self, spec: CleanTrashSpec) -> CleanTrashPreview:
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return CleanTrashPreview(ok=False, error=f"Config error: {e}")
        provider = _make_provider(cfg)
        try:
            provider.authenticate()
            return _preview_clean_trash_with_provider(cfg, provider, spec)
        except Exception as e:
            return CleanTrashPreview(ok=False, error=redact_error_text(f"{type(e).__name__}: {e}"))
        finally:
            try:
                provider.close()
            except Exception:
                pass

    def clean_trash(self, spec: CleanTrashSpec, *, confirmed: bool = False) -> CleanTrashResult:
        if not confirmed:
            return CleanTrashResult(ok=False, error="Refusing to permanently delete without confirmation.")
        try:
            cfg = self._cfg()
        except ConfigError as e:
            return CleanTrashResult(ok=False, error=f"Config error: {e}")
        provider = _make_provider(cfg)
        try:
            provider.authenticate()
            preview = _preview_clean_trash_with_provider(cfg, provider, spec)
            if not preview.ok:
                return CleanTrashResult(ok=False, error=preview.error)
            if not preview.supported:
                return CleanTrashResult(ok=False, error=preview.error or "Permanent Trash cleaning is not supported")
            audit_event("trash.clean.start", details={"preview": preview.count, "older_than_days": spec.older_than_days, "limit": spec.limit})
            res = _apply_clean_trash_with_provider(provider, spec)
            audit_event("trash.clean.result", ok=res.ok, details={"deleted": res.deleted, "errors": len(res.errors)})
            res.count = preview.count
            return res
        except Exception as e:
            return CleanTrashResult(ok=False, error=redact_error_text(f"{type(e).__name__}: {e}"))
        finally:
            try:
                provider.close()
            except Exception:
                pass

def _clean_trash(args: argparse.Namespace, config_path: Path, *, always_prompt: bool = False) -> int:
    cfg = _load_or_init_config(config_path)
    provider = _make_provider(cfg)
    provider.authenticate()
    try:
        if not _supports_clean_trash(cfg, provider):
            _emit({"ok": False, "error": f"Permanent Trash cleaning is not supported by {cfg.provider.type}"}, as_json=args.json)
            return 2
        spec = _clean_trash_spec_from_args(args)
        older_than = spec.older_than_days
        sender = spec.sender
        limit = spec.limit
        preview = _preview_clean_trash_ids(provider, spec)
        if not preview:
            _emit({"ok": True, "preview": 0, "deleted": 0, "errors": []}, as_json=args.json)
            if not args.json:
                print("Trash is empty (no matching messages).")
            return 0
        if not args.json:
            print(f"Permanent deletion preview: {len(preview)} message(s) in Trash (cannot be undone).")
        if not getattr(args, "confirm_delete", False):
            if not always_prompt and not sys.stdin.isatty():
                _emit({"ok": False, "error": "Permanent delete requires interactive confirmation or --confirm-delete", "preview": len(preview)}, as_json=args.json)
                return 2
            try:
                confirm = input("Type DELETE to permanently empty Trash: ")
            except (EOFError, KeyboardInterrupt):
                print()
                return 130
            if confirm.strip() != "DELETE":
                if not args.json:
                    print("Cancelled.")
                return 0
        audit_event("trash.clean.start", details={"preview": len(preview), "older_than_days": older_than, "limit": limit})
        result = _delete_clean_trash(provider, spec)
    finally:
        try:
            provider.close()
        except Exception:
            pass
    ok = bool(result.get("ok"))
    audit_event("trash.clean.result", ok=ok, details={"deleted": result.get("deleted", 0), "errors": len(result.get("errors", []))})
    payload = {"ok": ok, "preview": len(preview), "deleted": result.get("deleted", 0), "errors": result.get("errors", [])}
    _emit(payload, as_json=args.json)
    return 0 if ok else 3


_CHAT_HELP = """\
Commands:
  <plain text>                 Add a triage instruction/policy for /classify (no reply writing)
  /classify                    Fetch and classify pending messages with current policy
  /review                      List pending actions (dry-run)
  /report                      Show classification summary
  /apply                       Apply pending mailbox actions (requires typing APPLY)
  /undo <run_id>               Undo a previous apply run
  /trash <category> [filters]  Plan trash (Gmail mailbox action at /apply; type APPLY to confirm)
  /archive <category> [filters] Plan archive (type APPLY to confirm)
  /tag <category> [filters]    Plan tag-only (y/N)
  /keep <category> [filters]   Plan keep/noop (y/N)
  filters: from:<text> subject:<text> newer-than:<days> older-than:<days> limit:<n>
  /clean-trash [opts]          Permanently empty Trash (type DELETE to confirm; irreversible)
                               opts: older-than <days>, from <sender>, limit <n>
  /policy                      Show current instructions and overrides
  /clear                       Clear instructions and overrides
  /help                        Show this help
  /exit                        Quit
"""


def _parse_clean_trash_args(text: str) -> argparse.Namespace:
    spec = parse_clean_trash_spec(text)
    argv: list[str] = []
    if spec.older_than_days is not None:
        argv += ["--older-than", str(spec.older_than_days)]
    if spec.sender is not None:
        argv += ["--sender", spec.sender]
    if spec.limit is not None:
        argv += ["--limit", str(spec.limit)]
    ns = _clean_trash_args_parser().parse_args(argv)
    ns.json = False
    ns.plain = True
    ns.quiet = False
    ns.verbose = False
    ns.no_color = True
    return ns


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
    if cfg.llm.provider in {"openai_compatible", "ollama_external"} and cfg.llm.model:
        model_status = f"Model: {cfg.llm.model}"
    else:
        model_status = "Model not configured"
    return f"{mail_status} | {model_status}"


def _run_chat(args: argparse.Namespace, config_path: Path) -> int:
    from .chat_repl import run_chat_repl
    runner = CliChatRunner(
        config_path=config_path,
        db_path=default_db_path(),
        json_output=bool(getattr(args, "json", False)),
        plain=bool(getattr(args, "plain", True)),
        quiet=bool(getattr(args, "quiet", False)),
        verbose=bool(getattr(args, "verbose", False)),
        no_color=bool(getattr(args, "no_color", True)),
        llm=getattr(args, "llm", None),
    )
    return run_chat_repl(
        runner,
        default_limit=getattr(args, "limit", None),
        on_connect=lambda **io: _connect(config_path, **io),
        on_login=lambda input_fn, output_fn, _password_fn: _login(
            config_path,
            input_fn=input_fn,
            output_fn=output_fn,
        ),
        use_tui=(
            sys.stdin.isatty()
            and sys.stdout.isatty()
            and not getattr(args, "plain", False)
            and not getattr(args, "no_color", False)
        ),
        status_text=_chat_status(config_path),
        status_provider=lambda: _chat_status(config_path),
    )

def main(argv: Sequence[str] | None = None, *, policy_text: str = "", overrides: Optional[dict] = None) -> int:
    parser = build_parser()
    raw = list(argv) if argv is not None else sys.argv[1:]
    args = parser.parse_args(argv)
    # Support both `mailer --json cmd` and `mailer cmd --json` regardless of argparse parent/subparser precedence.
    if "--json" in raw:
        args.json = True
    if "--plain" in raw:
        args.plain = True
    if "--no-color" in raw:
        args.no_color = True
    if "--quiet" in raw:
        args.quiet = True
    if "--verbose" in raw:
        args.verbose = True
    for _k in ("plain", "no_color", "json", "quiet", "verbose"):
        if not hasattr(args, _k):
            setattr(args, _k, False)

    if not args.command:
        if sys.stdin.isatty() and not args.json:
            args.command = "chat"
        else:
            parser.print_help()
            return 0

    config_path = default_config_path()
    try:
        if args.command == "connect":
            return _connect(config_path, json_output=args.json)

        if args.command == "login":
            return _login(config_path, json_output=args.json)

        if args.command == "init":
            if config_path.exists():
                cfg = load_config(config_path)
                force = bool(getattr(args, "force", False))
                if args.json or (not sys.stdin.isatty()):
                    if force:
                        cfg = AppConfig()
                        save_config(config_path, cfg)
                        _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Default config overwritten (--force)."}, as_json=args.json)
                        return 0
                    _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Config already exists; wizard skipped in non-interactive mode."}, as_json=args.json)
                    return 0
                print("mailer init")
                print("This tool classifies email and can propose/apply organization actions. It never deletes or sends mail.")
                print(f"Config exists: {config_path}")
                if force:
                    ans = "RESET"
                else:
                    print("Press Enter to keep existing config, or type RESET to overwrite with defaults:")
                    ans = input().strip().upper()
                if ans != "RESET":
                    _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Kept existing config."}, as_json=args.json)
                    return 0

            cfg = AppConfig()
            if args.json or (not sys.stdin.isatty()):
                save_config(config_path, cfg)
                _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Default config written (non-interactive). Run 'python -m mailer doctor --json' next."}, as_json=args.json)
                return 0

            print("mailer init")
            print("This tool classifies email and can propose/apply organization actions. It never deletes or sends mail.")
            provider = input("Provider [imap|gmail|graph]: ").strip().lower() or "imap"
            if provider not in {"imap", "gmail", "graph"}:
                print("Unknown provider; using imap.")
                provider = "imap"
            cfg.provider.type = provider
            cfg.provider.account_id = input("Account id [default]: ").strip() or "default"
            if provider == "imap":
                cfg.provider.host = input("IMAP host (e.g. imap.gmail.com): ").strip()
                cfg.provider.username = input("IMAP username/email: ").strip()
                cfg.provider.inbox_folder = input("Inbox folder [INBOX]: ").strip() or "INBOX"
                cfg.provider.archive_folder = input("Archive folder [Archive]: ").strip() or "Archive"
            elif provider == "gmail":
                cfg.provider.gmail_credentials_file = input("Gmail OAuth credentials.json path: ").strip()
                cfg.provider.gmail_token_file = input("Gmail token.json path: ").strip()
                cfg.provider.gmail_user_id = input("Gmail user id [me]: ").strip() or "me"
            elif provider == "graph":
                cfg.provider.graph_tenant_id = input("Graph tenant id [common]: ").strip() or "common"
                cfg.provider.graph_client_id = input("Graph client id: ").strip()
                cfg.provider.graph_token_file = input("Graph token cache path: ").strip()
                cfg.provider.graph_user_id = input("Graph user id [me]: ").strip() or "me"
            llm = input("LLM backend [mock/openai_compatible/ollama_external] (mock): ").strip() or "mock"
            if llm in {"mock", "openai_compatible", "ollama_external"}:
                cfg.llm.provider = "openai_compatible" if llm == "openai_compatible" else ("ollama_external" if llm == "ollama_external" else "openai_compatible")
            model = input("Model (blank for default/mock): ").strip()
            if model:
                cfg.llm.model = model
            base = input("LLM base URL [http://localhost:11434/v1]: ").strip()
            if base:
                cfg.llm.base_url = base
            print("Note: secrets are not stored in config. Set env mailer_IMAP_PASSWORD or use OS keyring service 'mailer'.")
            save_config(config_path, cfg)
            audit_event("init.config_written", ok=True, details={"provider": cfg.provider.type})
            _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Config written. Run 'python -m mailer doctor --json' next."}, as_json=args.json)
            return 0
        if args.command == "doctor":
            cfg_error = None
            try:
                cfg = load_config(config_path)
            except Exception as e:
                cfg = AppConfig()
                cfg_error = str(e)
            result = run_doctor(cfg)
            if cfg_error:
                result["checks"].insert(0, {"name": "config_load", "ok": False, "detail": cfg_error})
                result["ok"] = False
            if args.json:
                _emit(result, as_json=True)
            else:
                print(f"Doctor: {'ok' if result['ok'] else 'issues found'}")
                for c in result.get("checks", []):
                    mark = "OK" if c.get("ok") else "FAIL"
                    print(f"- [{mark}] {c.get('name')}: {c.get('detail')}")
                if not result["ok"]:
                    print("Hint: run 'python -m mailer init' to create/fix config.")
            return 0 if result["ok"] else 1

        if args.command == "classify":
            import uuid as _uuid
            cfg = _load_or_init_config(config_path)
            llm_name = args.llm or (
                cfg.llm.provider if cfg.llm.model and cfg.llm.provider in {"openai_compatible", "ollama_external"} else "mock"
            )
            run_id = getattr(args, "run_id", None) or str(_uuid.uuid4())
            if args.input_json:
                messages = _load_fixture_messages(Path(args.input_json), provider=cfg.provider.type, account_id=cfg.provider.account_id)
                if args.limit is not None:
                    messages = messages[: args.limit]
            else:
                messages = _fetch_provider_messages(cfg, args.limit)
            # Resume/idempotency: skip messages already classified unless explicitly requested.
            conn = connect(default_db_path())
            init_db(conn)
            original_total = len(messages)
            messages, skipped_existing = _filter_classify_messages(
                conn, cfg, messages,
                reclassify_unknown=bool(args.reclassify_unknown),
                reclassify_errors=bool(args.reclassify_errors),
            )
            conn.close()
            if not args.quiet and not args.json:
                print(f"Classify: {len(messages)} to process ({skipped_existing} skipped, {original_total} fetched)")

            if args.llm_model:
                cfg.llm.model = args.llm_model

            runtime_ctx = nullcontext(None)
            runtime_note = None
            if args.use_local_model:
                cleanup_stale_lockfiles()
                model = cfg.llm.model or "llama3.2"
                runtime = OllamaRuntime(
                    OllamaConfig(
                        ollama_path=args.ollama_path or "",
                        keep_alive="-1" if args.keep_model_loaded else "5m",
                    )
                )
                fits, mem_note = runtime.estimate_memory_fit(model)
                if not fits:
                    print(mem_note)
                    if not args.json:
                        print("Continuing anyway (decision 3A: warn only).")
                if not cfg.llm.model:
                    cfg.llm.model = model
                runtime_ctx = _ManagedRuntimeSession(runtime, model=model)

            with runtime_ctx as runtime_status:
                if runtime_status is not None:
                    cfg.llm.base_url = (runtime_status.endpoint or cfg.llm.base_url).rstrip("/") + "/v1"
                    if llm_name == "mock":
                        # allow explicit managed-mode smoke usage with mock classifier
                        pass
                    elif llm_name in {"openai_compatible", "ollama_external"}:
                        cfg.llm.provider = "ollama_managed" if runtime_status.managed else "ollama_external"
                    runtime_note = runtime_status.detail

                classifier = _make_classifier(cfg, llm_name, policy_text=policy_text)
                _emit_remote_notice(cfg, llm_name, as_json=args.json)
                def _progress(event, info):
                    if args.json or args.quiet or args.plain or (not sys.stdout.isatty()):
                        return
                    if event == "classify_batch_start":
                        total = info.get("total", 0)
                        done = min(info.get("offset", 0), total)
                        print(f"[classify] batch {done}/{total} ...")
                    elif event == "classify_batch_done":
                        print(f"[classify] done={info.get('classified',0)} errors={info.get('errors',0)} llm_calls={info.get('llm_calls',0)}")
                conn = connect(default_db_path())
                init_db(conn)
                try:
                    result = _run_classify_path(
                        conn=conn, cfg=cfg, messages=messages, classifier=classifier,
                        run_id=run_id, llm_label=llm_name, skipped_existing=skipped_existing,
                        fetched=original_total, progress=_progress, overrides=overrides, should_stop=None,
                    )
                finally:
                    conn.close()

            payload = {"ok": True, "run_id": result["run_id"], "counts": result["counts"] , "skipped_existing": skipped_existing, "fetched": original_total, "interrupted": bool(result.get("interrupted"))}
            if result.get("interrupted"):
                payload["resume_command"] = f"python -m mailer classify --run-id {result['run_id']}"
            if runtime_note:
                payload["local_model"] = runtime_note
            _emit(payload, as_json=args.json)
            return 130 if result.get("interrupted") else 0

        if args.command == "report":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            rows = list_messages_for_run_view(conn, cfg.provider.type, cfg.provider.account_id, limit=args.limit)
            conn.close()
            by_cat: dict[str, int] = {}
            by_action: dict[str, int] = {}
            for r in rows:
                cat = r.get("category") or "Unclassified"
                by_cat[cat] = by_cat.get(cat, 0) + 1
                act = r.get("intended_action") or "none"
                by_action[act] = by_action.get(act, 0) + 1
            summary = {
                "ok": True,
                "account": f"{cfg.provider.type}:{cfg.provider.account_id}",
                "total": len(rows),
                "by_category": dict(sorted(by_cat.items())),
                "by_action": dict(sorted(by_action.items())),
                "messages": rows,
            }
            if args.json:
                _emit(summary, as_json=True)
            else:
                if not args.plain:
                    print(f"Account: {summary['account']}")
                    print(f"Messages: {summary['total']}")
                for k, v in summary["by_category"].items():
                    print(("category." if not args.plain else "") + f"{k}: {v}")
                for k, v in summary["by_action"].items():
                    print(("action." if not args.plain else "") + f"{k}: {v}")
                if not args.quiet:
                    for r in rows[:10]:
                        if args.plain:
                            print(f"{r['message_id']}\t{r.get('category')}\t{r.get('intended_action')}\t{(r.get('subject') or '')}")
                        else:
                            print(f"- {r['message_id']}\t{r.get('category')}\t{r.get('intended_action')}\t{(r.get('subject') or '')[:60]}")
            return 0

        if args.command == "review":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            from .storage.db import list_pending_actions
            rows = list_pending_actions(conn, cfg.provider.type, cfg.provider.account_id, limit=args.limit)
            conn.close()
            if args.json:
                _emit({"ok": True, "messages": rows}, as_json=True)
            else:
                for r in rows:
                    subj = (r.get('subject') or '')
                    if not args.plain:
                        subj = subj[:60]
                    print(f"{r['message_id']}\t{r.get('category')}\t{r.get('confidence')}\t{r.get('intended_action')}\t{subj}")
                if not rows and not args.quiet:
                    print("No pending actions.")
            return 0

        if args.command == "explain":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            row = get_message(conn, cfg.provider.type, cfg.provider.account_id, args.message_id)
            conn.close()
            if not row:
                _emit({"ok": False, "error": "message not found", "message_id": args.message_id}, as_json=args.json)
                return 1
            if args.json:
                _emit({"ok": True, "message": row}, as_json=True)
            else:
                print(f"message_id: {row.get('message_id')}")
                print(f"category: {row.get('category')}")
                print(f"confidence: {row.get('confidence')}")
                print(f"intended_action: {row.get('intended_action')}")
                print(f"status: {row.get('status')}")
                print(f"reason: {row.get('reason')}")
                print(f"subject: {row.get('subject')}")
            return 0

        if args.command == "rules":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            rc = getattr(args, "rules_command", None)
            if rc in (None, "list"):
                rows = list_sender_rules(conn, cfg.provider.type, cfg.provider.account_id)
                conn.close()
                if args.json:
                    _emit({"ok": True, "rules": rows}, as_json=True)
                else:
                    for r in rows:
                        print(f"{r['sender_address']}\t{r['category']}\t{r.get('confidence')}\t{r.get('source')}")
                    if not rows:
                        print("No sender rules.")
                return 0
            if rc == "add":
                from .core.models import Category
                try:
                    cat = Category(args.category)
                except Exception:
                    conn.close()
                    _emit({"ok": False, "error": f"Unknown category: {args.category}"}, as_json=args.json)
                    return 2
                upsert_sender_rule(conn, provider=cfg.provider.type, account_id=cfg.provider.account_id, sender_address=args.sender, category=cat.value, confidence=float(args.confidence), evidence_count=1, source="manual")
                conn.commit()
                conn.close()
                _emit({"ok": True, "sender": args.sender.lower(), "category": cat.value}, as_json=args.json)
                return 0
            if rc == "remove":
                n = delete_sender_rule(conn, cfg.provider.type, cfg.provider.account_id, args.sender)
                conn.commit()
                conn.close()
                _emit({"ok": n > 0, "removed": n, "sender": args.sender.lower()}, as_json=args.json)
                return 0 if n > 0 else 1
            conn.close()
            _emit({"ok": False, "error": "Unknown rules subcommand"}, as_json=args.json)
            return 2

        if args.command == "accounts":
            cfg = _load_or_init_config(config_path)
            payload = {"ok": True, "accounts": [{"provider": cfg.provider.type, "account_id": cfg.provider.account_id, "username": cfg.provider.username, "host": cfg.provider.host}]}
            _emit(payload, as_json=args.json)
            return 0

        if args.command == "config":
            cfg = _load_or_init_config(config_path)
            if getattr(args, "action", "show") == "path":
                _emit({"ok": True, "config_path": str(config_path)}, as_json=args.json)
                return 0
            redacted = config_to_dict(cfg)
            _emit({"ok": True, "config_path": str(config_path), "config": redacted}, as_json=args.json)
            return 0

        if args.command == "chat":
            return _run_chat(args, config_path)

        if args.command == "trash":
            if args.trash_command == "clean":
                return _clean_trash(args, config_path)
            print("Usage: mailer trash clean [--older-than DAYS] [--sender S] [--limit N] [--confirm-delete]")
            return 2

        if args.command == "version":
            _emit({"ok": True, "version": __version__}, as_json=args.json)
            return 0

        if args.command == "apply":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            plan = plan_apply(conn, cfg=cfg, limit=args.limit)
            audit_event("apply.plan", details={"account": f"{cfg.provider.type}:{cfg.provider.account_id}", "planned": len(plan)})
            by_action: dict[str, int] = {}
            by_category: dict[str, int] = {}
            for p in plan:
                by_action[p["intended_action"]] = by_action.get(p["intended_action"], 0) + 1
                cat = p.get("category") or "Unknown"
                by_category[cat] = by_category.get(cat, 0) + 1
            summary = {
                "ok": True,
                "dry_run": False,
                "account": f"{cfg.provider.type}:{cfg.provider.account_id}",
                "tagging_mode": TAGGING_MODE,
                "planned": len(plan),
                "by_action": by_action,
                "by_category": by_category,
                "sample": [{"message_id": p.get("message_id"), "category": p.get("category"), "subject": p.get("subject")} for p in plan[:10]],
            }
            if not args.json and not args.quiet and plan:
                print(f"Apply plan: {len(plan)} action(s) for {summary['account']}")
                for k, v in by_action.items():
                    print(f"{('action.' if not args.plain else '')}{k}: {v}")
            if not plan:
                conn.close()
                _emit({**summary, "message": "No pending actions to apply."}, as_json=args.json)
                return 0

            if args.run_id:
                audit_event("apply.resume_requested", details={"run_id": args.run_id, "planned": len(plan)})
            audit_event("apply.confirmed", details={"run_id": args.run_id, "planned": len(plan), "by_action": by_action})

            confirmed = bool(args.confirm_apply or args.yes)
            if not confirmed:
                # Interactive confirmation requires typing APPLY.
                if args.json or (not sys.stdin.isatty()):
                    conn.close()
                    _emit({**summary, "ok": False, "error": "Refusing to apply without confirmation. Re-run with --confirm-apply after reviewing the plan."}, as_json=args.json)
                    return 2
                print("Apply confirmation")
                print(f"Account: {summary['account']}")
                print(f"Tagging mode: {summary['tagging_mode']}")
                print(f"Planned actions: {summary['planned']}")
                for k, v in by_action.items():
                    print(f"  action.{k}: {v}")
                for k, v in by_category.items():
                    print(f"  category.{k}: {v}")
                print("Sample:")
                for item in summary["sample"][:5]:
                    print(f"  - {item['message_id']}\t{item.get('category')}\t{(item.get('subject') or '')[:60]}")
                ans = input("Type APPLY to continue: ").strip()
                if ans != "APPLY":
                    conn.close()
                    _emit({"ok": False, "error": "Apply cancelled."}, as_json=args.json)
                    return 1

            provider = _make_provider(cfg)
            try:
                provider.authenticate()
                def _progress(event, info):
                    if args.json or args.quiet or args.plain or (not sys.stdout.isatty()):
                        return
                    if event == "apply_item_start":
                        print(f"[apply] {info.get('index',0)+1}/{info.get('total',0)} {info.get('message_id')}")
                    elif event == "apply_item_done":
                        print(f"[apply] {info.get('index',0)+1}/{info.get('total',0)} {info.get('message_id')} -> {info.get('status')}")
                audit_event("apply.start", details={"run_id": args.run_id, "planned": len(plan)})
                result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan, run_id=args.run_id, progress=_progress, should_stop=None)
            finally:
                try:
                    provider.close()
                except Exception:
                    pass
                conn.close()
            interrupted = bool(result.get("interrupted"))
            payload = {"ok": result["counts"]["errors"] == 0, **summary, **result, "undo_command": f"python -m mailer undo {result['run_id']}"}
            if interrupted:
                payload["ok"] = True
                payload["message"] = f"Interrupted. Resume with: python -m mailer apply --run-id {result['run_id']} --confirm-apply"
            audit_event("apply.result", ok=payload["ok"], details={"run_id": result["run_id"], "counts": result.get("counts", {}), "interrupted": interrupted})
            _emit(payload, as_json=args.json)
            if interrupted:
                return 130
            return 0 if result["counts"]["errors"] == 0 else 3

        if args.command == "undo":
            cfg = _load_or_init_config(config_path)
            provider = _make_provider(cfg)
            conn = connect(default_db_path())
            init_db(conn)
            try:
                provider.authenticate()
                audit_event("undo.start", details={"target_run_id": args.run_id})
                result = undo_run(conn=conn, cfg=cfg, provider=provider, run_id=args.run_id)
            finally:
                try:
                    provider.close()
                except Exception:
                    pass
                conn.close()
            ok = result["counts"]["errors"] == 0
            audit_event("undo.result", ok=ok, details={"run_id": result.get("run_id"), "target_run_id": result.get("target_run_id"), "counts": result.get("counts", {})})
            _emit({"ok": ok, **result}, as_json=args.json)
            return 0 if ok else 3

        audit_event("cli.unknown_command", ok=False, details={"command": args.command})
        print(f"{args.command}: not implemented yet")
        return 2
    except ConfigError as e:
        safe_error = redact_error_text(str(e))
        audit_event("cli.config_error", ok=False, details={"command": getattr(args, 'command', None), "error": safe_error})
        _emit({"ok": False, "error": safe_error, "config_path": str(config_path)}, as_json=getattr(args, 'json', False))
        return 2
    except KeyboardInterrupt:
        audit_event("cli.interrupted", ok=False, details={"command": getattr(args, 'command', None)})
        _emit({"ok": False, "error": "interrupted"}, as_json=getattr(args, 'json', False))
        return 130
    except Exception as e:
        safe_error = redact_error_text(f"{type(e).__name__}: {e}")
        audit_event("cli.error", ok=False, details={"command": getattr(args, 'command', None), "type": type(e).__name__, "error": safe_error})
        _emit({"ok": False, "error": safe_error}, as_json=getattr(args, 'json', False))
        return 1
