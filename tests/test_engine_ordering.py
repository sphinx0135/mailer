from mailer.core.config import load_config
from mailer.core.engine import preview_chat_overrides, apply_chat_overrides
from mailer.core.models import Category, IntendedAction, utc_now_iso
from pathlib import Path
from mailer.storage.db import connect, init_db, upsert_message


def _cfg():
    import os, tempfile
    fd, name = tempfile.mkstemp(suffix=".json")
    os.close(fd)
    Path(name).write_text("{}", encoding="utf-8")
    cfg = load_config(Path(name))
    try:
        os.remove(name)
    except Exception:
        pass
    return cfg


def _seed(conn, cfg, message_id, date, *, category='Promotions', status='classified', intended_action='tag_and_archive', starred=False):
    upsert_message(conn, {
        "provider": cfg.provider.type,
        "account_id": cfg.provider.account_id,
        "message_id": message_id,
        "thread_id": None,
        "sender_address": "x@example.com",
        "sender_name": "X",
        "subject": message_id,
        "date": date,
        "status": status,
        "category": category,
        "confidence": 0.9,
        "source": "llm",
        "intended_action": intended_action,
        "model_used": "mock",
        "error_text": None,
        "folder": "INBOX",
        "uidvalidity": 1,
        "current_location": f"INBOX:{message_id}",
        "unread": 1,
        "starred": int(bool(starred)),
        "important": None,
        "created_at": utc_now_iso(),
        "updated_at": utc_now_iso(),
    })


class Filters:
    def __init__(self, category=Category.PROMOTIONS, limit=None, newer_than_days=None, older_than_days=None, from_text=None, subject=None):
        self.category = category
        self.limit = limit
        self.newer_than_days = newer_than_days
        self.older_than_days = older_than_days
        self.from_text = from_text
        self.subject = subject

    @property
    def is_filtered(self):
        return any(v is not None for v in (self.from_text, self.subject, self.newer_than_days, self.older_than_days, self.limit))

    def as_dict(self):
        return {}


def test_preview_orders_by_parsed_date_not_raw_string_and_applies_limit(tmp_path):
    cfg = _cfg()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    # Raw string order would be alphabetical by weekday: Fri, Mon, Thu...
    _seed(conn, cfg, 'm_mon', 'Mon, 03 Feb 2026 10:00:00 +0000')
    _seed(conn, cfg, 'm_fri', 'Fri, 01 Jan 2026 10:00:00 +0000')
    _seed(conn, cfg, 'm_thu', 'Thu, 05 Mar 2026 10:00:00 +0000')
    conn.commit()

    preview = preview_chat_overrides(conn, cfg=cfg, action=IntendedAction.TRASH, filters=Filters(limit=2))
    assert preview['counts']['eligible'] == 3
    assert preview['counts']['selected'] == 2
    assert preview['counts']['limited'] == 1
    assert preview['selected_ids'] == ['m_fri', 'm_mon']  # chronological, not weekday alpha


def test_preview_and_apply_select_same_rows(tmp_path):
    cfg = _cfg()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_mon', 'Mon, 03 Feb 2026 10:00:00 +0000')
    _seed(conn, cfg, 'm_fri', 'Fri, 01 Jan 2026 10:00:00 +0000')
    _seed(conn, cfg, 'm_thu', 'Thu, 05 Mar 2026 10:00:00 +0000')
    conn.commit()

    f = Filters(limit=2)
    preview = preview_chat_overrides(conn, cfg=cfg, action=IntendedAction.TRASH, filters=f)
    counts = apply_chat_overrides(conn, cfg=cfg, overrides={Category.PROMOTIONS: IntendedAction.TRASH}, filters=f, selected_ids=preview['selected_ids'])
    assert counts['updated'] == 2
    rows = {r['message_id']: r['intended_action'] for r in conn.execute('SELECT message_id,intended_action FROM messages').fetchall()}
    assert rows['m_fri'] == 'trash'
    assert rows['m_mon'] == 'trash'
    assert rows['m_thu'] == 'tag_and_archive'


def test_iso_missing_and_naive_dates_ordering(tmp_path):
    cfg = _cfg()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_iso', '2026-01-15T12:00:00Z')
    _seed(conn, cfg, 'm_missing', None)
    _seed(conn, cfg, 'm_naive', '2026-01-10T12:00:00')  # naive, treated as UTC
    _seed(conn, cfg, 'm_rfc', 'Fri, 09 Jan 2026 12:00:00 +0000')
    conn.commit()

    preview = preview_chat_overrides(conn, cfg=cfg, action=IntendedAction.TRASH, filters=Filters(limit=10))
    # missing sorts last
    assert preview['selected_ids'] == ['m_rfc', 'm_naive', 'm_iso', 'm_missing']


def test_date_filtered_excludes_missing_and_handles_naive(tmp_path, monkeypatch):
    cfg = _cfg()
    conn = connect(tmp_path / 's.sqlite3')
    init_db(conn)
    _seed(conn, cfg, 'm_old', '2020-01-01T00:00:00+00:00')
    _seed(conn, cfg, 'm_naive_old', '2020-01-02T00:00:00')
    _seed(conn, cfg, 'm_new', '2099-01-01T00:00:00+00:00')
    _seed(conn, cfg, 'm_missing', None)
    conn.commit()

    # older_than 30 days should include old ones, exclude new and missing
    preview = preview_chat_overrides(conn, cfg=cfg, action=IntendedAction.TRASH, filters=Filters(older_than_days=30))
    assert set(preview['selected_ids']) == {'m_old', 'm_naive_old'}
    assert preview['counts']['missing_date'] == 1
