from __future__ import annotations

import os
from pathlib import Path

import pytest

ENV_DIRS = {
    "HOME": "home",
    "XDG_CONFIG_HOME": "xdgcfg",
    "XDG_STATE_HOME": "xdgstate",
    "APPDATA": "appdata",
    "LOCALAPPDATA": "localappdata",
}


def isolated_env(tmp_path: Path) -> dict[str, str]:
    """Return an environment with all config/state locations pointed at tmp_path."""
    env = os.environ.copy()
    for key, sub in ENV_DIRS.items():
        env[key] = str(tmp_path / sub)
    env["MAILER_AUDIT_LOG"] = str(tmp_path / "audit" / "audit.log.jsonl")
    return env


@pytest.fixture(autouse=True)
def isolated_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Isolate every test from real user config, state DB and audit logs."""
    for key, sub in ENV_DIRS.items():
        monkeypatch.setenv(key, str(tmp_path / sub))
    monkeypatch.setenv("MAILER_AUDIT_LOG", str(tmp_path / "audit" / "audit.log.jsonl"))
