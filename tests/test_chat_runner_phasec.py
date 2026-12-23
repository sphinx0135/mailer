from __future__ import annotations

import ast
from pathlib import Path

from mailer.chat_repl import run_chat_repl
from mailer.cli import CliChatRunner
from mailer.core.chat import (
    ApplyPreview, ApplyResult, ChatRunner, ClassifyResult, CleanTrashPreview, CleanTrashResult,
    CleanTrashSpec, OverrideApplyResult, OverrideFilters, OverridePreviewResult, ReportResult,
    ReviewResult, ReviewRow, UndoResult, parse_clean_trash_spec,
)
from mailer.core.models import Category, IntendedAction


def test_chat_runner_protocol_and_adapter_implement_all_methods():
    required = {
        'classify','review','report','preview_apply','apply','undo',
        'preview_override','apply_override','preview_clean_trash','clean_trash','close'
    }
    assert required.issubset(set(ChatRunner.__dict__.keys()))
    for name in required:
        assert callable(getattr(CliChatRunner, name, None))


def test_parse_clean_trash_spec():
    spec = parse_clean_trash_spec('older-than 30 from x@example.com limit 5')
    assert spec == CleanTrashSpec(older_than_days=30, sender='x@example.com', limit=5)


class FakeRunner:
    def __init__(self):
        self.closed = 0
        self.calls = []
        self.apply_confirmed = []
        self.clean_confirmed = []
        self.override_confirmed = []
        self.override_preview = OverridePreviewResult(ok=True, action='trash', category='Promotions', filters={}, counts={'matched':2,'protected':0,'unchanged':0,'missing_date':0,'eligible':2,'selected':2,'limited':0}, selected_ids=['m1','m2'])
        self.override_apply = OverrideApplyResult(ok=True, action='trash', category='Promotions', filters={}, counts={'matched':2,'protected':0,'unchanged':0,'missing_date':0,'eligible':2,'selected':2,'limited':0,'updated':2})
        self.clean_preview = CleanTrashPreview(ok=True, supported=True, count=3)
        self.clean_result = CleanTrashResult(ok=True, deleted=3, count=3, errors=[])

    def classify(self, policy_text, overrides, limit, *, progress=None):
        self.calls.append(('classify', policy_text, overrides, limit))
        if progress:
            progress('llm_batch_start', {'index':0,'batch_size':1})
        return ClassifyResult(ok=True, run_id='r1', counts={'total':1,'classified':1,'cache_hits':0,'errors':0}, fetched=1)

    def review(self, limit):
        self.calls.append(('review', limit))
        return ReviewResult(ok=True, rows=[ReviewRow('m1','Promotions','trash','Subj')])

    def report(self, limit):
        self.calls.append(('report', limit))
        return ReportResult(ok=True, counts={'total': 1})

    def preview_apply(self, limit):
        self.calls.append(('preview_apply', limit))
        return ApplyPreview(ok=True, pending=1, by_action={'trash':1})

    def apply(self, limit, *, confirmed=False, progress=None):
        self.calls.append(('apply', limit, confirmed))
        self.apply_confirmed.append(confirmed)
        if not confirmed:
            return ApplyResult(ok=False, error='Refusing to apply without confirmation.')
        return ApplyResult(ok=True, run_id='run-1', counts={'planned':1,'applied':1,'skipped':0,'errors':0,'refused':0})

    def undo(self, run_id):
        self.calls.append(('undo', run_id))
        return UndoResult(ok=True, counts={'undone':1,'skipped':0,'errors':0})

    def preview_override(self, action, filters):
        self.calls.append(('preview_override', action, filters))
        return self.override_preview

    def apply_override(self, action, filters, *, confirmed=False):
        self.calls.append(('apply_override', action, filters, confirmed))
        self.override_confirmed.append(confirmed)
        if not confirmed:
            return OverrideApplyResult(ok=False, action=action.value, category=filters.category.value, filters=filters.as_dict(), error='Refusing to rewrite without confirmation.')
        return self.override_apply

    def preview_clean_trash(self, spec):
        self.calls.append(('preview_clean_trash', spec))
        return self.clean_preview

    def clean_trash(self, spec, *, confirmed=False):
        self.calls.append(('clean_trash', spec, confirmed))
        self.clean_confirmed.append(confirmed)
        if not confirmed:
            return CleanTrashResult(ok=False, error='Refusing to permanently delete without confirmation.')
        return self.clean_result

    def close(self):
        self.closed += 1


