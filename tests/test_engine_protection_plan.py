from pathlib import Path
import tempfile, os, json

from mailer.core.config import load_config
from mailer.core.engine import apply_planned_actions, plan_apply
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message


def _cfg():
    fd, name = tempfile.mkstemp(suffix='.json')
    os.close(fd)
    Path(name).write_text('{}', encoding='utf-8')
    cfg = load_config(Path(name))
    try:
        os.remove(name)
    except Exception:
        pass
    return cfg


def _seed(conn, cfg, message_id, category, *, starred=False, important=None, status="classified", intended_action="tag_only"):
    upsert_message(conn, {
        "provider": cfg.provider.type,
        "account_id": cfg.provider.account_id,
        "message_id": message_id,
        "thread_id": None,
        "sender_address": "x@example.com",
        "sender_name": "X",
        "subject": "s",
        "date": None,
        "status": status,
        "category": category,
        "confidence": 0.9,
        "source": "llm",
        "intended_action": intended_action,
        "model_used": "mock",
        "error_text": None,
        "folder": "INBOX",
        "uidvalidity": 1,
        "current_location": f"INBOX:{message_id}",
        "unread": 1,
        "starred": int(bool(starred)),
        "important": None if important is None else int(bool(important)),
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    })


def test_plan_apply_downgrades_legacy_protected_archive_row(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    # Simulate legacy row planned before Phase A: Personal + tag_and_archive
    _seed(conn, cfg, "personal", "Personal", intended_action="tag_and_archive")
    _seed(conn, cfg, "promo", "Promotions", intended_action="tag_and_archive")
    conn.commit()

    plan = plan_apply(conn, cfg=cfg)
    by_id = {p["message_id"]: p for p in plan}

    # Protected row downgraded to tag-only/noop (folders fallback => noop) and not planned as archive
    assert by_id["personal"]["intended_action"] == "noop"
    assert by_id["personal"].get("destination_folder") is None
    # Unprotected still archive
    assert by_id["promo"]["intended_action"] == "tag_and_archive"
    assert by_id["promo"].get("destination_folder") == "AI/Promotions"

    # DB row updated to match downgrade (stable)
    row = conn.execute("SELECT intended_action FROM messages WHERE message_id='personal'").fetchone()
    assert row["intended_action"] == "noop"


def test_plan_apply_downgrades_protected_trash_and_reports_downgraded(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    _seed(conn, cfg, "personal", "Personal", intended_action="trash")
    _seed(conn, cfg, "starred", "Promotions", starred=True, intended_action="trash")
    _seed(conn, cfg, "important", "Promotions", important=True, intended_action="trash")
    _seed(conn, cfg, "unknown", "Unknown", intended_action="trash")
    _seed(conn, cfg, "missing_cat", None, intended_action="trash")
    _seed(conn, cfg, "invalid_cat", "NotARealCategory", intended_action="trash")
    _seed(conn, cfg, "promo", "Promotions", intended_action="trash")
    conn.commit()

    plan = plan_apply(conn, cfg=cfg)
    by_id = {p["message_id"]: p for p in plan}

    for mid in ["personal", "starred", "important", "unknown", "missing_cat", "invalid_cat"]:
        assert by_id[mid]["intended_action"] == "noop", mid
        assert by_id[mid].get("downgraded_protected") is True, mid
    assert by_id["promo"]["intended_action"] == "trash"
    assert by_id["promo"].get("downgraded_protected") is not True

    # downgraded rows are no longer pending trash/archive; plan_apply should not return them as move actions
    # (they may be returned as noop or omitted depending on implementation; either is fine as long as not move)
    assert all(p["intended_action"] not in {"trash", "tag_and_archive"} for p in plan if p["message_id"] != "promo")


def test_plan_apply_downgrade_stable_no_provider_archive(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    _seed(conn, cfg, "personal", "Personal", intended_action="tag_and_archive")
    conn.commit()

    class FakeProvider:
        provider_name = 'imap'
        def __init__(self):
            self.calls = []
        def ensure_tag_destinations(self, categories):
            return {c: f"AI/{c}" for c in categories}
        def apply_action(self, request):
            self.calls.append(request)
            from mailer.core.contracts import ApplyActionResult
            return ApplyActionResult(message_id=request.message.message_id, ok=True, before_location='INBOX', after_location='INBOX')

    provider = FakeProvider()
    plan = plan_apply(conn, cfg=cfg)
    result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan)
    # downgraded row must not be sent to provider as archive
    assert all(r.intended_action.value != 'tag_and_archive' for r in provider.calls)
    assert result["counts"]["applied"] == 0 or all(p["message_id"] != "personal" or p["intended_action"] != "tag_and_archive" for p in plan)
