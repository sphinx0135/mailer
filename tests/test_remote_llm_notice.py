from __future__ import annotations

import json
from pathlib import Path

import pytest

from mailer import cli, setup_flows
from mailer.chat_repl import run_chat_repl
from mailer.core.config import AppConfig, save_config
from mailer.llm.mock import MockClassifier

FIXTURE = Path(__file__).parent / "fixtures" / "sample_messages.json"


def _configure(tmp_path, monkeypatch, *, base_url: str, provider: str = "openai_compatible"):
    cfg = AppConfig()
    cfg.llm.provider = provider
    cfg.llm.base_url = base_url
    cfg.llm.model = "remote-model" if provider == "openai_compatible" else "local-model"
    cfg_path = tmp_path / "config.json"
    save_config(cfg_path, cfg)
    monkeypatch.setattr(cli, "default_config_path", lambda: cfg_path)
    monkeypatch.setattr(cli, "default_db_path", lambda: tmp_path / "state.sqlite3")
    monkeypatch.setattr(cli, "_make_classifier", lambda *a, **k: MockClassifier())
    return cfg_path


def test_remote_host_notice_printed_once_per_classify_command(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch, base_url="https://api.example.com/v1")

    assert cli.main(["classify", "--input-json", str(FIXTURE)]) == 0
    out = capsys.readouterr().out
    notice = "Notice: sender, subject and preview text are sent to `api.example.com`."
    assert out.count(notice) == 1
    assert "Use a local Ollama model to keep everything on this machine." in out


def test_remote_host_notice_in_json_mode_goes_to_stderr(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch, base_url="https://api.example.com/v1")

    assert cli.main(["--json", "classify", "--input-json", str(FIXTURE)]) == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert "Notice: sender, subject and preview text are sent to `api.example.com`." in captured.err
    assert "Notice:" not in captured.out


@pytest.mark.parametrize(
    "provider,base_url",
    [
        ("ollama_external", "http://localhost:11434/v1"),
        ("ollama_external", "http://127.0.0.1:11434/v1"),
        ("ollama_external", "http://127.42.1.9:11434/v1"),
        ("ollama_external", "http://[::1]:11434/v1"),
        ("ollama_managed", "http://127.0.0.1:49152/v1"),
    ],
)
def test_local_endpoints_print_no_notice(tmp_path, monkeypatch, capsys, provider, base_url):
    _configure(tmp_path, monkeypatch, base_url=base_url, provider=provider)

    assert cli.main(["classify", "--input-json", str(FIXTURE)]) == 0
    assert "Notice:" not in capsys.readouterr().out


def test_mock_classifier_prints_no_notice_even_with_remote_url(tmp_path, monkeypatch, capsys):
    cfg_path = _configure(tmp_path, monkeypatch, base_url="https://api.example.com/v1")
    cfg = cli.load_config(cfg_path)
    cfg.llm.model = ""
    save_config(cfg_path, cfg)

    assert cli.main(["classify", "--input-json", str(FIXTURE)]) == 0
    assert "Notice:" not in capsys.readouterr().out


def test_chat_classify_shows_remote_notice_once_per_command(tmp_path, monkeypatch, capsys):
    _configure(tmp_path, monkeypatch, base_url="https://api.example.com/v1")
    monkeypatch.setattr(cli, "_make_provider", lambda cfg: type("P", (), {
        "authenticate": lambda self: None,
        "list_targets": lambda self, target: type("Page", (), {"message_ids": ["m1"]})(),
        "fetch_summaries": lambda self, ids: [cli.NormalizedMessage(provider="imap", account_id="default", message_id="m1", subject="promo")],
        "close": lambda self: None,
    })())
    inputs = iter(["/classify", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))

    runner = cli.CliChatRunner(config_path=tmp_path / "config.json", db_path=tmp_path / "state.sqlite3")
    assert run_chat_repl(runner) == 0
    out = capsys.readouterr().out
    assert out.count("Notice: sender, subject and preview text are sent to `api.example.com`.") == 1


class _InteractiveInput:
    def isatty(self):
        return True


def test_connect_http_non_local_with_api_key_warns(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "default_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    prompts = iter(["openai_compatible", "http://api.example.com/v1", "1"])
    monkeypatch.setattr("builtins.input", lambda *a: next(prompts))
    monkeypatch.setattr("getpass.getpass", lambda *a: "secret-key")
    monkeypatch.setattr(setup_flows, "list_models", lambda *a, **k: ["model-one"], raising=False)
    monkeypatch.setattr(setup_flows, "store_llm_api_key", lambda **k: None, raising=False)

    assert cli.main(["connect"]) == 0
    out = capsys.readouterr().out
    assert "Warning:" in out
    assert "http://" in out
    assert "api.example.com" in out
    assert "API key" in out
    assert "secret-key" not in out


def test_connect_https_non_local_does_not_warn(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "default_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    prompts = iter(["openai_compatible", "https://api.example.com/v1", "1"])
    monkeypatch.setattr("builtins.input", lambda *a: next(prompts))
    monkeypatch.setattr("getpass.getpass", lambda *a: "secret-key")
    monkeypatch.setattr(setup_flows, "list_models", lambda *a, **k: ["model-one"], raising=False)
    monkeypatch.setattr(setup_flows, "store_llm_api_key", lambda **k: None, raising=False)

    assert cli.main(["connect"]) == 0
    assert "Warning:" not in capsys.readouterr().out
