from __future__ import annotations

import asyncio
import io
import urllib.error

import pytest

from mailer.chat_repl import run_chat_repl
from mailer.core import secrets
from mailer.core.config import LLMConfig
from mailer.llm.openai_compatible import LLMConnectionError, list_models
from mailer.terminal_ui import MailerTuiApp
from tests.fakes.fake_chat_runner import FakeRunner


def test_redact_error_text_control_chars_truncation_and_normal_messages():
    assert secrets.redact_error_text("ValueError: bad input", secrets=()) == "ValueError: bad input"
    assert secrets.redact_error_text("bad\x00\x1f\x7f text\r\n", secrets=()) == "bad text"
    long_text = "x" * 500
    redacted = secrets.redact_error_text(long_text, secrets=())
    assert len(redacted) <= 200
    assert redacted.endswith("...")


def test_redact_error_text_removes_known_secrets_and_bearer_tokens():
    text = "server said Bearer tok-abc-123 and sk-live-xyz-789"
    redacted = secrets.redact_error_text(text, secrets=["sk-live-xyz-789"])
    assert "sk-live-xyz-789" not in redacted
    assert "tok-abc-123" not in redacted
    assert redacted.count("[REDACTED]") == 2


def test_list_models_redacts_api_key_and_bearer_token_in_http_error(monkeypatch):
    body = b'{"error":"Bearer tok-server-999\\u0007 key sk-live-xyz-789"}'

    def fake_urlopen(_request, timeout):
        raise urllib.error.HTTPError(
            "https://api.example.com/v1/models",
            401,
            "Unauthorized",
            {},
            io.BytesIO(body),
        )

    monkeypatch.setattr("mailer.llm.openai_compatible.urllib.request.urlopen", fake_urlopen)
    with pytest.raises(LLMConnectionError) as exc_info:
        list_models(LLMConfig(base_url="https://api.example.com/v1"), api_key="sk-live-xyz-789")
    message = str(exc_info.value)
    assert message.startswith("Model discovery failed with HTTP 401")
    assert "sk-live-xyz-789" not in message
    assert "tok-server-999" not in message
    assert "[REDACTED]" in message
    assert all(ch.isprintable() or ch == " " for ch in message)
    assert exc_info.value.__cause__ is None


def test_repl_generic_error_line_redacts_secrets(monkeypatch, capsys):
    monkeypatch.setenv("mailer_LLM_API_KEY", "sk-env-secret-123")
    runner = FakeRunner()

    def boom(*_a, **_k):
        raise RuntimeError("server echoed Bearer tok-repl-456 and sk-env-secret-123")

    runner.review = boom
    inputs = iter(["/review", "/exit"])
    monkeypatch.setattr("builtins.input", lambda *a: next(inputs))
    assert run_chat_repl(runner) == 0
    out = capsys.readouterr().out
    assert "tok-repl-456" not in out
    assert "sk-env-secret-123" not in out
    assert "[REDACTED]" in out
    assert "Error: RuntimeError:" in out


def test_tui_session_error_redacts_secrets(monkeypatch):
    monkeypatch.setenv("mailer_LLM_API_KEY", "sk-env-secret-123")

    def session(*_args):
        raise RuntimeError("server echoed Bearer tok-tui-789 and sk-env-secret-123")

    async def interact():
        app = MailerTuiApp(session=session)
        async with app.run_test() as pilot:
            await pilot.pause()
            transcript = "\n".join(app.transcript_entries)
            assert "tok-tui-789" not in transcript
            assert "sk-env-secret-123" not in transcript
            assert "[REDACTED]" in transcript

    asyncio.run(interact())


class _InteractiveInput:
    def isatty(self):
        return True


def test_connect_error_output_redacts_secrets(monkeypatch, tmp_path, capsys):
    from mailer import cli, setup_flows

    monkeypatch.setenv("mailer_LLM_API_KEY", "sk-env-secret-123")
    monkeypatch.setattr(cli, "default_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    prompts = iter(["openai_compatible", "https://api.example.com/v1", "1"])
    monkeypatch.setattr("builtins.input", lambda *a: next(prompts))
    monkeypatch.setattr("getpass.getpass", lambda *a: "")

    def boom(*_a, **_k):
        raise RuntimeError("server echoed Bearer tok-connect-111 and sk-env-secret-123")

    monkeypatch.setattr(setup_flows, "list_models", boom, raising=False)
    assert cli.main(["connect"]) == 1
    out = capsys.readouterr().out
    assert "tok-connect-111" not in out
    assert "sk-env-secret-123" not in out
    assert "[REDACTED]" in out


def test_login_error_output_redacts_secrets(monkeypatch, tmp_path, capsys):
    from mailer import cli, setup_flows

    monkeypatch.setenv("mailer_LLM_API_KEY", "sk-env-secret-123")
    credentials_path = tmp_path / "credentials.json"
    credentials_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "default_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    prompts = iter(["personal", str(credentials_path), str(tmp_path / "token.json")])
    monkeypatch.setattr("builtins.input", lambda *a: next(prompts))

    def boom(*_a, **_k):
        raise RuntimeError("server echoed Bearer tok-login-222 and sk-env-secret-123")

    monkeypatch.setattr(setup_flows, "_test_gmail_connection", boom, raising=False)
    assert cli.main(["login"]) == 1
    out = capsys.readouterr().out
    assert "tok-login-222" not in out
    assert "sk-env-secret-123" not in out
    assert "[REDACTED]" in out
