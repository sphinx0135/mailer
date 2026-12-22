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


def start_run(conn: sqlite3.Connection, *, run_id: str, provider: str, account_id: str, mode: str, config_snapshot: dict[str, Any]) -> None:
    conn.execute(
        """
        INSERT INTO runs(run_id, provider, account_id, mode, started_at, counts_json, config_snapshot_json)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (run_id, provider, account_id, mode, utc_now_iso(), dump_json({}), dump_json(config_snapshot)),
    )


def finish_run(conn: sqlite3.Connection, *, run_id: str, counts: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE runs SET ended_at=?, counts_json=? WHERE run_id=?",
        (utc_now_iso(), dump_json(counts), run_id),
    )


def upsert_message(conn: sqlite3.Connection, msg: dict[str, Any]) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO messages(
            provider, account_id, message_id, thread_id, sender_address, sender_name, subject, date,
            status, category, confidence, source, intended_action, model_used, error_text,
            folder, uidvalidity, current_location, unread, starred, important, created_at, updated_at
        ) VALUES (
            :provider, :account_id, :message_id, :thread_id, :sender_address, :sender_name, :subject, :date,
            :status, :category, :confidence, :source, :intended_action, :model_used, :error_text,
            :folder, :uidvalidity, :current_location, :unread, :starred, :important, :created_at, :updated_at
        )
        ON CONFLICT(provider, account_id, message_id) DO UPDATE SET
            thread_id=excluded.thread_id,
            sender_address=excluded.sender_address,
            sender_name=excluded.sender_name,
            subject=excluded.subject,
            date=excluded.date,
            status=excluded.status,
            category=excluded.category,
            confidence=excluded.confidence,
            source=excluded.source,
            intended_action=excluded.intended_action,
            model_used=excluded.model_used,
            error_text=excluded.error_text,
            folder=excluded.folder,
            uidvalidity=excluded.uidvalidity,
            current_location=excluded.current_location,
            unread=excluded.unread,
            starred=excluded.starred,
            important=excluded.important,
            updated_at=excluded.updated_at
        """,
        {**msg, "created_at": msg.get("created_at", now), "updated_at": now},
    )


def get_message(conn: sqlite3.Connection, provider: str, account_id: str, message_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM messages WHERE provider=? AND account_id=? AND message_id=?",
        (provider, account_id, message_id),
    ).fetchone()
    return dict(row) if row else None


def list_messages_for_run_view(conn: sqlite3.Connection, provider: str, account_id: str, limit: int = 50) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM messages WHERE provider=? AND account_id=?
        ORDER BY updated_at DESC LIMIT ?
        """,
        (provider, account_id, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def get_sender_rule(conn: sqlite3.Connection, provider: str, account_id: str, sender_address: str) -> Optional[dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM sender_rules WHERE provider=? AND account_id=? AND lower(sender_address)=lower(?)",
        (provider, account_id, sender_address),
    ).fetchone()
    return dict(row) if row else None


def upsert_sender_rule(
    conn: sqlite3.Connection,
    *,
    provider: str,
    account_id: str,
    sender_address: str,
    category: str,
    confidence: float,
    evidence_count: int,
    source: str,
) -> None:
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO sender_rules(provider, account_id, sender_address, category, confidence, evidence_count, source, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(provider, account_id, sender_address) DO UPDATE SET
            category=excluded.category,
            confidence=excluded.confidence,
            evidence_count=excluded.evidence_count,
            source=excluded.source,
            updated_at=excluded.updated_at
        """,
        (provider, account_id, sender_address.lower(), category, confidence, evidence_count, source, now, now),
    )


def list_pending_actions(conn: sqlite3.Connection, provider: str, account_id: str, *, limit: Optional[int] = None) -> list[dict[str, Any]]:
    sql = """
        SELECT * FROM messages
        WHERE provider=? AND account_id=? AND status='classified' AND intended_action IN ('tag_only','tag_and_archive','trash')
        ORDER BY updated_at DESC
    """
    params: list[Any] = [provider, account_id]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def mark_message_applied(conn: sqlite3.Connection, provider: str, account_id: str, message_id: str, *, after_location: Optional[str], intended_action: str) -> None:
    conn.execute(
        """
        UPDATE messages SET status='applied', current_location=COALESCE(?, current_location), intended_action=?, updated_at=?
        WHERE provider=? AND account_id=? AND message_id=?
        """,
        (after_location, intended_action, utc_now_iso(), provider, account_id, message_id),
    )


def mark_message_error(conn: sqlite3.Connection, provider: str, account_id: str, message_id: str, error_text: str) -> None:
    conn.execute(
        """
        UPDATE messages SET status='error', error_text=?, updated_at=?
        WHERE provider=? AND account_id=? AND message_id=?
        """,
        (error_text, utc_now_iso(), provider, account_id, message_id),
    )


def get_run(conn: sqlite3.Connection, run_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
    return dict(row) if row else None


def list_actions_for_run(conn: sqlite3.Connection, run_id: str) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM actions_log WHERE run_id=? ORDER BY id DESC", (run_id,)).fetchall()
    return [dict(r) for r in rows]


def get_latest_run(conn: sqlite3.Connection, provider: str, account_id: str) -> Optional[dict[str, Any]]:
    row = conn.execute(
        "SELECT * FROM runs WHERE provider=? AND account_id=? ORDER BY started_at DESC LIMIT 1",
        (provider, account_id),
    ).fetchone()
    return dict(row) if row else None

def list_sender_rules(conn: sqlite3.Connection, provider: str, account_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM sender_rules WHERE provider=? AND account_id=? ORDER BY sender_address ASC",
        (provider, account_id),
    ).fetchall()
    return [dict(r) for r in rows]


def delete_sender_rule(conn: sqlite3.Connection, provider: str, account_id: str, sender_address: str) -> int:
    cur = conn.execute(
        "DELETE FROM sender_rules WHERE provider=? AND account_id=? AND lower(sender_address)=lower(?)",
        (provider, account_id, sender_address),
    )
    return cur.rowcount
