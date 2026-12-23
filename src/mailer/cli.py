from __future__ import annotations

import argparse
import json
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Optional, Sequence

from . import __version__
from .core.config import AppConfig, ConfigError, config_to_dict, default_config_path, load_config, save_config
from .core.audit import audit_event
from .core.doctor import run_doctor
from .core.engine import apply_chat_overrides, apply_planned_actions, classify_messages, plan_apply, preview_chat_overrides, undo_run
from .core.models import NormalizedMessage
from .core.chat import ChatPolicy, parse_action_command, parse_chat_input
from .core.models import IntendedAction
from .llm.mock import MockClassifier
from .llm.openai_compatible import OpenAICompatibleClassifier
from .runtime.ollama import OllamaConfig, OllamaRuntime, cleanup_stale_lockfiles
from .providers.imap import IMAPConfig, IMAPProvider
from .core.secrets import get_secret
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
    sub.add_parser("doctor", help="Run diagnostics.", parents=[common])

    p_classify = sub.add_parser("classify", help="Classify messages (dry-run by default).", parents=[common])
    p_classify.add_argument("--limit", type=int, default=None, help="Max messages to process.")
    p_classify.add_argument("--input-json", help="Classify from a JSON fixture file (no mail provider calls).")
    p_classify.add_argument("--llm", choices=["mock", "openai_compatible", "ollama_external"], default="mock", help="Classifier backend.")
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
    p_chat.add_argument("--llm", choices=["mock", "openai_compatible", "ollama_external"], default="mock", help="Classifier backend for /classify.")
    p_trash = sub.add_parser("trash", help="Manage provider Trash.", parents=[common])
    trash_sub = p_trash.add_subparsers(dest="trash_command")
    p_trash_clean = trash_sub.add_parser("clean", help="Permanently delete messages already in Trash.", parents=[common])
    p_trash_clean.add_argument("--older-than", type=int, default=None, metavar="DAYS", help="Only delete Trash items older than DAYS.")
    p_trash_clean.add_argument("--sender", default=None, help="Only delete Trash items from this sender.")
    p_trash_clean.add_argument("--limit", type=int, default=None, help="Max Trash items to delete.")
    p_trash_clean.add_argument("--confirm-delete", action="store_true", help="Confirm permanent deletion without an interactive prompt.")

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


def _clean_trash(args: argparse.Namespace, config_path: Path, *, always_prompt: bool = False) -> int:
    cfg = _load_or_init_config(config_path)
    provider = _make_provider(cfg)
    provider.authenticate()
    try:
        caps = provider.declare_capabilities()
        if not caps.supports_permanent_delete or not hasattr(provider, "list_trash_ids") or not hasattr(provider, "empty_trash"):
            _emit({"ok": False, "error": f"Permanent Trash cleaning is not supported by {cfg.provider.type}"}, as_json=args.json)
            return 2
        older_than = getattr(args, "older_than", None)
        sender = getattr(args, "sender", None)
        limit = getattr(args, "limit", None)
        preview = provider.list_trash_ids(older_than_days=older_than, sender=sender, limit=limit)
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
        result = provider.empty_trash(older_than_days=older_than, sender=sender, limit=limit)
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
    ns = argparse.Namespace(
        older_than=None, sender=None, limit=None, confirm_delete=False,
        json=False, plain=True, quiet=False, verbose=False, no_color=True,
    )
    tokens = text.split()
    i = 0
    while i < len(tokens):
        key = tokens[i].lower()
        if key in {"older-than", "limit", "from", "sender"}:
            if i + 1 >= len(tokens):
                raise ValueError(f"Missing value for {key}")
            value = tokens[i + 1]
            try:
                if key == "older-than":
                    ns.older_than = int(value)
                elif key == "limit":
                    ns.limit = int(value)
                else:
                    ns.sender = value
            except ValueError:
                raise ValueError(f"Invalid value for {key}: {value}")
            i += 2
        else:
            raise ValueError("Usage: /clean-trash [older-than <days>] [from <sender>] [limit <n>]")
    return ns


