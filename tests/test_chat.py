import json
import os
import subprocess
import sys
from pathlib import Path

from mailer.core.chat import ChatPolicy, parse_action_command, parse_chat_input
from mailer.core.config import AppConfig
from mailer.core.engine import apply_chat_overrides, compute_intended_action
from mailer.core.models import Category, IntendedAction
from mailer.llm.openai_compatible import _build_prompt
from mailer.storage.db import connect, init_db, list_pending_actions


def test_chat_parser_and_policy():
    assert parse_chat_input("").kind == "empty"
    assert parse_chat_input("  ").kind == "empty"
    assert parse_chat_input("/exit").kind == "exit"
    assert parse_chat_input("/quit").kind == "exit"
    assert parse_chat_input("/help").kind == "help"
    assert parse_chat_input("treat ads as junk").kind == "instruction"
    assert parse_chat_input("/classify").kind == "classify"

    policy = ChatPolicy()
    policy.add_instruction("  treat ads as junk  ")
    assert policy.instructions == ["treat ads as junk"]
    assert "treat ads as junk" in policy.prompt_text()
    policy.set_override(Category.PROMOTIONS, IntendedAction.TRASH)
    assert policy.overrides[Category.PROMOTIONS] == IntendedAction.TRASH
    policy.clear()
    assert policy.instructions == []
    assert policy.overrides == {}


def test_parse_action_command_and_category_aliases():
    action, filters = parse_action_command('trash promos')
    assert action == IntendedAction.TRASH
    assert filters.category == Category.PROMOTIONS
    assert filters.is_filtered is False
    action, filters = parse_action_command('archive ads from:"daily deals" newer-than:7 limit:5')
    assert action == IntendedAction.TAG_AND_ARCHIVE
    assert filters.category == Category.PROMOTIONS
    assert filters.from_text == 'daily deals'
    assert filters.newer_than_days == 7
    assert filters.limit == 5
    action, filters = parse_action_command('keep notifications')
    assert action == IntendedAction.NOOP
    assert filters.category == Category.NOTIFICATIONS
    assert parse_chat_input('/trash promos').kind == 'set_action'
    assert parse_chat_input('/archive receipts').kind == 'set_action'


def test_intended_action_overrides_and_protection():
    cfg = AppConfig()
    overrides = {Category.PROMOTIONS: IntendedAction.TRASH, Category.NEEDS_ACTION: IntendedAction.TRASH}
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="folders", overrides=overrides) == IntendedAction.TRASH
    assert compute_intended_action(cfg, Category.PROMOTIONS, tagging_mode="folders", starred=True, overrides=overrides) == IntendedAction.NOOP
    assert compute_intended_action(cfg, Category.NEEDS_ACTION, tagging_mode="folders", overrides=overrides) == IntendedAction.NOOP


def test_chat_policy_in_classifier_prompt():
    from mailer.core.models import NormalizedMessage

    msg = NormalizedMessage(provider="gmail", account_id="me", message_id="m1", subject="Hi", folder="INBOX", unread=True)
    system = _build_prompt([msg])[0]["content"]
    assert "never write replies" not in system
    with_policy = _build_prompt([msg], "never write replies; prioritize finance")[0]["content"]
    assert "never write replies; prioritize finance" in with_policy