def test_repl_uses_runner_and_closes_on_exit(monkeypatch, capsys):
    r = FakeRunner()
    inputs = iter(['/trash promos', 'APPLY', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    rc = run_chat_repl(r, default_limit=10)
    assert rc == 0
    assert r.closed == 1
    assert ('preview_override', IntendedAction.TRASH, r.calls[0][2])[:2] == ('preview_override', IntendedAction.TRASH)
    assert any(c[0]=='apply_override' and c[3] is True for c in r.calls)


def test_repl_abort_does_not_call_apply_override(monkeypatch):
    r = FakeRunner()
    inputs = iter(['/trash promos', 'nope', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    run_chat_repl(r)
    assert not any(c[0]=='apply_override' for c in r.calls)
    assert r.closed == 1


def test_repl_clean_trash_confirmation(monkeypatch):
    r = FakeRunner()
    inputs = iter(['/clean-trash older-than 30', 'DELETE', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    run_chat_repl(r)
    assert any(c[0]=='clean_trash' and c[2] is True for c in r.calls)
    r2 = FakeRunner()
    inputs = iter(['/clean-trash', 'no', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    run_chat_repl(r2)
    assert not any(c[0]=='clean_trash' for c in r2.calls)


def test_repl_interrupted_classify_and_apply_show_resume_hint(monkeypatch, capsys):
    r = FakeRunner()
    r.classify = lambda *a, **k: ClassifyResult(ok=True, run_id='run-c', counts={'total': 2, 'classified': 1, 'cache_hits': 0, 'errors': 0}, interrupted=True)
    r.apply = lambda *a, **k: ApplyResult(ok=True, run_id='run-a', counts={'planned': 2, 'applied': 1, 'skipped': 0, 'errors': 0, 'refused': 0}, interrupted=True)
    inputs = iter(['/classify', '/apply', 'APPLY', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    rc = run_chat_repl(r)
    assert rc == 0
    out = capsys.readouterr().out
    assert 'Interrupted. Resume with: mailer classify --run-id run-c' in out
    assert 'Interrupted. Resume with: mailer apply --run-id run-a --confirm-apply' in out
    assert 'Classify failed.' not in out
    assert 'Apply failed.' not in out


def test_repl_ok_false_empty_error_prints_generic(monkeypatch, capsys):
    r = FakeRunner()
    r.classify = lambda *a, **k: ClassifyResult(ok=False, error='')
    inputs = iter(['/classify', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    run_chat_repl(r)
    out = capsys.readouterr().out
    assert 'Classify failed' in out
    assert out.count('failed') == 1


def test_repl_closes_on_eof_keyboard_and_exception(monkeypatch):
    # EOF
    r = FakeRunner()
    def eof(*a): raise EOFError()
    monkeypatch.setattr('builtins.input', eof)
    assert run_chat_repl(r) == 0
    assert r.closed == 1
    # KeyboardInterrupt
    r = FakeRunner()
    def ki(*a): raise KeyboardInterrupt()
    monkeypatch.setattr('builtins.input', ki)
    assert run_chat_repl(r) == 130
    assert r.closed == 1
    # unexpected exception during command then exit
    r = FakeRunner()
    def boom(*a, **k): raise RuntimeError('boom')
    r.review = boom
    inputs = iter(['/review', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    assert run_chat_repl(r) == 0
    assert r.closed == 1


def test_repl_apply_requires_confirmation(monkeypatch):
    r = FakeRunner()
    inputs = iter(['/apply', 'NO', '/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    run_chat_repl(r)
    assert not any(c[0]=='apply' for c in r.calls)


def test_boundary_no_cli_provider_storage_imports():
    for path in [Path('src/mailer/chat_repl.py'), Path('src/mailer/core/chat.py')]:
        tree = ast.parse(path.read_text(encoding='utf-8'))
        mods = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.extend(alias.name for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                mods.append(node.module or '')
        bad = [m for m in mods if m.startswith('mailer.cli') or m.startswith('mailer.providers') or m.startswith('mailer.storage') or m.startswith('cli') or m.startswith('providers') or m.startswith('storage')]
        assert bad == [], f"{path}: {bad}"

def test_adapter_prints_nothing_for_structured_methods(tmp_path, capsys):
    from mailer.core.config import AppConfig, save_config
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, AppConfig())
    runner = CliChatRunner(config_path=cfg_path, db_path=tmp_path / 'state.sqlite3')
    try:
        r1 = runner.review(None)
        r2 = runner.report(None)
        r3 = runner.preview_apply(None)
        r4 = runner.preview_override(IntendedAction.TRASH, OverrideFilters(category=Category.PROMOTIONS))
    finally:
        runner.close()
    captured = capsys.readouterr()
    assert captured.out == ''
    assert captured.err == ''
    assert r1.ok and r2.ok and r3.ok and r4.ok
