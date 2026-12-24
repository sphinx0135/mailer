from __future__ import annotations

from mailer.chat_repl import run_chat_repl
from mailer.cli import CliChatRunner
from mailer.core.config import AppConfig, save_config


def _make_runner(tmp_path):
    cfg_path = tmp_path / 'config.json'
    save_config(cfg_path, AppConfig())
    return CliChatRunner(config_path=cfg_path, db_path=tmp_path / 'state.sqlite3')


def test_close_removes_dead_runtime_fields_and_is_idempotent(tmp_path):
    runner = _make_runner(tmp_path)
    assert not hasattr(runner, '_runtime')
    assert not hasattr(runner, '_runtime_model')
    assert runner._closed is False
    runner.close()
    assert runner._closed is True
    runner.close()
    assert runner._closed is True


def test_close_never_stops_external_or_managed_runtime(tmp_path, monkeypatch):
    from mailer import cli

    def forbidden(*a, **k):
        raise AssertionError('chat adapter must never stop an Ollama runtime')

    monkeypatch.setattr(cli.OllamaRuntime, 'stop_session', forbidden)
    runner = _make_runner(tmp_path)
    runner.close()
    runner.close()


def test_repl_closes_real_adapter_on_exit(tmp_path, monkeypatch):
    runner = _make_runner(tmp_path)
    inputs = iter(['/exit'])
    monkeypatch.setattr('builtins.input', lambda *a: next(inputs))
    assert run_chat_repl(runner) == 0
    assert runner._closed is True
