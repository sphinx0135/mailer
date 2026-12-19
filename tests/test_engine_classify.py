import json
from pathlib import Path

from mailer.core.config import AppConfig
from mailer.core.engine import classify_messages
from mailer.core.models import Category, NormalizedMessage
from mailer.llm.mock import MockClassifier
from mailer.storage.db import connect, init_db


def _load_msgs():
    data = json.loads(Path("tests/fixtures/sample_messages.json").read_text(encoding="utf-8"))
    msgs = []
    for item in data:
        msgs.append(NormalizedMessage(provider="imap", account_id="default", **item))
    return msgs


def test_classify_messages_dry_run_persists_results(tmp_path):
    cfg = AppConfig()
    cfg.llm.messages_per_call = 2
    conn = connect(tmp_path / "state.db")
    init_db(conn)

    result = classify_messages(conn=conn, cfg=cfg, messages=_load_msgs(), classifier=MockClassifier(), tagging_mode="folders")
    conn.commit()

    assert result["counts"]["total"] == 5
    assert result["counts"]["classified"] == 5
    assert result["counts"]["llm_calls"] >= 1

    rows = conn.execute("SELECT message_id, category, status, intended_action FROM messages ORDER BY message_id").fetchall()
    by_id = {r["message_id"]: r for r in rows}
    assert by_id["m1"]["category"] in {Category.FINANCE.value, Category.UNKNOWN.value}
    assert by_id["m2"]["category"] == Category.PROMOTIONS.value
    assert by_id["m2"]["intended_action"] == "tag_and_archive"
    assert by_id["m3"]["status"] == "classified"
    conn.close()
