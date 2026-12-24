from __future__ import annotations

from pathlib import Path

from mailer.chat_repl import run_chat_repl
from mailer.cli import CliChatRunner
from mailer.core.config import AppConfig, save_config
from mailer.core.models import NormalizedMessage, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message

NOTICE = "Stored as session policy: applies to future /classify runs in this session; mailbox changes only after /apply."


def _msg(message_id='m1', subject='Big promo sale', *, starred=False):
    return NormalizedMessage(
        provider='imap',
        account_id='default',
        message_id=message_id,
        thread_id=None,
        sender_address='promo@example.com',
        sender_name='Promo',
        subject=subject,
        date=None,
        folder='INBOX',
        uidvalidity=1,
        unread=True,
        starred=starred,
        important=None,
    )


class FakeProvider:
    def __init__(self, messages=None, batches=None):
        self._messages = {m.message_id: m for m in (messages or [])}
        self._batches = list(batches or [])

    def authenticate(self):
        return None

    def list_targets(self, target):
        class Page:
            pass
        page = Page()
        page.message_ids = self._batches.pop(0) if self._batches else []
        return page

    def fetch_summaries(self, ids):
        return [self._messages[i] for i in ids if i in self._messages]

    def close(self):
        return None

    def apply_action(self, request):
        raise AssertionError('no mailbox mutation expected')


def _make_runner(tmp_path, monkeypatch, *, messages=None, batches=None):
    cfg = AppConfig()
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, cfg)
    for key, sub in (
        ('APPDATA', 'app'),
        ('LOCALAPPDATA', 'local'),
        ('XDG_CONFIG_HOME', 'xdgcfg'),
        ('XDG_STATE_HOME', 'xdgstate'),
        ('HOME', 'home'),
    ):
        monkeypatch.setenv(key, str(tmp_path / sub))
    from mailer import cli
    provider = FakeProvider(messages=messages, batches=batches)
    monkeypatch.setattr(cli, '_make_provider', lambda cfg: provider)
    runner = CliChatRunner(config_path=cfg_path, db_path=tmp_path / 'state.sqlite3')
    return runner, provider


def _feed(inputs, monkeypatch):
    it = iter(inputs)
    monkeypatch.setattr('builtins.input', lambda *a: next(it))


def _seed_classified(db_path, message_id='m1', *, category='Promotions', intended_action='noop', starred=False):
    conn = connect(db_path)
    init_db(conn)
    upsert_message(conn, {
        'provider': 'imap',
        'account_id': 'default',
        'message_id': message_id,
        'thread_id': None,
        'sender_address': 'promo@example.com',
        'sender_name': 'Promo',
        'subject': 'Big promo sale',
        'date': None,
        'status': 'classified',
        'category': category,
        'confidence': 0.95,
        'source': 'llm',
        'intended_action': intended_action,
        'model_used': 'mock-model',
        'error_text': None,
        'folder': 'INBOX',
        'uidvalidity': 1,
        'current_location': f'INBOX:{message_id}',
        'unread': 1,
        'starred': int(bool(starred)),
        'important': None,
        'created_at': utc_now_iso(),
        'updated_at': utc_now_iso(),
    })
    conn.commit()
    conn.close()


def test_unfiltered_trash_with_no_classified_rows_stores_policy_for_future_classify(tmp_path, monkeypatch, capsys):
    runner, _ = _make_runner(tmp_path, monkeypatch, messages=[_msg()], batches=[['m1']])
    _feed(['/trash promos', '/policy', '/classify', '/exit'], monkeypatch)
    try:
        assert run_chat_repl(runner) == 0
    finally:
        runner.close()
    out = capsys.readouterr().out
    assert NOTICE in out
    assert 'override: Promotions -> trash' in out
    conn = connect(tmp_path / 'state.sqlite3')
    try:
        row = conn.execute("SELECT category, intended_action FROM messages WHERE message_id='m1'").fetchone()
    finally:
        conn.close()
    assert row['category'] == 'Promotions'
    assert row['intended_action'] == 'trash'


def test_declined_apply_stores_no_policy(tmp_path, monkeypatch, capsys):
    runner, _ = _make_runner(tmp_path, monkeypatch, messages=[_msg()], batches=[['m1']])
    _feed(['/classify', '/trash promos', 'NO', '/policy', '/exit'], monkeypatch)
    try:
        assert run_chat_repl(runner) == 0
    finally:
        runner.close()
    out = capsys.readouterr().out
    assert 'Aborted. No changes made.' in out
    assert 'override:' not in out
    assert NOTICE not in out
    conn = connect(tmp_path / 'state.sqlite3')
    try:
        row = conn.execute("SELECT intended_action FROM messages WHERE message_id='m1'").fetchone()
    finally:
        conn.close()
    assert row['intended_action'] != 'trash'


def test_filtered_override_stores_no_policy(tmp_path, monkeypatch, capsys):
    runner, _ = _make_runner(tmp_path, monkeypatch, messages=[_msg()], batches=[['m1']])
    _feed(['/classify', '/trash promos limit:1', 'APPLY', '/policy', '/exit'], monkeypatch)
    try:
        assert run_chat_repl(runner) == 0
    finally:
        runner.close()
    out = capsys.readouterr().out
    assert '1 pending message(s) updated' in out
    assert 'override:' not in out
    assert NOTICE not in out


def test_zero_eligible_all_protected_or_unchanged_stores_policy_without_prompt(tmp_path, monkeypatch, capsys):
    runner, _ = _make_runner(tmp_path, monkeypatch)
    _seed_classified(tmp_path / 'state.sqlite3', 'm_prot', starred=True)
    _seed_classified(tmp_path / 'state.sqlite3', 'm_same', intended_action='trash')
    _feed(['/trash promos', '/policy', '/exit'], monkeypatch)
    try:
        assert run_chat_repl(runner) == 0
    finally:
        runner.close()
    out = capsys.readouterr().out
    assert '1 protected' in out
    assert '1 unchanged' in out
    assert NOTICE in out
    assert 'override: Promotions -> trash' in out