def _run_chat(args: argparse.Namespace, config_path: Path) -> int:
    policy = ChatPolicy()
    base_argv = ["--plain"]
    print("mailer chat - type /help for commands, /exit to quit")

    while True:
        try:
            line = input("mailer> ")
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print()
            return 130

        cmd = parse_chat_input(line)
        kind = cmd.kind
        if kind == "empty":
            continue
        if kind == "exit":
            return 0
        if kind == "help":
            print(_CHAT_HELP, end="")
            continue
        if kind == "instruction":
            policy.add_instruction(cmd.arg)
            print(f"Instruction added ({len(policy.instructions)} total).")
            continue
        if kind == "policy":
            if not policy.instructions and not policy.overrides:
                print("No instructions or overrides in this session.")
            else:
                for text in policy.instructions:
                    print(f"instruction: {text}")
                for cat, action in sorted(policy.overrides.items(), key=lambda kv: kv[0].value):
                    print(f"override: {cat.value} -> {action.value}")
            continue
        if kind == "clear":
            policy.clear()
            print("Session policy cleared.")
            continue
        if kind == "set_action":
            try:
                action, filters = parse_action_command(cmd.arg)
            except ValueError as e:
                print(str(e))
                continue
            try:
                cfg = _load_or_init_config(config_path)
            except ConfigError as e:
                print(f"Config error: {e}")
                continue
            conn = connect(default_db_path())
            init_db(conn)
            try:
                from .core.engine import preview_chat_overrides
                preview = preview_chat_overrides(conn, cfg=cfg, action=action, filters=filters)
                counts = preview["counts"]
                selected_ids = preview["selected_ids"]
                if filters.is_filtered:
                    print(
                        f"Preview ({filters.describe()} -> {action.value}): "
                        f"matched={counts['matched']} protected={counts['protected']} unchanged={counts['unchanged']} "
                        f"missing_date={counts['missing_date']} eligible={counts['eligible']}"
                    )
                    if counts.get("limited", 0) > 0 and filters.limit is not None:
                        print(f"limited to {counts['selected']} of {counts['eligible']}")
                    if counts["eligible"] == 0:
                        print("No eligible messages to update.")
                        continue
                    print("Plan only: nothing in the mailbox changes until /apply.")
                    if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE}:
                        prompt = f"Type APPLY to rewrite {counts['selected']} message(s): "
                        confirm = input(prompt).strip()
                        if confirm != "APPLY":
                            print("Aborted. No changes made.")
                            continue
                    else:
                        confirm = input(f"Rewrite {counts['selected']} message(s)? [y/N]: ").strip().lower()
                        if confirm not in {"y", "yes"}:
                            print("Aborted. No changes made.")
                            continue
                    apply_counts = apply_chat_overrides(
                        conn,
                        cfg=cfg,
                        overrides={filters.category: action},
                        selected_ids=selected_ids,
                    )
                    audit_event("chat.override", details={
                        "action": action.value,
                        "category": filters.category.value,
                        "filters": filters.as_dict(),
                        "counts": {k: int(v) for k, v in counts.items()},
                    })
                    print(
                        f"{filters.category.value} -> {action.value}: {apply_counts['updated']} pending message(s) updated"
                        + (f", {counts['protected']} protected" if counts["protected"] else "")
                        + (f", {counts['unchanged']} unchanged" if counts["unchanged"] else "")
                        + (f", {counts['missing_date']} missing-date excluded" if counts["missing_date"] else "")
                    )
                else:
                    if counts["eligible"] == 0:
                        print(
                            f"{filters.category.value} -> {action.value}: 0 pending message(s) updated"
                            + (f", {counts['protected']} protected" if counts["protected"] else "")
                            + (f", {counts['unchanged']} unchanged" if counts["unchanged"] else "")
                        )
                        continue
                    if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE}:
                        prompt = f"Type APPLY to rewrite {counts['eligible']} message(s) ({filters.category.value} -> {action.value}): "
                        confirm = input(prompt).strip()
                        if confirm != "APPLY":
                            print("Aborted. No changes made.")
                            continue
                    else:
                        confirm = input(f"Rewrite {counts['eligible']} message(s) ({filters.category.value} -> {action.value})? [y/N]: ").strip().lower()
                        if confirm not in {"y", "yes"}:
                            print("Aborted. No changes made.")
                            continue
                    policy.set_override(filters.category, action)
                    apply_counts = apply_chat_overrides(conn, cfg=cfg, overrides={filters.category: action})
                    audit_event("chat.override", details={
                        "action": action.value,
                        "category": filters.category.value,
                        "filters": {},
                        "counts": {"matched": counts["matched"], "protected": counts["protected"], "unchanged": counts["unchanged"], "eligible": counts["eligible"], "updated": apply_counts["updated"]},
                    })
                    print(
                        f"{filters.category.value} -> {action.value}: {apply_counts['updated']} pending message(s) updated"
                        + (f", {counts['protected']} protected" if counts["protected"] else "")
                        + (f", {counts['unchanged']} unchanged" if counts["unchanged"] else "")
                    )
            finally:
                conn.close()
            if action.value == "trash":
                print("Gmail Trash is soft-delete (reversible with /undo); run /review then /apply.")
            continue
        if kind == "clean_trash":
            try:
                clean_args = _parse_clean_trash_args(cmd.arg)
            except ValueError as e:
                print(str(e))
                continue
            try:
                rc = _clean_trash(clean_args, config_path, always_prompt=True)
            except ConfigError as e:
                print(f"Config error: {e}")
                continue
            if rc == 130:
                return 130
            continue
        if kind == "unknown":
            print(f"Unknown command: {cmd.arg} (type /help)")
            continue

        if kind == "classify":
            rc = main(
                base_argv + ["classify", "--llm", args.llm] + (["--limit", str(args.limit)] if args.limit is not None else []),
                policy_text=policy.prompt_text(),
                overrides=policy.overrides or None,
            )
            if rc == 130:
                return 130
            continue
        if kind == "review":
            main(base_argv + ["review"] + (["--limit", str(args.limit)] if args.limit is not None else []))
            continue
        if kind == "report":
            main(base_argv + ["report"] + (["--limit", str(args.limit)] if args.limit is not None else []))
            continue
        if kind == "apply":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            pending = plan_apply(conn, cfg=cfg, limit=args.limit)
            conn.close()
            if not pending:
                print("No pending actions.")
                continue
            trash_count = sum(1 for p in pending if p.get("intended_action") == "trash")
            prompt = f"Apply {len(pending)} action(s)"
            if trash_count:
                prompt += f" ({trash_count} to Gmail Trash)"
            print(prompt + "? type APPLY to confirm:")
            try:
                confirm = input("confirm> ")
            except (EOFError, KeyboardInterrupt):
                print()
                continue
            if confirm.strip() != "APPLY":
                print("Cancelled.")
                continue
            main(base_argv + ["apply", "--confirm-apply"] + (["--limit", str(args.limit)] if args.limit is not None else []))
            continue
        if kind == "undo":
            if not cmd.arg:
                print("Usage: /undo <run_id>")
                continue
            main(base_argv + ["undo", cmd.arg])
            continue
    return 0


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
        parser.print_help()
        return 0

    config_path = default_config_path()
    try:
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
            run_id = getattr(args, "run_id", None) or str(_uuid.uuid4())
            if args.input_json:
                messages = _load_fixture_messages(Path(args.input_json), provider=cfg.provider.type, account_id=cfg.provider.account_id)
                if args.limit is not None:
                    messages = messages[: args.limit]
            else:
                provider_obj = _make_provider(cfg)
                from .core.contracts import TargetFilter
                provider_obj.authenticate()
                try:
                    page = provider_obj.list_targets(TargetFilter(mailbox=cfg.provider.inbox_folder, unread_only=True, max_messages=args.limit))
                    messages = provider_obj.fetch_summaries(page.message_ids)
                finally:
                    try:
                        provider_obj.close()
                    except Exception:
                        pass
            # Resume/idempotency: skip messages already classified unless explicitly requested.
            conn = connect(default_db_path())
            init_db(conn)
            original_total = len(messages)
            filtered = []
            skipped_existing = 0
            for m in messages:
                row = get_message(conn, cfg.provider.type, cfg.provider.account_id, m.message_id)
                if row and row.get("status") == "classified":
                    is_unknown = (row.get("category") or "").lower() == "unknown"
                    is_error = (row.get("status") or "").lower() == "error"
                    wants = (args.reclassify_unknown and is_unknown) or (args.reclassify_errors and is_error)
                    if wants:
                        filtered.append(m)
                    else:
                        skipped_existing += 1
                else:
                    # include pending/error/unseen rows when explicitly requested or never classified
                    if row and row.get("status") == "error" and not args.reclassify_errors:
                        skipped_existing += 1
                    else:
                        filtered.append(m)
            messages = filtered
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
                    if args.llm in {"mock"}:
                        # allow explicit managed-mode smoke usage with mock classifier
                        pass
                    elif args.llm in {"openai_compatible", "ollama_external"}:
                        cfg.llm.provider = "ollama_managed" if runtime_status.managed else "ollama_external"
                    runtime_note = runtime_status.detail

                classifier = _make_classifier(cfg, args.llm, policy_text=policy_text)
                conn = connect(default_db_path())
                init_db(conn)
                audit_event("classify.start", details={"run_id": run_id, "total": len(messages), "skipped_existing": skipped_existing, "fetched": original_total, "llm": args.llm})
                def _progress(event, info):
                    if args.json or args.quiet or args.plain or (not sys.stdout.isatty()):
                        return
                    if event == "classify_batch_start":
                        total = info.get("total", 0)
                        done = min(info.get("offset", 0), total)
                        print(f"[classify] batch {done}/{total} ...")
                    elif event == "classify_batch_done":
                        print(f"[classify] done={info.get('classified',0)} errors={info.get('errors',0)} llm_calls={info.get('llm_calls',0)}")
                result = classify_messages(conn=conn, cfg=cfg, messages=messages, classifier=classifier, tagging_mode="folders", mode="classify-dry-run", run_id=run_id, progress=_progress, overrides=overrides)
                conn.close()

            payload = {"ok": not result.get("interrupted"), "run_id": result["run_id"], "counts": result["counts"] , "skipped_existing": skipped_existing, "fetched": original_total, "interrupted": bool(result.get("interrupted"))}
            if result.get("interrupted"):
                payload["resume_command"] = f"python -m mailer classify --run-id {result['run_id']}"
            if runtime_note:
                payload["local_model"] = runtime_note
            audit_event("classify.result", ok=payload["ok"], details={"run_id": result["run_id"], "counts": result.get("counts", {}), "interrupted": bool(result.get("interrupted")), "skipped_existing": skipped_existing})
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
                "tagging_mode": "folders",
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
                result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan, run_id=args.run_id, progress=_progress)
            finally:
                try:
                    provider.close()
                except Exception:
                    pass
                conn.close()
            payload = {"ok": result["counts"]["errors"] == 0 and not result.get("interrupted"), **summary, **result, "undo_command": f"python -m mailer undo {result['run_id']}"}
            if result.get("interrupted"):
                payload["message"] = f"Interrupted. Resume with: python -m mailer apply --run-id {result['run_id']} --confirm-apply"
            audit_event("apply.result", ok=payload["ok"], details={"run_id": result["run_id"], "counts": result.get("counts", {}), "interrupted": bool(result.get("interrupted"))})
            _emit(payload, as_json=args.json)
            if result.get("interrupted"):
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
        audit_event("cli.config_error", ok=False, details={"command": getattr(args, 'command', None), "error": str(e)[:200]})
        _emit({"ok": False, "error": str(e), "config_path": str(config_path)}, as_json=getattr(args, 'json', False))
        return 2
    except KeyboardInterrupt:
        audit_event("cli.interrupted", ok=False, details={"command": getattr(args, 'command', None)})
        _emit({"ok": False, "error": "interrupted"}, as_json=getattr(args, 'json', False))
        return 130
    except Exception as e:
        audit_event("cli.error", ok=False, details={"command": getattr(args, 'command', None), "type": type(e).__name__, "error": str(e)[:200]})
        _emit({"ok": False, "error": f"{type(e).__name__}: {e}"}, as_json=getattr(args, 'json', False))
        return 1
