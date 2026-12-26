from __future__ import annotations

import ast
from argparse import Namespace
from pathlib import Path

from mailer.chat_repl import run_chat_repl
from mailer import chat_repl, cli, terminal_ui
from mailer.cli import CliChatRunner
from mailer.core.chat import (
    ApplyPreview, ApplyResult, ChatRunner, ClassifyResult, CleanTrashPreview, CleanTrashResult,
    CleanTrashSpec, OverrideApplyResult, OverrideFilters, OverridePreviewResult, ReportResult,
    ReviewResult, ReviewRow, UndoResult, parse_clean_trash_spec,
    parse_chat_input,
)
from mailer.core.models import Category, IntendedAction
from tests.fakes.fake_chat_runner import FakeRunner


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


def test_parse_login_and_connect_commands():
    assert parse_chat_input("/connect").kind == "connect"
    assert parse_chat_input("/login").kind == "login"
    assert parse_chat_input("/color navy blue").kind == "color"
    assert parse_chat_input("/color navy blue").arg == "navy blue"


def test_repl_dispatches_login_and_connect_callbacks(monkeypatch):
    r = FakeRunner()
    calls = []
    inputs = iter(["/connect", "/login", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))

    rc = run_chat_repl(
        r,
        on_connect=lambda _io: calls.append("connect") or 0,
        on_login=lambda _io: calls.append("login") or 0,
    )

    assert rc == 0
    assert calls == ["connect", "login"]
    assert r.closed == 1


def test_repl_dispatches_color_command(monkeypatch):
    r = FakeRunner()
    colors = []
    inputs = iter(["/color navy blue", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))

    assert run_chat_repl(r, on_color=lambda name: colors.append(name) or "Color changed.") == 0
    assert colors == ["navy blue"]
    assert r.closed == 1


def test_cli_enables_full_screen_ui_for_interactive_terminals(monkeypatch, tmp_path):
    class InteractiveTerminal:
        def isatty(self):
            return True

    calls = []
    monkeypatch.setattr(cli.sys, "stdin", InteractiveTerminal())
    monkeypatch.setattr(cli.sys, "stdout", InteractiveTerminal())
    monkeypatch.setattr(cli, "default_db_path", lambda: tmp_path / "state.sqlite3")
    monkeypatch.setattr(cli, "CliChatRunner", lambda **_kwargs: object())
    monkeypatch.setattr(
        chat_repl,
        "run_chat_repl",
        lambda _runner, **kwargs: calls.append(kwargs) or 0,
    )
    args = Namespace(
        json=False,
        plain=False,
        quiet=False,
        verbose=False,
        no_color=False,
        llm=None,
        limit=None,
    )

    assert cli._run_chat(args, tmp_path / "config.json") == 0
    assert calls[0]["use_tui"] is True


def test_cli_preserves_plain_output_in_interactive_terminals(monkeypatch, tmp_path):
    class InteractiveTerminal:
        def isatty(self):
            return True

    calls = []
    monkeypatch.setattr(cli.sys, "stdin", InteractiveTerminal())
    monkeypatch.setattr(cli.sys, "stdout", InteractiveTerminal())
    monkeypatch.setattr(cli, "default_db_path", lambda: tmp_path / "state.sqlite3")
    monkeypatch.setattr(cli, "CliChatRunner", lambda **_kwargs: object())
    monkeypatch.setattr(
        chat_repl,
        "run_chat_repl",
        lambda _runner, **kwargs: calls.append(kwargs) or 0,
    )
    args = Namespace(
        json=False,
        plain=True,
        quiet=False,
        verbose=False,
        no_color=False,
        llm=None,
        limit=None,
    )

    assert cli._run_chat(args, tmp_path / "config.json") == 0
    assert calls[0]["use_tui"] is False


def test_full_screen_mode_uses_existing_command_dispatch(monkeypatch):
    runner = FakeRunner()
    received_output = []

    def run_session(session, **_kwargs):
        from mailer.core.chat import ChatIO

        inputs = iter(["/review", "/exit"])
        return session(
            ChatIO(
                lambda _prompt="", **_hint: next(inputs),
                lambda *values, **_kwargs: received_output.append(" ".join(map(str, values))),
                lambda _prompt="": "",
            ),
            lambda: None,
            lambda _name: "Color changed.",
        )

    monkeypatch.setattr(terminal_ui, "run_terminal_chat", run_session)

    assert run_chat_repl(runner, use_tui=True) == 0
    assert any(call[0] == "review" for call in runner.calls)
    assert any("m1" in line for line in received_output)
    assert runner.closed == 1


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
