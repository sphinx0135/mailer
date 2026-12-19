from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from . import __version__
from .core.config import AppConfig, ConfigError, default_config_path, load_config, save_config
from .core.doctor import run_doctor


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--plain", action="store_true", help="Plain text output (no color/animation).")
    common.add_argument("--no-color", action="store_true", help="Disable color output.")
    common.add_argument("--json", action="store_true", help="Emit machine-readable JSON where supported.")
    common.add_argument("--quiet", action="store_true", help="Reduce non-essential output.")
    common.add_argument("--verbose", action="store_true", help="Increase diagnostic output.")

    parser = argparse.ArgumentParser(
        prog="mailer",
        description="Inbox triage CLI (scaffold). See mailer-spec.md.",
        parents=[common],
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command")
    for name, help_text in [
        ("init", "Run setup wizard (not implemented yet)."),
        ("doctor", "Run diagnostics."),
        ("classify", "Classify messages (not implemented yet)."),
        ("review", "Review proposed actions (not implemented yet)."),
        ("apply", "Apply approved actions (not implemented yet)."),
        ("report", "Show run report (not implemented yet)."),
        ("undo", "Undo a previous apply run (not implemented yet)."),
        ("explain", "Explain a message classification (not implemented yet)."),
    ]:
        sub.add_parser(name, help=help_text, parents=[common])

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

        print(f"{args.command}: not implemented yet (Phase 1 scaffold)")
        return 2
    except ConfigError as e:
        _emit({"ok": False, "error": str(e), "config_path": str(config_path)}, as_json=args.json)
        return 2
    except KeyboardInterrupt:
        _emit({"ok": False, "error": "interrupted"}, as_json=args.json)
        return 130
