from __future__ import annotations

from mailer.cli import CliChatRunner
from mailer.core.chat import CleanTrashSpec, OverrideFilters
from mailer.core.config import AppConfig, save_config
from mailer.core.models import Category, IntendedAction, utc_now_iso
from mailer.storage.db import connect, init_db, upsert_message
from tests.fakes.fake_chat_provider import StrictNoMutationProvider


def _snapshot(db_path):
    conn = connect(db_path)
    try:
        messages = conn.execute('SELECT * FROM messages ORDER BY message_id').fetchall()
        actions = conn.execute('SELECT * FROM actions_log ORDER BY rowid').fetchall()
        return ([tuple(r) for r in messages], [tuple(r) for r in actions])
    finally:
        conn.close()


def _seed_pending(db_path):
    conn = connect(db_path)
    init_db(conn)
    cfg = AppConfig()
    upsert_message(conn, {
        'provider': cfg.provider.type,
        'account_id': cfg.provider.account_id,
        'message_id': 'm1',
        'thread_id': None,
        'sender_address': 'ads@shop.example',
        'sender_name': 'Ads',
        'subject': 'Promo',
        'date': None,
        'status': 'classified',
        'category': 'Promotions',
        'confidence': 0.95,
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


def test_real_runner_confirmed_false_refuses_with_zero_mutation(tmp_path, monkeypatch):
    db_path = tmp_path / 'state.sqlite3'
    _seed_pending(db_path)
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, AppConfig())
    provider = StrictNoMutationProvider()
    from mailer import cli
    monkeypatch.setattr(cli, '_make_provider', lambda cfg: provider)
    runner = CliChatRunner(config_path=cfg_path, db_path=db_path)
    before = _snapshot(db_path)

    res_apply = runner.apply(limit=None, confirmed=False)
    assert res_apply.ok is False
    assert 'confirmation' in res_apply.error.lower()

    res_override = runner.apply_override(
        IntendedAction.TRASH, OverrideFilters(category=Category.PROMOTIONS), confirmed=False,
    )
    assert res_override.ok is False
    assert 'confirmation' in res_override.error.lower()

    res_clean = runner.clean_trash(CleanTrashSpec(), confirmed=False)
    assert res_clean.ok is False
    assert 'confirmation' in res_clean.error.lower()

    assert _snapshot(db_path) == before
    runner.close()
