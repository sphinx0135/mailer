from __future__ import annotations

from mailer.cli import CliChatRunner
from mailer.core.chat import OverrideFilters
from mailer.core.config import AppConfig, save_config
from mailer.core.engine import plan_apply
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.providers.gmail import GmailConfig, GmailProvider
from mailer.storage.db import connect, init_db, upsert_message
from tests.fakes.fake_gmail import FakeGmailClient


def _seed(db_path, cfg):
    conn = connect(db_path)
    init_db(conn)
    rows = [
        ('g_promo', 'Promotions', 0),
        ('g_promo2', 'Promotions', 0),
        ('g_starred', 'Promotions', 1),
        ('g_personal', 'Personal', 0),
    ]
    for mid, category, starred in rows:
        upsert_message(conn, {
            'provider': cfg.provider.type,
            'account_id': cfg.provider.account_id,
            'message_id': mid,
            'thread_id': None,
            'sender_address': 'sender@example.com',
            'sender_name': 'Sender',
            'subject': mid,
            'date': 'Thu, 01 Jan 2026 00:00:00 +0000',
            'status': 'classified',
            'category': category,
            'confidence': 0.95,
            'source': 'llm',
            'intended_action': 'tag_only',
            'model_used': 'mock',
            'error_text': None,
            'folder': 'INBOX',
            'uidvalidity': 1,
            'current_location': f'INBOX:{mid}',
            'unread': 1,
            'starred': starred,
            'important': None,
            'created_at': utc_now_iso(),
            'updated_at': utc_now_iso(),
        })
    conn.commit()
    conn.close()


def test_real_gmail_provider_chat_override_plan_apply_e2e(tmp_path, monkeypatch):
    cfg = AppConfig()
    cfg.provider.type = 'gmail'
    cfg.provider.account_id = 'acct'
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, cfg)
    db_path = tmp_path / 'state.sqlite3'
    _seed(db_path, cfg)

    client = FakeGmailClient()
    for mid in ('g_promo', 'g_promo2', 'g_starred', 'g_personal'):
        client.messages[mid] = {
            'id': mid,
            'threadId': 't1',
            'snippet': 'S',
            'labelIds': ['INBOX', 'UNREAD'] + (['STARRED'] if mid == 'g_starred' else []),
            'payload': {'headers': [
                {'name': 'From', 'value': 'Sender <sender@example.com>'},
                {'name': 'Subject', 'value': mid},
                {'name': 'Date', 'value': 'Thu, 01 Jan 2026 00:00:00 +0000'},
                {'name': 'Message-ID', 'value': f'<{mid}@example.com>'},
            ]},
        }
    provider = GmailProvider(GmailConfig(account_id='acct'), client=client)
    from mailer import cli
    monkeypatch.setattr(cli, '_make_provider', lambda cfg: provider)
    runner = CliChatRunner(config_path=cfg_path, db_path=db_path)

    # 1) chat override: only unprotected Promotions rows become trash
    override = runner.apply_override(
        IntendedAction.TRASH, OverrideFilters(category=Category.PROMOTIONS), confirmed=True,
    )
    assert override.ok is True
    conn = connect(db_path)
    actions = {r['message_id']: r['intended_action'] for r in conn.execute('SELECT message_id, intended_action FROM messages').fetchall()}
    assert actions['g_promo'] == 'trash'
    assert actions['g_promo2'] == 'trash'
    assert actions['g_starred'] != 'trash'
    assert actions['g_personal'] != 'trash'

    # 2) plan: protected rows are downgraded, never planned as trash/archive
    plan = plan_apply(conn, cfg=cfg)
    conn.close()
    planned = {p['message_id']: p['intended_action'] for p in plan}
    assert planned['g_promo'] == 'trash'
    assert planned['g_promo2'] == 'trash'
    assert planned['g_starred'] not in {'trash', 'tag_and_archive'}
    assert planned['g_personal'] not in {'trash', 'tag_and_archive'}

    # 3) apply: real GmailProvider mutates only unprotected rows via fake client
    result = runner.apply(limit=None, confirmed=True)
    assert result.ok is True
    assert {c['message_id'] for c in client.trashed} == {'g_promo', 'g_promo2'}
    tagged_ids = {c.get('message_id') for c in client.modified}
    for call in client.batch_calls:
        tagged_ids.update(call.get('message_ids', []))
    assert tagged_ids <= {'g_starred', 'g_personal'}
    for mid in ('g_starred', 'g_personal'):
        assert 'INBOX' in client.messages[mid]['labelIds']
    for call in client.modified:
        assert 'UNREAD' not in (call.get('remove_label_ids') or [])
        assert 'INBOX' not in (call.get('remove_label_ids') or [])
    for call in client.batch_calls:
        assert 'UNREAD' not in (call.get('remove_label_ids') or [])
        assert 'INBOX' not in (call.get('remove_label_ids') or [])
    runner.close()
