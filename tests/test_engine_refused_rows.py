from mailer.core.config import AppConfig, load_config
from mailer.core.engine import apply_planned_actions, plan_apply
from mailer.core.models import utc_now_iso
from pathlib import Path
from mailer.storage.db import connect, init_db, list_actions_for_run, upsert_message


def _cfg():
    import os, tempfile
    fd, name = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    Path(name).write_text("{}", encoding="utf-8")
    cfg = load_config(Path(name))
    try:
        os.remove(name)
    except Exception:
        pass
    return cfg


def _seed(conn, cfg, message_id, category, *, intended_action="trash", status="classified", starred=False):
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
        "important": None,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    })


class RefusingProvider:
    provider_name = "gmail"

    def ensure_tag_destinations(self, categories):
        return {c: c for c in categories}

    def apply_action(self, request):
        from mailer.core.contracts import ApplyActionResult
        # simulate provider refusing a protected move (last line of defense)
        return ApplyActionResult(
            message_id=request.message.message_id,
            ok=True,
            before_location=request.message.folder,
            after_location=request.message.folder,
            skipped=True,
            reason="refused: protected",
            details={"intended_action": request.intended_action.value, "refused": "protected"},
        )


def test_refused_row_is_downgraded_once_and_not_replanned(tmp_path):
    cfg = _cfg()
    conn = connect(tmp_path / "s.sqlite3")
    init_db(conn)
    _seed(conn, cfg, "personal", "Personal", intended_action="trash")
    conn.commit()

    provider = RefusingProvider()
    # Bypass plan_apply to force the provider refusal path (stale/manual case).
    plan = [{"message_id": "personal", "category": "Personal", "intended_action": "trash", "destination_folder": None, "current_location": "INBOX:personal", "subject": "s"}]
    r1 = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan)
    assert r1["counts"]["refused"] == 1

    row = conn.execute("SELECT status, intended_action, error_text FROM messages WHERE message_id='personal'").fetchone()
    assert row["status"] == "skipped"
    assert row["intended_action"] == "noop"
    assert row["error_text"] == "refused: protected"

    # Second apply: plan_apply should not list it as pending trash/archive.
    plan2 = plan_apply(conn, cfg=cfg)
    assert all(p["message_id"] != "personal" or p["intended_action"] not in {"trash", "tag_and_archive"} for p in plan2)
    # And applying the same manual plan would be a no-op decision-wise? plan_apply is the real check; also ensure no extra refused action from plan_apply path.
    r2 = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan2)
    assert r2["counts"]["refused"] == 0
    actions = list_actions_for_run(conn, r1["run_id"]) + list_actions_for_run(conn, r2["run_id"])
    refused = [a for a in actions if a["action_type"] == "refused" and a["message_id"] == "personal"]
    assert len(refused) == 1
