from pathlib import Path

from mailer.core.config import load_config
from mailer.core.engine import apply_chat_overrides, apply_planned_actions, compute_intended_action, plan_apply
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, list_actions_for_run, upsert_message


def _cfg():
    # load_config expects a path; use default path resolution by passing a non-existent path is not supported.
    # Construct via load_config on a missing file? No. Use internal default by reading defaults.
    from mailer.core.config import default_config_path, load_config as _load
    # safest: load from a temp config written by default logic is overkill; use load_config with a real path
    # but easier: build from known defaults
    import json, tempfile, os
    fd, name = tempfile.mkstemp(suffix='.json')
    os.close(fd)
    Path(name).write_text('{}', encoding='utf-8')
    cfg = _load(Path(name))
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


def test_engine_never_plans_move_for_protected_even_with_override():
    cfg = _cfg()
    for cat in [Category.NEEDS_ACTION, Category.PERSONAL, Category.UNKNOWN]:
        assert compute_intended_action(cfg, cat, tagging_mode="folders", overrides={cat: IntendedAction.TRASH}) == IntendedAction.NOOP
        assert compute_intended_action(cfg, cat, tagging_mode="folders", overrides={cat: IntendedAction.TAG_AND_ARCHIVE}) == IntendedAction.NOOP


def test_engine_protected_flags_block_move():
    cfg = _cfg()
    # folders can't tag-only; protected means no move
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="folders", starred=True, overrides={Category.PROMOTIONS: IntendedAction.TRASH}) == IntendedAction.NOOP
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="native_tags", important=True, overrides={Category.PROMOTIONS: IntendedAction.TAG_AND_ARCHIVE}) == IntendedAction.TAG_ONLY
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="native_tags", starred=True, overrides={Category.PROMOTIONS: IntendedAction.TRASH}) == IntendedAction.TAG_ONLY


def test_engine_unprotected_override_still_applies():
    cfg = _cfg()
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="folders", overrides={Category.PROMOTIONS: IntendedAction.TRASH}) == IntendedAction.TRASH
    assert compute_intended_action(cfg, Category.NEWSLETTERS, tagging_mode="folders", overrides={Category.NEWSLETTERS: IntendedAction.TAG_AND_ARCHIVE}) == IntendedAction.TAG_AND_ARCHIVE


def test_apply_chat_overrides_skips_protected_and_moves_unprotected(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    _seed(conn, cfg, "promo", "Promotions")
    _seed(conn, cfg, "personal", "Personal")
    _seed(conn, cfg, "starred", "Promotions", starred=True)
    conn.commit()

    counts = apply_chat_overrides(conn, cfg=cfg, overrides={Category.PROMOTIONS: IntendedAction.TRASH, Category.PERSONAL: IntendedAction.TAG_AND_ARCHIVE}, tagging_mode="folders")
    assert counts == {"updated": 1, "protected": 2, "matched": 3, "unchanged": 0, "missing_date": 0, "skipped": 0}

    rows = {r["message_id"]: r["intended_action"] for r in conn.execute("SELECT message_id,intended_action FROM messages").fetchall()}
    assert rows["promo"] == "trash"
    assert rows["personal"] == "tag_only"
    assert rows["starred"] == "tag_only"


def test_apply_chat_overrides_archive_personal_is_protected(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    _seed(conn, cfg, "personal", "Personal")
    conn.commit()

    counts = apply_chat_overrides(conn, cfg=cfg, overrides={Category.PERSONAL: IntendedAction.TAG_AND_ARCHIVE}, tagging_mode="folders")
    assert counts["updated"] == 0
    assert counts["protected"] == 1


class FakeGmailProvider:
    provider_name = "gmail"

    def __init__(self):
        self.trashed = []
        self.modified = []

    def ensure_tag_destinations(self, categories):
        return {c: c for c in categories}

    def apply_action(self, request):
        from mailer.core.safety import is_move_protected
        from mailer.core.contracts import ApplyActionResult
        msg = request.message
        if request.intended_action == IntendedAction.TRASH and is_move_protected(msg, category=request.category):
            return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder, skipped=True, reason="refused: protected", details={"refused": "protected"})
        if request.intended_action == IntendedAction.TRASH:
            self.trashed.append(msg.message_id)
            return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=msg.folder, after_location="TRASH", details={"trashed": True})
        return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder)


def test_apply_planned_actions_records_refused_not_error(tmp_path):
    db = tmp_path / "s.sqlite3"
    cfg = _cfg()
    conn = connect(db)
    init_db(conn)
    _seed(conn, cfg, "promo", "Promotions", intended_action="trash")
    # Simulate a protected row that reaches provider (stale/manual plan bypass): provider refuses.
    _seed(conn, cfg, "personal", "Personal", intended_action="trash")
    conn.commit()

    provider = FakeGmailProvider()
    # Bypass plan_apply downgrade to exercise provider refusal + Fix 3 state transition.
    plan = [
        {"message_id": "promo", "category": "Promotions", "intended_action": "trash", "destination_folder": None, "current_location": "INBOX:promo", "subject": "s"},
        {"message_id": "personal", "category": "Personal", "intended_action": "trash", "destination_folder": None, "current_location": "INBOX:personal", "subject": "s"},
    ]
    result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan)

    assert result["counts"]["applied"] == 1
    assert result["counts"]["refused"] == 1
    assert result["counts"]["errors"] == 0
    assert provider.trashed == ["promo"]

    actions = list_actions_for_run(conn, result["run_id"])
    by_msg = {a["message_id"]: a for a in actions}
    assert by_msg["personal"]["action_type"] == "refused"
    assert by_msg["promo"]["action_type"] == "apply"
    row = conn.execute("SELECT status, intended_action, error_text FROM messages WHERE message_id='personal'").fetchone()
    # Fix 3: refused row leaves pending queue; downgraded action, status skipped (no schema change), reason recorded once.
    assert row["status"] == "skipped"
    assert row["intended_action"] == "noop"
    assert row["error_text"] == "refused: protected"
