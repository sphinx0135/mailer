from __future__ import annotations

import argparse
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Sequence

from . import __version__
from .core.config import AppConfig, ConfigError, default_config_path, load_config, save_config
from .core.doctor import run_doctor
from .core.engine import classify_messages
from .core.models import NormalizedMessage
from .llm.mock import MockClassifier
from .llm.openai_compatible import OpenAICompatibleClassifier
from .runtime.ollama import OllamaConfig, OllamaRuntime, cleanup_stale_lockfiles
from .storage.db import connect, default_db_path, get_message, init_db, list_messages_for_run_view


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plain", action="store_true", help="Plain text output (no color/animation).")
    common.add_argument("--no-color", action="store_true", help="Disable color output.")
    common.add_argument("--json", action="store_true", help="Emit machine-readable JSON where supported.")
    common.add_argument("--quiet", action="store_true", help="Reduce non-essential output.")
    common.add_argument("--verbose", action="store_true", help="Increase diagnostic output.")

    parser = argparse.ArgumentParser(
        prog="mailer",
        description="Inbox triage CLI. See inboxtriage-spec.md.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command")
    sub.add_parser("init", help="Run setup wizard (not implemented yet).", parents=[common])
    sub.add_parser("doctor", help="Run diagnostics.", parents=[common])

    p_classify = sub.add_parser("classify", help="Classify messages (dry-run by default).", parents=[common])
    p_classify.add_argument("--limit", type=int, default=None, help="Max messages to process.")
    p_classify.add_argument("--input-json", help="Classify from a JSON fixture file (no mail provider calls).")
    p_classify.add_argument("--llm", choices=["mock", "openai_compatible", "ollama_external"], default="mock", help="Classifier backend.")
    p_classify.add_argument("--use-local-model", action="store_true", help="Start a session-scoped managed Ollama instance (stops on exit).")
    p_classify.add_argument("--llm-model", help="Model name (overrides config.llm.model for this command).")
    p_classify.add_argument("--ollama-path", help="Path to ollama binary for managed mode.")
    p_classify.add_argument("--keep-model-loaded", action="store_true", help="Keep managed Ollama model loaded after run (sets keep_alive).")
    p_classify.add_argument("--dry-run", action="store_true", help="Dry-run mode (default behavior).")

    p_review = sub.add_parser("review", help="Show pending classified actions.", parents=[common])
    p_review.add_argument("--limit", type=int, default=50)

    sub.add_parser("apply", help="Apply approved actions (not implemented yet).", parents=[common])

    p_report = sub.add_parser("report", help="Show latest run/message summary.", parents=[common])
    p_report.add_argument("--limit", type=int, default=50)

    sub.add_parser("undo", help="Undo a previous apply run (not implemented yet).", parents=[common])

    p_explain = sub.add_parser("explain", help="Explain a message classification.", parents=[common])
    p_explain.add_argument("message_id")

    return parser


def _emit(payload: dict, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for k, v in payload.items():
            print(f"{k}: {v}")


def _load_or_init_config(path: Path) -> AppConfig:
    if path.exists():
        return load_config(path)
    cfg = AppConfig()
    save_config(path, cfg)
    return cfg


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


def _make_classifier(cfg: AppConfig, name: str):
    if name == "mock":
        return MockClassifier(model=cfg.llm.model or "mock-model")
    if name in {"openai_compatible", "ollama_external"}:
        if not cfg.llm.model:
            raise ConfigError("llm.model is required for openai_compatible/ollama_external classifier")
        return OpenAICompatibleClassifier(cfg.llm)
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


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    config_path = default_config_path()
    try:
        if args.command == "init":
            cfg = _load_or_init_config(config_path)
            _emit({"ok": True, "config_path": str(config_path), "provider": cfg.provider.type, "note": "Wizard not implemented yet; wrote default config if missing."}, as_json=args.json)
            return 0
        if args.command == "doctor":
            cfg = _load_or_init_config(config_path)
            result = run_doctor(cfg)
            _emit(result, as_json=args.json)
            return 0 if result["ok"] else 1

        if args.command == "classify":
            cfg = _load_or_init_config(config_path)
            if not args.input_json:
                _emit({"ok": False, "error": "Phase 4 classify currently supports --input-json fixture mode only (provider fetch wiring comes next)."}, as_json=args.json)
                return 2
            messages = _load_fixture_messages(Path(args.input_json), provider=cfg.provider.type, account_id=cfg.provider.account_id)
            if args.limit is not None:
                messages = messages[: args.limit]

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

                classifier = _make_classifier(cfg, args.llm)
                conn = connect(default_db_path())
                init_db(conn)
                result = classify_messages(conn=conn, cfg=cfg, messages=messages, classifier=classifier, tagging_mode="folders", mode="classify-dry-run")
                conn.close()

            payload = {"ok": True, "run_id": result["run_id"], "counts": result["counts"]}
            if runtime_note:
                payload["local_model"] = runtime_note
            _emit(payload, as_json=args.json)
            return 0

        if args.command in {"report", "review"}:
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            rows = list_messages_for_run_view(conn, cfg.provider.type, cfg.provider.account_id, limit=args.limit)
            conn.close()
            if args.json:
                _emit({"ok": True, "messages": rows}, as_json=True)
            else:
                for r in rows:
                    print(f"{r['message_id']}\t{r.get('category')}\t{r.get('confidence')}\t{r.get('intended_action')}\t{(r.get('subject') or '')[:60]}")
                if not rows:
                    print("No messages found.")
            return 0

        if args.command == "explain":
            cfg = _load_or_init_config(config_path)
            conn = connect(default_db_path())
            init_db(conn)
            row = get_message(conn, cfg.provider.type, cfg.provider.account_id, args.message_id)
            conn.close()
            if not row:
                _emit({"ok": False, "error": "message not found"}, as_json=args.json)
                return 1
            _emit({"ok": True, "message": row}, as_json=args.json)
            return 0

        print(f"{args.command}: not implemented yet")
        return 2
    except ConfigError as e:
        _emit({"ok": False, "error": str(e), "config_path": str(config_path)}, as_json=args.json)
        return 2
    except KeyboardInterrupt:
        _emit({"ok": False, "error": "interrupted"}, as_json=args.json)
        return 130
