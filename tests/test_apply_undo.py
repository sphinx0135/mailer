
from mailer.core.config import AppConfig
from mailer.core.contracts import ApplyActionResult
from mailer.core.engine import apply_planned_actions, classify_messages, plan_apply, undo_run
from mailer.core.models import IntendedAction, NormalizedMessage
from mailer.llm.mock import MockClassifier
from mailer.storage.db import connect, init_db, list_actions_for_run


class FakeProvider:
    provider_name = "fake"

    def __init__(self):
        self.applied = []
        self.reversed = []
        self.destinations = []

    def authenticate(self):
        return None

    def close(self):
        return None

    def ensure_tag_destinations(self, categories):
        self.destinations.extend(list(categories))
        return {c: f"AI/{c}" for c in categories}

    def apply_action(self, request):
        self.applied.append(request)
        after = f"{request.destination_folder}:{request.message.message_id}" if request.destination_folder else request.message.folder
        return ApplyActionResult(
            message_id=request.message.message_id,
            ok=True,
            before_location=f"{request.message.folder}:{request.message.message_id}",
            after_location=after,
            before_tags=[],
            after_tags=[f"AI/{request.message.message_id}"] if request.intended_action != IntendedAction.NOOP else [],
        )

    def reverse_action(self, action_log_entry):
        self.reversed.append(action_log_entry)
        return ApplyActionResult(
            message_id=str(action_log_entry.get("message_id")),
            ok=True,
            before_location=action_log_entry.get("after_location"),
            after_location=action_log_entry.get("before_location"),
        )


def _msgs():
    return [
        NormalizedMessage(provider="fake", account_id="default", message_id="m2", sender_address="promo@shop.example", subject="50% off", folder="INBOX", unread=True),
        NormalizedMessage(provider="fake", account_id="default", message_id="m3", sender_address="person@example.com", subject="Dinner", folder="INBOX", unread=True),
    ]


def test_apply_and_undo_fixture_flow(tmp_path):
    cfg = AppConfig()
    cfg.provider.type = "fake"
    cfg.provider.account_id = "default"
    conn = connect(tmp_path / "state.db")
    init_db(conn)
    classify_messages(conn=conn, cfg=cfg, messages=_msgs(), classifier=MockClassifier(), tagging_mode="folders")

    plan = plan_apply(conn, cfg=cfg)
    assert len(plan) == 1
    assert plan[0]["message_id"] == "m2"
    assert plan[0]["intended_action"] == "tag_and_archive"

    provider = FakeProvider()
    result = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan, run_id="run-apply-1")
    assert result["counts"]["applied"] == 1
    assert result["counts"]["errors"] == 0
    assert provider.destinations == ["Promotions"]

    row = conn.execute("SELECT status, intended_action, current_location FROM messages WHERE provider='fake' AND account_id='default' AND message_id='m2'").fetchone()
    assert row["status"] == "applied"
    assert row["current_location"] == "AI/Promotions:m2"

    # resume/idempotent
    result2 = apply_planned_actions(conn=conn, cfg=cfg, provider=provider, plan=plan, run_id="run-apply-1")
    assert result2["counts"]["skipped"] == 1
    assert result2["counts"]["applied"] == 0

    actions = list_actions_for_run(conn, "run-apply-1")
    assert len([a for a in actions if a["action_type"] == "apply"]) == 1

    undone = undo_run(conn=conn, cfg=cfg, provider=provider, run_id="run-apply-1")
    assert undone["counts"]["undone"] == 1
    row2 = conn.execute("SELECT status, current_location FROM messages WHERE provider='fake' AND account_id='default' AND message_id='m2'").fetchone()
    assert row2["status"] == "classified"
    assert row2["current_location"] == "INBOX:m2"
    conn.close()
