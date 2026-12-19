from __future__ import annotations

import argparse
from typing import Sequence

from . import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="inboxtriage",
        description="Inbox triage CLI (scaffold). See inboxtriage-spec.md.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--plain", action="store_true", help="Plain text output (no color/animation).")
    parser.add_argument("--no-color", action="store_true", help="Disable color output.")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON where supported.")
    parser.add_argument("--quiet", action="store_true", help="Reduce non-essential output.")
    parser.add_argument("--verbose", action="store_true", help="Increase diagnostic output.")

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("init", help="Run setup wizard (not implemented yet).")
    sub.add_parser("doctor", help="Run diagnostics (not implemented yet).")
    sub.add_parser("classify", help="Classify messages (not implemented yet).")
    sub.add_parser("review", help="Review proposed actions (not implemented yet).")
    sub.add_parser("apply", help="Apply approved actions (not implemented yet).")
    sub.add_parser("report", help="Show run report (not implemented yet).")
    sub.add_parser("undo", help="Undo a previous apply run (not implemented yet).")
    sub.add_parser("explain", help="Explain a message classification (not implemented yet).")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    print(f"{args.command}: not implemented yet (Phase 1 scaffold)")
    return 2
