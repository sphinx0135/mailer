from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Iterable, Optional

from ..core.config import default_state_dir
from ..core.models import utc_now_iso

SCHEMA_VERSION = 1

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    provider TEXT NOT NULL,
    account_id TEXT NOT NULL,
    capabilities_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, account_id)
);

CREATE TABLE IF NOT EXISTS messages (
    provider TEXT NOT NULL,
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    thread_id TEXT,
    sender_address TEXT,
    sender_name TEXT,
    subject TEXT,
    date TEXT,
    status TEXT NOT NULL,
    category TEXT,
    confidence REAL,
    source TEXT,
    intended_action TEXT,
    model_used TEXT,
    error_text TEXT,
    folder TEXT,
    uidvalidity INTEGER,
    current_location TEXT,
    unread INTEGER,
    starred INTEGER,
    important INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, account_id, message_id)
);

CREATE TABLE IF NOT EXISTS sender_rules (
    provider TEXT NOT NULL,
    account_id TEXT NOT NULL,
    sender_address TEXT NOT NULL,
    category TEXT NOT NULL,
    confidence REAL NOT NULL,
    evidence_count INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (provider, account_id, sender_address)
);

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    account_id TEXT NOT NULL,
    mode TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    counts_json TEXT NOT NULL DEFAULT '{}',
    config_snapshot_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS actions_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    account_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    before_location TEXT,
    after_location TEXT,
    before_tags_json TEXT NOT NULL DEFAULT '[]',
    after_tags_json TEXT NOT NULL DEFAULT '[]',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_status ON messages(provider, account_id, status);
CREATE INDEX IF NOT EXISTS idx_actions_run ON actions_log(run_id);
"""


def default_db_path() -> Path:
    return default_state_dir() / "state.sqlite3"


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_SQL)
    row = conn.execute("SELECT version FROM schema_version LIMIT 1").fetchone()
    if row is None:
        conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
    conn.commit()


def dump_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def load_json(value: Optional[str], default: Any) -> Any:
    if not value:
        return default
    return json.loads(value)


def upsert_account(conn: sqlite3.Connection, provider: str, account_id: str, capabilities: dict[str, Any]) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO accounts(provider, account_id, capabilities_json, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(provider, account_id) DO UPDATE SET
            capabilities_json=excluded.capabilities_json,
            updated_at=excluded.updated_at
        """,
        (provider, account_id, dump_json(capabilities), now, now),
    )


def record_action(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    provider: str,
    account_id: str,
    message_id: str,
    action_type: str,
    before_location: Optional[str],
    after_location: Optional[str],
    before_tags: Iterable[str],
    after_tags: Iterable[str],
    details: Optional[dict[str, Any]] = None,
) -> None:
    conn.execute(
        """
        INSERT INTO actions_log(
            run_id, provider, account_id, message_id, action_type,
            before_location, after_location, before_tags_json, after_tags_json, details_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            provider,
            account_id,
            message_id,
            action_type,
            before_location,
            after_location,
            dump_json(list(before_tags)),
            dump_json(list(after_tags)),
            dump_json(details or {}),
            utc_now_iso(),
        ),
    )
