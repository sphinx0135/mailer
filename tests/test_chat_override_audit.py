from __future__ import annotations

import json
import os
from pathlib import Path

from mailer.cli import CliChatRunner
from mailer.core.chat import OverrideFilters
from mailer.core.config import AppConfig, save_config
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message


def test_chat_override_audit_event_contains_filters_and_counts_only(tmp_path):
    cfg = AppConfig()
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, cfg)
    db_path = tmp_path / 'state.sqlite3'
    conn = connect(db_path)
    init_db(conn)
    upsert_message(conn, {
        'provider': cfg.provider.type,
        'account_id': cfg.provider.account_id,
        'message_id': 'secret-message-id-123',
        'thread_id': None,
        'sender_address': 'ads@shop.example',
        'sender_name': 'Ads',
        'subject': 'promo',
        'date': 'Thu, 01 Jan 2026 00:00:00 +0000',
        'status': 'classified',
        'category': 'Promotions',
        'confidence': 0.95,
        'source': 'llm',
        'intended_action': 'tag_only',
        'model_used': 'mock',
        'error_text': None,
        'folder': 'INBOX',
        'uidvalidity': 1,
        'current_location': 'INBOX:secret-message-id-123',
        'unread': 1,
        'starred': 0,
        'important': None,
        'created_at': utc_now_iso(),
        'updated_at': utc_now_iso(),
    })
    conn.commit()
    conn.close()

    filters = OverrideFilters(
        category=Category.PROMOTIONS, from_text='ads@shop.example',
        subject='promo', limit=2,
    )
    runner = CliChatRunner(config_path=cfg_path, db_path=db_path)
    res = runner.apply_override(IntendedAction.TRASH, filters, confirmed=True)
    assert res.ok is True
    runner.close()

    audit_path = Path(os.environ['MAILER_AUDIT_LOG'])
    assert audit_path.exists()
    events = [json.loads(line) for line in audit_path.read_text(encoding='utf-8').splitlines()]
    matches = [e for e in events if e.get('event') == 'chat.override']
    assert len(matches) == 1
    event = matches[0]
    assert set(event.keys()) <= {'ts', 'event', 'ok', 'details'}
    details = event['details']
    assert set(details.keys()) == {'action', 'category', 'filters', 'counts'}
    assert details['action'] == 'trash'
    assert details['category'] == 'Promotions'
    assert details['filters'] == {'from': 'ads@shop.example', 'subject': 'promo', 'limit': 2}
    assert all(isinstance(v, int) for v in details['counts'].values())
    # No message-derived values in the serialized audit event.
    serialized = json.dumps(event)
    for leak in ('secret-message-id-123', 'CONFIDENTIAL SUBJECT XYZ', 'private-sender@example.com'):
        assert leak not in serialized
