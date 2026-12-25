from __future__ import annotations

from mailer.core.config import AppConfig
from mailer.core.contracts import ApplyActionResult
from mailer.core.engine import apply_planned_actions, classify_messages
from mailer.core.models import NormalizedMessage
from mailer.storage.db import connect, init_db, list_actions_for_run
from tests.fakes.fake_chat_provider import make_message


def _messages(count: int) -> list[NormalizedMessage]:
    return [make_message(f"m{i}", subject=f"promo {i}") for i in range(1, count + 1)]


class _StoppingClassifier:
    model = "mock"

    def __init__(self, on_batch):
        self.on_batch = on_batch
        self.calls = 0

    def classify_batch(self, batch):
        from mailer.llm.mock import MockClassifier

        self.calls += 1
        classifications = MockClassifier().classify_batch(batch).classifications
        self.on_batch()
        return type("Resp", (), {"classifications": classifications})()


class _StoppingProvider:
    def __init__(self, on_action):
        self.on_action = on_action
        self.applied: list[str] = []

    def apply_action(self, request):
        mid = request.message.message_id
        self.applied.append(mid)
        result = ApplyActionResult(
            message_id=mid,
            ok=True,
            before_location=request.message.folder,
            after_location=request.message.folder,
            details={"tag": "Promotions"},
        )
        self.on_action()
        return result


def _pending_messages(conn, cfg) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM messages WHERE provider=? AND account_id=? AND status='classified' ORDER BY message_id",
        (cfg.provider.type, cfg.provider.account_id),
    ).fetchall()
    return [dict(r) for r in rows]


def test_classify_should_stop_commits_partial_and_resumes_with_same_run_id(tmp_path):
    cfg = AppConfig()
    cfg.llm.messages_per_call = 2
    conn = connect(tmp_path / "state.db")
    init_db(conn)
    msgs = _messages(6)
    run_id = "run-stop-classify"
    stopped = {"value": False}
    classifier = _StoppingClassifier(lambda: stopped.__setitem__("value", True))

    first = classify_messages(
        conn=conn, cfg=cfg, messages=msgs, classifier=classifier,
        run_id=run_id, should_stop=lambda: stopped["value"],
    )
    conn.commit()

    assert first["interrupted"] is True
    assert first["counts"]["classified"] == 2
    assert first["counts"]["llm_calls"] == 1
    rows = conn.execute("SELECT message_id FROM messages WHERE status='classified'").fetchall()
    assert {r["message_id"] for r in rows} == {"m1", "m2"}

    # Resume with --run-id semantics: already classified messages are skipped by the CLI.
    remaining = [m for m in msgs if m.message_id not in {"m1", "m2"}]
    second = classify_messages(
        conn=conn, cfg=cfg, messages=remaining, classifier=_StoppingClassifier(lambda: None),
        run_id=run_id, should_stop=None,
    )
    conn.commit()

    assert second["interrupted"] is False
    rows = conn.execute("SELECT message_id FROM messages WHERE status='classified'").fetchall()
    assert {r["message_id"] for r in rows} == {f"m{i}" for i in range(1, 7)}
    assert classifier.calls + 2 == 3
    conn.close()


def test_apply_should_stop_commits_partial_and_resumes_with_same_run_id(tmp_path):
    cfg = AppConfig()
    cfg.provider.type = "imap"
    conn = connect(tmp_path / "state.db")
    init_db(conn)
    classify_messages(conn=conn, cfg=cfg, messages=_messages(3), classifier=_StoppingClassifier(lambda: None))
    plan = _pending_messages(conn, cfg)
    assert len(plan) == 3
    run_id = "run-stop-apply"
    stopped = {"value": False}
    provider = _StoppingProvider(lambda: stopped.__setitem__("value", True))

    first = apply_planned_actions(
        conn=conn, cfg=cfg, provider=provider, plan=plan,
        run_id=run_id, should_stop=lambda: stopped["value"],
    )
    conn.commit()

    assert first["interrupted"] is True
    assert first["counts"]["applied"] == 1
    assert provider.applied == ["m1"]
    apply_rows = [a for a in list_actions_for_run(conn, run_id) if a["action_type"] == "apply"]
    assert len(apply_rows) == 1
    assert apply_rows[0]["message_id"] == "m1"

    second = apply_planned_actions(
        conn=conn, cfg=cfg, provider=provider, plan=plan,
        run_id=run_id, should_stop=None,
    )
    conn.commit()

    assert second["interrupted"] is False
    assert second["counts"]["applied"] == 2
    assert second["counts"]["skipped"] == 1
    apply_rows = [a for a in list_actions_for_run(conn, run_id) if a["action_type"] == "apply"]
    assert [a["message_id"] for a in apply_rows] == ["m3", "m2", "m1"]
    conn.close()


def test_adapter_request_stop_during_classify_resets_for_next_command(tmp_path, monkeypatch):
    from mailer import cli
    from mailer.core.config import save_config

    cfg = AppConfig()
    cfg.llm.messages_per_call = 2
    cfg_path = tmp_path / "config.json"
    save_config(cfg_path, cfg)
    runner = cli.CliChatRunner(config_path=cfg_path, db_path=tmp_path / "state.sqlite3")
    provider = type("P", (), {
        "authenticate": lambda self: None,
        "list_targets": lambda self, target: type("Page", (), {"message_ids": [f"m{i}" for i in range(1, 5)]})(),
        "fetch_summaries": lambda self, ids: _messages(4),
        "close": lambda self: None,
    })()
    monkeypatch.setattr(cli, "_make_provider", lambda cfg: provider)

    classifier = _StoppingClassifier(runner.request_stop)
    monkeypatch.setattr(cli, "_make_classifier", lambda *a, **k: classifier)

    first = runner.classify(policy_text="", overrides=None, limit=None)
    assert first.ok is True
    assert first.interrupted is True
    assert first.counts["classified"] == 2
    assert first.run_id

    second = runner.classify(policy_text="", overrides=None, limit=None)
    assert second.ok is True
    assert second.interrupted is False
    assert second.counts["classified"] == 2
