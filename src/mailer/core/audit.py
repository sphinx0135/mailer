from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .config import default_state_dir
from .models import utc_now_iso


def default_audit_log_path() -> Path:
    import os
    override = os.environ.get("MAILER_AUDIT_LOG")
    if override:
        return Path(override)
    return default_state_dir() / "audit.log.jsonl"


def audit_event(event: str, *, ok: bool | None = None, details: dict[str, Any] | None = None, path: Path | None = None) -> None:
    # Never include secrets or message content. Callers must pass redacted/safe details only.
    payload: dict[str, Any] = {"ts": utc_now_iso(), "event": event}
    if ok is not None:
        payload["ok"] = ok
    if details:
        payload["details"] = details
    target = path or default_audit_log_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, sort_keys=True) + "\n")
