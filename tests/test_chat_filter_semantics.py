from __future__ import annotations

import pytest

from mailer.cli import CliChatRunner
from mailer.core.chat import OverrideFilters
from mailer.core.config import AppConfig, save_config
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message


def _seed(db_path):
    conn = connect(db_path)
    init_db(conn)
    cfg = AppConfig()
    rows = [
        ('m_from', 'ads@shop.example', 'Weekly deals', 'Thu, 02 Jan 2020 10:00:00 +0000', 0, 'tag_only'),
        ('m_subj', 'news@other.example', 'Flash sale', 'Mon, 06 Jan 2020 10:00:00 +0000', 0, 'tag_only'),
        ('m_old', 'x@example.com', 'Old promo', 'Wed, 08 Jan 2020 10:00:00 +0000', 0, 'tag_only'),
        ('m_new', 'x@example.com', 'Future promo', 'Fri, 01 Jan 2099 10:00:00 +0000', 0, 'tag_only'),
        ('m_nodate', 'x@example.com', 'No date promo', None, 0, 'tag_only'),
        ('m_prot', 'x@example.com', 'Starred promo', 'Thu, 09 Jan 2020 10:00:00 +0000', 1, 'tag_only'),
        ('m_unchanged', 'x@example.com', 'Already trash', 'Fri, 10 Jan 2020 10:00:00 +0000', 0, 'trash'),
    ]
    for mid, sender, subject, date, starred, intended in rows:
        upsert_message(conn, {
            'provider': cfg.provider.type,
            'account_id': cfg.provider.account_id,
            'message_id': mid,
            'thread_id': None,
            'sender_address': sender,
            'sender_name': 'Sender',
            'subject': subject,
            'date': date,
            'status': 'classified',
            'category': 'Promotions',
            'confidence': 0.95,
            'source': 'llm',
            'intended_action': intended,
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


def _make_runner(tmp_path):
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, AppConfig())
    db_path = tmp_path / 'state.sqlite3'
    _seed(db_path)
    return CliChatRunner(config_path=cfg_path, db_path=db_path), db_path


def _intended(db_path):
    conn = connect(db_path)
    try:
        return {r['message_id']: r['intended_action'] for r in conn.execute('SELECT message_id, intended_action FROM messages').fetchall()}
    finally:
        conn.close()


@pytest.mark.parametrize('kwargs,expected_selected,expected_counts', [
    (
        {'from_text': 'ads@shop.example'},
        ['m_from'],
        {'matched': 1, 'protected': 0, 'unchanged': 0, 'missing_date': 0, 'eligible': 1},
    ),
    (
        {'subject': 'Flash sale'},
        ['m_subj'],
        {'matched': 1, 'protected': 0, 'unchanged': 0, 'missing_date': 0, 'eligible': 1},
    ),
    (
        {'older_than_days': 30},
        ['m_from', 'm_subj', 'm_old'],
        {'matched': 5, 'protected': 1, 'unchanged': 1, 'missing_date': 1, 'eligible': 3},
    ),
    (
        {'newer_than_days': 30},
        ['m_new'],
        {'matched': 1, 'protected': 0, 'unchanged': 0, 'missing_date': 1, 'eligible': 1},
    ),
    (
        {'limit': 2},
        ['m_from', 'm_subj'],
        {'matched': 7, 'protected': 1, 'unchanged': 1, 'missing_date': 0, 'eligible': 5},
    ),
    (
        {'from_text': 'ads@shop.example', 'older_than_days': 30},
        ['m_from'],
        {'matched': 1, 'protected': 0, 'unchanged': 0, 'missing_date': 0, 'eligible': 1},
    ),
])
def test_filter_semantics_preview_and_apply_select_identically(tmp_path, kwargs, expected_selected, expected_counts):
    runner, db_path = _make_runner(tmp_path)
    filters = OverrideFilters(category=Category.PROMOTIONS, **kwargs)
    preview = runner.preview_override(IntendedAction.TRASH, filters)
    assert preview.ok is True
    assert preview.selected_ids == expected_selected
    for key, value in expected_counts.items():
        assert preview.counts[key] == value, key
    if filters.limit is not None:
        assert preview.counts['limited'] == preview.counts['eligible'] - len(expected_selected)

    before = _intended(db_path)
    applied = runner.apply_override(IntendedAction.TRASH, filters, confirmed=True)
    assert applied.ok is True
    after = _intended(db_path)
    rewritten = [mid for mid, old in before.items() if after[mid] != old]
    assert set(rewritten) == set(preview.selected_ids)
    assert applied.counts['updated'] == len(preview.selected_ids)
    runner.close()
