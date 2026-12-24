from __future__ import annotations

from mailer.core.config import AppConfig, save_config
from mailer.core.models import utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message
from tests.fakes.fake_chat_provider import FakeChatProvider, make_message


class InterruptingProvider(FakeChatProvider):
    def apply_action(self, request):
        raise KeyboardInterrupt()

    def apply_actions(self, requests):
        raise KeyboardInterrupt()


class InterruptingClassifier:
    model = 'mock'

    def classify_batch(self, batch):
        raise KeyboardInterrupt()


def _make_runner(tmp_path, monkeypatch, *, provider=None):
    cfg = AppConfig()
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, cfg)
    from mailer import cli
    if provider is not None:
        monkeypatch.setattr(cli, '_make_provider', lambda cfg: provider)
    return cli.CliChatRunner(config_path=cfg_path, db_path=tmp_path / 'state.sqlite3')


def _seed_pending(db_path, provider='imap', account_id='default'):
    conn = connect(db_path)
    init_db(conn)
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
    provider = FakeChatProvider([make_message('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    monkeypatch.setattr('mailer.cli._make_classifier', lambda *a, **k: InterruptingClassifier())
    res = runner.classify(policy_text='', overrides=None, limit=None)
    assert res.ok is True
    assert res.interrupted is True
    assert res.run_id
    assert isinstance(res.counts, dict)
    assert res.error == ''


def test_adapter_apply_interrupted_returns_ok_true(tmp_path, monkeypatch):
    provider = InterruptingProvider([make_message('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    _seed_pending(tmp_path / 'state.sqlite3')
    res = runner.apply(limit=None, confirmed=True)
    assert res.ok is True
    assert res.interrupted is True
    assert res.run_id
    assert isinstance(res.counts, dict)
    assert res.error == ''


def test_adapter_real_error_returns_ok_false_with_message(tmp_path, monkeypatch):
    provider = FakeChatProvider([make_message('m1')])
    runner = _make_runner(tmp_path, monkeypatch, provider=provider)
    def boom(*a, **k):
        raise RuntimeError('boom')
    provider.fetch_summaries = boom
    res = runner.classify(policy_text='', overrides=None, limit=None)
    assert res.ok is False
    assert res.interrupted is False
    assert 'boom' in res.error
