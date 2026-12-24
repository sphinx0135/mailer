from __future__ import annotations

import pytest

from mailer.core.config import AppConfig
from mailer.core.engine import apply_chat_overrides
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message


def _seed(conn, cfg, message_id, category, *, status='classified', intended_action='tag_only', starred=False, important=None):
    upsert_message(conn, {
        'provider': cfg.provider.type,
        'account_id': cfg.provider.account_id,
        'message_id': message_id,
        'thread_id': None,
        'sender_address': 'x@example.com',
        'sender_name': 'X',
        'subject': 's',
        'date': None,
        'status': status,
        'category': category,
        'confidence': 0.9,
        'source': 'llm',
        'intended_action': intended_action,
        'model_used': 'mock',
        'error_text': None,
        'folder': 'INBOX',
        'uidvalidity': 1,
        'current_location': f'INBOX:{message_id}',
        'unread': 1,
        'starred': int(bool(starred)),
        'important': None if important is None else int(bool(important)),
        'created_at': utc_now_iso(),
        'updated_at': utc_now_iso(),
    })


def _rows(conn):
    return {r['message_id']: r['intended_action'] for r in conn.execute('SELECT message_id, intended_action FROM messages').fetchall()}


def test_selected_ids_rechecks_protection_for_trash(tmp_path):
    cfg = AppConfig()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_ok', 'Promotions')
    _seed(conn, cfg, 'm_starred', 'Promotions', starred=True)
    _seed(conn, cfg, 'm_personal', 'Personal')
    conn.commit()

    counts = apply_chat_overrides(
        conn, cfg=cfg, action=IntendedAction.TRASH,
        selected_ids=['m_ok', 'm_starred', 'm_personal'],
    )
    assert counts['matched'] == 3
    assert counts['protected'] == 2
    assert counts['updated'] == 1
    assert _rows(conn) == {'m_ok': 'trash', 'm_starred': 'tag_only', 'm_personal': 'tag_only'}


def test_selected_ids_rechecks_protection_for_archive_including_invalid_category(tmp_path):
    cfg = AppConfig()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_ok', 'Newsletters')
    _seed(conn, cfg, 'm_invalid', 'NotACategory')
    _seed(conn, cfg, 'm_important', 'Promotions', important=True)
    conn.commit()

    counts = apply_chat_overrides(
        conn, cfg=cfg, action=IntendedAction.TAG_AND_ARCHIVE,
        selected_ids=['m_ok', 'm_invalid', 'm_important'],
    )
    assert counts['protected'] == 2
    assert counts['updated'] == 1
    assert _rows(conn) == {'m_ok': 'tag_and_archive', 'm_invalid': 'tag_only', 'm_important': 'tag_only'}


def test_selected_ids_counts_rows_no_longer_classified(tmp_path):
    cfg = AppConfig()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_ok', 'Promotions')
    _seed(conn, cfg, 'm_applied', 'Promotions', status='applied')
    conn.commit()

    counts = apply_chat_overrides(
        conn, cfg=cfg, action=IntendedAction.TRASH,
        selected_ids=['m_ok', 'm_applied', 'm_missing'],
    )
    assert counts['matched'] == 1
    assert counts['skipped'] == 2
    assert counts['updated'] == 1
    assert _rows(conn) == {'m_ok': 'trash', 'm_applied': 'tag_only'}


def test_selected_ids_requires_explicit_action(tmp_path):
    cfg = AppConfig()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    with pytest.raises(ValueError, match='action is required'):
        apply_chat_overrides(conn, cfg=cfg, overrides={Category.PROMOTIONS: IntendedAction.TRASH}, selected_ids=['m_ok'])


def test_return_shape_is_consistent_across_modes(tmp_path):
    cfg = AppConfig()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_ok', 'Promotions')
    conn.commit()

    direct = apply_chat_overrides(conn, cfg=cfg, overrides={Category.PROMOTIONS: IntendedAction.TRASH})
    selected = apply_chat_overrides(conn, cfg=cfg, action=IntendedAction.TAG_ONLY, selected_ids=['m_ok'])
    assert set(direct.keys()) == set(selected.keys())
    assert {'updated', 'protected', 'matched', 'unchanged', 'missing_date', 'skipped'} <= set(direct.keys())
