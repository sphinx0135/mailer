from __future__ import annotations

from pathlib import Path

from mailer.cli import CliChatRunner
from mailer.core.config import AppConfig, save_config
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message


class _Msg:
    def __init__(self, message_id='m1'):
        self.message_id = message_id
        self.sender_address = 'a@example.com'
        self.subject = 'S'
        self.date = None
        self.folder = 'INBOX'
        self.uidvalidity = 1
        self.unread = True
        self.starred = False
        self.important = None
        self.thread_id = None
        self.sender_name = 'A'
        self.unsubscribe = None
        self.list_id = None


class FakeProvider:
    provider_name = 'gmail'

    def __init__(self, messages=None):
        self._messages = messages or [_Msg('m1')]

    def authenticate(self):
        return None

    def list_targets(self, target):
        class P:
            message_ids = [m.message_id for m in self._messages]
        return P()

    def fetch_summaries(self, ids):
        return [m for m in self._messages if m.message_id in ids]

    def close(self):
        return None

    def ensure_tag_destinations(self, categories):
        return {c: c for c in categories}

    def apply_action(self, request):
        raise KeyboardInterrupt()

    def apply_actions(self, requests):
        raise KeyboardInterrupt()


class InterruptingClassifier:
    model = 'mock'

    def classify_batch(self, batch):
        raise KeyboardInterrupt()


class ExplodingClassifier:
    model = 'mock'

    def classify_batch(self, batch):
        raise RuntimeError('boom')


def _make_runner(tmp_path, monkeypatch, *, provider=None):
    cfg = AppConfig()
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, cfg)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'app'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('XDG_CONFIG_HOME', str(tmp_path / 'xdgcfg'))
    monkeypatch.setenv('XDG_STATE_HOME', str(tmp_path / 'xdgstate'))
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    from mailer import cli
    if provider is not None:
        monkeypatch.setattr(cli, '_make_provider', lambda cfg: provider)
    return cli.CliChatRunner(config_path=cfg_path, db_path=tmp_path / 'state.sqlite3')


def _seed_pending(db_path, provider='imap', account_id='default'):
    conn = connect(db_path)
    init_db(conn)
    from mailer.core.config import AppConfig
    cfg = AppConfig()
    cfg.provider.type = provider
    cfg.provider.account_id = account_id
    upsert_message(conn, {
        'provider': provider,
        'account_id': account_id,
        'message_id': 'm1',
        'thread_id': None,
        'sender_address': 'a@example.com',
        'sender_name': 'A',
        'subject': 's',
        'date': None,
        'status': 'classified',
        'category': 'Promotions',
        'confidence': 0.9,
        'source': 'llm',
        'intended_action': 'trash',
        'model_used': 'mock',
        'error_text': None,
        'folder': 'INBOX',
        'uidvalidity': 1,
        'current_location': 'INBOX:m1',
        'unread': 1,
        'starred': 0,
        'important': None,
        'created_at': utc_now_iso(),
        'updated_at': utc_now_iso(),
    })
    conn.commit()
    conn.close()


def test_adapter_classify_interrupted_returns_ok_true(tmp_path, monkeypatch):
    provider = FakeProvider([_Msg('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    monkeypatch.setattr('mailer.cli._make_classifier', lambda *a, **k: InterruptingClassifier())
    res = runner.classify(policy_text='', overrides=None, limit=None)
    assert res.ok is True
    assert res.interrupted is True
    assert res.run_id
    assert isinstance(res.counts, dict)
    assert res.error == ''


def test_adapter_apply_interrupted_returns_ok_true(tmp_path, monkeypatch):
    provider = FakeProvider([_Msg('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    # seed pending action so apply has work and hits provider
    _seed_pending(tmp_path / 'state.sqlite3')
    res = runner.apply(limit=None, confirmed=True)
    assert res.ok is True
    assert res.interrupted is True
    assert res.run_id
    assert isinstance(res.counts, dict)
    assert res.error == ''


def test_adapter_real_error_returns_ok_false_with_message(tmp_path, monkeypatch):
    provider = FakeProvider([_Msg('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    # Force a real adapter-level error by making provider.fetch_summaries raise.
    def boom(*a, **k):
        raise RuntimeError('boom')
    provider.fetch_summaries = boom
    res = runner.classify(policy_text='', overrides=None, limit=None)
    assert res.ok is False
    assert res.interrupted is False
    assert 'boom' in res.error
