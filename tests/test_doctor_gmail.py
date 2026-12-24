from mailer.core.config import AppConfig
from mailer.core.contracts import MessageSummaryPage
from mailer.core import doctor


class _FakeOllama:
    def detect(self):
        return type("OllamaStatus", (), {"detail": "not installed"})()


def _check(result, name):
    return next(check for check in result["checks"] if check["name"] == name)


def test_gmail_doctor_confirms_oauth_and_inbox_access(monkeypatch):
    calls = []

    class FakeGmailProvider:
        def __init__(self, config):
            self.config = config

        def authenticate(self):
            calls.append("authenticate")

        def list_targets(self, target):
            calls.append(target)
            return MessageSummaryPage(message_ids=[])

    monkeypatch.setattr(doctor, "OllamaRuntime", _FakeOllama)
    monkeypatch.setattr("mailer.providers.gmail.GmailProvider", FakeGmailProvider)
    monkeypatch.setattr("mailer.providers.gmail.GmailConfig", lambda **kwargs: kwargs)
    cfg = AppConfig()
    cfg.provider.type = "gmail"
    cfg.provider.account_id = "personal"
    cfg.provider.gmail_credentials_file = "credentials.json"
    cfg.provider.gmail_token_file = "token.json"

    result = doctor.run_doctor(cfg)

    assert _check(result, "provider_auth")["ok"] is True
    assert calls[0] == "authenticate"
    assert calls[1].max_messages == 1
    assert calls[1].unread_only is False


def test_gmail_doctor_surfaces_authorization_errors(monkeypatch):
    class FakeGmailProvider:
        def __init__(self, _config):
            pass

        def authenticate(self):
            raise RuntimeError("consent required")

    monkeypatch.setattr(doctor, "OllamaRuntime", _FakeOllama)
    monkeypatch.setattr("mailer.providers.gmail.GmailProvider", FakeGmailProvider)
    monkeypatch.setattr("mailer.providers.gmail.GmailConfig", lambda **kwargs: kwargs)
    cfg = AppConfig()
    cfg.provider.type = "gmail"
    cfg.provider.gmail_credentials_file = "credentials.json"
    cfg.provider.gmail_token_file = "token.json"

    result = doctor.run_doctor(cfg)

    check = _check(result, "provider_auth")
    assert check["ok"] is False
    assert "consent required" in check["detail"]