def test_apply_chat_overrides_only_updates_pending_unprotected(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    from mailer.storage.db import default_db_path

    conn = connect(tmp_path / "state.sqlite3")
    init_db(conn)
    cfg = AppConfig()
    conn.execute(
        """INSERT INTO messages (provider, account_id, message_id, subject, category, intended_action, status, created_at, updated_at)
           VALUES ('imap', 'default', 'm1', 'Promo', 'Promotions', 'tag_and_archive', 'classified', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
    )
    conn.execute(
        """INSERT INTO messages (provider, account_id, message_id, subject, category, intended_action, status, starred, created_at, updated_at)
           VALUES ('imap', 'default', 'm2', 'Starred promo', 'Promotions', 'tag_and_archive', 'classified', 1, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
    )
    conn.execute(
        """INSERT INTO messages (provider, account_id, message_id, subject, category, intended_action, status, created_at, updated_at)
           VALUES ('imap', 'default', 'm3', 'Done promo', 'Promotions', 'tag_and_archive', 'applied', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')""",
    )
    conn.commit()

    counts = apply_chat_overrides(conn, cfg=cfg, overrides={Category.PROMOTIONS: IntendedAction.TRASH})
    assert counts == {"updated": 1, "protected": 1, "matched": 2, "unchanged": 0, "missing_date": 0, "skipped": 0}
    pending = list_pending_actions(conn, cfg.provider.type, cfg.provider.account_id)
    by_id = {p["message_id"]: p for p in pending}
    assert set(by_id) == {"m1", "m2"}
    assert by_id["m1"]["intended_action"] == "trash"
    assert by_id["m2"]["intended_action"] == "tag_and_archive"
    conn.close()


def _run(args, cwd, env, stdin=""):
    return subprocess.run(
        [sys.executable, "-m", "mailer", *args],
        cwd=cwd,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
    )


def test_chat_cli_repl_smoke(tmp_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd() / "src")
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")

    assert _run(["--json", "init"], Path.cwd(), env).returncode == 0
    fixture = Path.cwd() / "tests" / "fixtures" / "sample_messages.json"
    assert _run(["--json", "classify", "--input-json", str(fixture), "--llm", "mock"], Path.cwd(), env).returncode == 0

    stdin = "/policy\n/trash promos\nAPPLY\n/policy\n/review\n/clear\n/exit\n"
    r = _run(["chat"], Path.cwd(), env, stdin=stdin)
    assert r.returncode == 0
    out = r.stdout
    assert "type /help" in out
    assert "No instructions or overrides" in out
    assert "Promotions -> trash" in out
    assert "pending message(s) updated" in out
    assert "Gmail Trash is soft-delete" in out
    assert "Session policy cleared" in out


def test_cli_trash_clean_requires_confirmation_and_runs_with_flag(monkeypatch, tmp_path, capsys):
    from mailer import cli
    from mailer.core.config import default_config_path
    from mailer.providers.gmail import GmailConfig, GmailProvider

    class FakeTrashClient:
        def __init__(self):
            self.deleted = []

        def list_messages(self, **kwargs):
            return {"messages": [{"id": "m1"}]}

        def delete_message_permanently(self, **kwargs):
            self.deleted.append(kwargs)
            return {"ok": True}

    fake = FakeTrashClient()
    cfg = AppConfig()
    cfg.provider.type = "gmail"
    cfg.provider.account_id = "acct"
    cfg.provider.gmail_credentials_file = str(tmp_path / "creds.json")
    cfg.provider.gmail_token_file = str(tmp_path / "token.json")
    monkeypatch.setattr(cli, "_load_or_init_config", lambda _p: cfg)
    monkeypatch.setattr(cli, "_make_provider", lambda c: GmailProvider(GmailConfig(account_id="acct"), client=fake))

    parser = cli.build_parser()
    args = parser.parse_args(["--json", "trash", "clean", "--confirm-delete", "--older-than", "7"])
    assert cli._clean_trash(args, default_config_path()) == 0
    assert fake.deleted == [{"user_id": "me", "message_id": "m1"}]
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["deleted"] == 1

    args2 = parser.parse_args(["--json", "trash", "clean"])
    assert cli._clean_trash(args2, default_config_path()) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_chat_clean_trash_requires_typed_delete(monkeypatch, tmp_path, capsys):
    from mailer import cli
    from mailer.core.config import default_config_path
    from mailer.providers.gmail import GmailConfig, GmailProvider

    class FakeTrashClient:
        def __init__(self):
            self.deleted = []

        def list_messages(self, **kwargs):
            return {"messages": [{"id": "m1"}]}

        def delete_message_permanently(self, **kwargs):
            self.deleted.append(kwargs)
            return {"ok": True}

    fake = FakeTrashClient()
    cfg = AppConfig()
    cfg.provider.type = "gmail"
    monkeypatch.setattr(cli, "_load_or_init_config", lambda _p: cfg)
    monkeypatch.setattr(cli, "_make_provider", lambda c: GmailProvider(GmailConfig(), client=fake))
    clean_args = cli._parse_clean_trash_args("older-than 30 limit 5")
    assert clean_args.older_than == 30
    assert clean_args.limit == 5

    monkeypatch.setattr("builtins.input", lambda _p: "NOPE")
    assert cli._clean_trash(clean_args, default_config_path(), always_prompt=True) == 0
    assert fake.deleted == []
    capsys.readouterr()

    monkeypatch.setattr("builtins.input", lambda _p: "DELETE")
    assert cli._clean_trash(clean_args, default_config_path(), always_prompt=True) == 0
    assert fake.deleted == [{"user_id": "me", "message_id": "m1"}]
