from pathlib import Path

from inboxtriage.storage.db import connect, init_db, upsert_account


def test_init_db_and_upsert_account(tmp_path: Path):
    db = tmp_path / "state.sqlite3"
    conn = connect(db)
    init_db(conn)
    upsert_account(conn, "imap", "acct1", {"supports_archive_semantics": True})
    conn.commit()
    row = conn.execute("SELECT provider, account_id FROM accounts").fetchone()
    assert row["provider"] == "imap"
    assert row["account_id"] == "acct1"
    conn.close()
