import sys
import json
from pathlib import Path

import pytest

from mailer import cli, setup_flows
from mailer.core import secrets
from mailer.core.config import AppConfig, LLMConfig, load_config, save_config
from mailer.llm import openai_compatible
from mailer.core.models import NormalizedMessage
from mailer.llm.openai_compatible import OpenAICompatibleClassifier
from mailer.llm.mock import MockClassifier


@pytest.fixture(autouse=True)
def _isolate_audit_log(monkeypatch, tmp_path):
    monkeypatch.setenv("MAILER_AUDIT_LOG", str(tmp_path / "audit.log.jsonl"))


class _InteractiveInput:
    def isatty(self):
        return True


def test_connect_configures_llm_without_relogging_gmail(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    credentials_path = tmp_path / "credentials.json"
    credentials_path.write_text("{}", encoding="utf-8")
    cfg = AppConfig()
    cfg.provider.type = "gmail"
    cfg.provider.account_id = "existing-gmail"
    cfg.provider.gmail_credentials_file = str(credentials_path)
    cfg.provider.gmail_token_file = str(tmp_path / "gmail-token.json")
    save_config(config_path, cfg)
    monkeypatch.chdir(tmp_path)
    prompts = iter(
        [
            "openai_compatible",
            "https://llm.example/v1",
            "2",
        ]
    )
    stored_keys = []
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": "test-api-key")
    monkeypatch.setattr(
        cli,
        "_test_gmail_connection",
        lambda _provider: (_ for _ in ()).throw(AssertionError("connect must not log into Gmail")),
        raising=False,
    )
    monkeypatch.setattr(setup_flows, "list_models", lambda _config, api_key=None: ["model-one", "model-two"], raising=False)
    monkeypatch.setattr(setup_flows, "store_llm_api_key", lambda provider, secret: stored_keys.append((provider, secret)), raising=False)

    assert cli.main(["connect"]) == 0

    saved = load_config(config_path)
    assert saved.provider.type == "gmail"
    assert saved.provider.account_id == "existing-gmail"
    assert saved.provider.gmail_credentials_file == str(credentials_path)
    assert saved.llm.provider == "openai_compatible"
    assert saved.llm.base_url == "https://llm.example/v1"
    assert saved.llm.model == "model-two"
    assert stored_keys == [("openai_compatible", "test-api-key")]
    assert "test-api-key" not in config_path.read_text(encoding="utf-8")


def test_login_command_is_available():
    try:
        args = cli.build_parser().parse_args(["login"])
    except SystemExit:
        args = None
    assert args is not None
    assert args.command == "login"


def test_login_configures_gmail_without_changing_llm(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    credentials_path = tmp_path / "credentials.json"
    credentials_path.write_text("{}", encoding="utf-8")
    cfg = AppConfig()
    cfg.llm.provider = "openai_compatible"
    cfg.llm.base_url = "https://llm.example/v1"
    cfg.llm.model = "selected-model"
    save_config(config_path, cfg)
    prompts = iter(
        [
            "personal",
            str(credentials_path),
            str(tmp_path / "gmail-token.json"),
        ]
    )
    checked_gmail = []
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))
    monkeypatch.setattr(setup_flows, "_test_gmail_connection", lambda provider: checked_gmail.append(provider), raising=False)

    assert cli.main(["login"]) == 0
    saved = load_config(config_path)
    assert saved.provider.type == "gmail"
    assert saved.provider.account_id == "personal"
    assert saved.provider.gmail_credentials_file == str(credentials_path)
    assert saved.provider.gmail_token_file == str(tmp_path / "gmail-token.json")
    assert saved.llm.provider == "openai_compatible"
    assert saved.llm.base_url == "https://llm.example/v1"
    assert saved.llm.model == "selected-model"
    assert checked_gmail[0].account_id == "personal"


def test_bare_cli_launches_chat_when_interactive(monkeypatch):
    dispatched = []
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    monkeypatch.setattr(
        cli,
        "_run_chat",
        lambda args, _path: dispatched.append(args.command) or 0,
        raising=False,
    )

    assert cli.main([]) == 0
    assert dispatched == ["chat"]


def test_bare_cli_shows_help_when_noninteractive(monkeypatch, capsys):
    class NonInteractiveInput:
        def isatty(self):
            return False

    monkeypatch.setattr(cli.sys, "stdin", NonInteractiveInput())
    monkeypatch.setattr(
        cli,
        "_run_chat",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not launch the REPL")),
        raising=False,
    )

    assert cli.main([]) == 0
    assert "usage: mailer" in capsys.readouterr().out.lower()


def test_connect_prefers_environment_key_without_prompting_or_storing(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    prompts = iter(
        [
            "openai_compatible",
            "https://llm.example/v1",
            "1",
        ]
    )
    checked_keys = []
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(prompts))
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": (_ for _ in ()).throw(AssertionError("must not prompt")))
    monkeypatch.setattr(
        setup_flows,
        "list_models",
        lambda _config, api_key=None: checked_keys.append(api_key) or ["model-one"],
        raising=False,
    )
    monkeypatch.setattr(
        setup_flows,
        "store_llm_api_key",
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError("must not store")),
        raising=False,
    )
    monkeypatch.setenv("mailer_LLM_API_KEY", "environment-key")

    assert cli.main(["connect"]) == 0
    assert checked_keys == ["environment-key"]


def test_connect_parser_exposes_the_guided_command():
    args = cli.build_parser().parse_args(["connect"])
    assert args.command == "connect"


def test_classify_uses_connected_provider_and_model_by_default(monkeypatch, tmp_path):
    config_path = tmp_path / "config.json"
    db_path = tmp_path / "state.sqlite3"
    cfg = AppConfig()
    cfg.llm.provider = "openai_compatible"
    cfg.llm.model = "selected-model"
    save_config(config_path, cfg)
    selected = []
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli, "default_db_path", lambda: db_path)
    monkeypatch.setattr(
        cli,
        "_make_classifier",
        lambda _cfg, name, **_kwargs: selected.append((name, _cfg.llm.model)) or MockClassifier(),
    )
    fixture = Path(__file__).parent / "fixtures" / "sample_messages.json"

    assert cli.main(["classify", "--input-json", str(fixture)]) == 0
    assert selected == [("openai_compatible", "selected-model")]


def test_connect_rejects_json_mode_before_prompting(monkeypatch, tmp_path, capsys):
    config_path = tmp_path / "config.json"
    monkeypatch.setattr(cli, "default_config_path", lambda: config_path)
    monkeypatch.setattr(cli.sys, "stdin", _InteractiveInput())

    assert cli.main(["--json", "connect"]) == 2
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert not config_path.exists()


def test_list_models_uses_openai_compatible_models_endpoint_and_api_key(monkeypatch):
    requests = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"data":[{"id":"model-a"},{"id":"model-b"}]}'

    def fake_urlopen(request, timeout):
        requests.append((request, timeout))
        return Response()

    monkeypatch.setattr("mailer.llm.openai_compatible.urllib.request.urlopen", fake_urlopen)

    list_models = getattr(openai_compatible, "list_models", None)
    assert callable(list_models)
    assert list_models(LLMConfig(base_url="https://llm.example/v1"), api_key="secret") == [
        "model-a",
        "model-b",
    ]
    request, timeout = requests[0]
    assert request.full_url == "https://llm.example/v1/models"
    assert request.get_header("Authorization") == "Bearer secret"
    assert timeout == 60


def test_ollama_model_discovery_does_not_require_a_keyring(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"data":[{"id":"local-model"}]}'

    def fail_keyring_lookup(**_kwargs):
        raise AssertionError("Ollama must not read an API key")

    monkeypatch.setattr(openai_compatible, "get_llm_api_key", fail_keyring_lookup)
    monkeypatch.setattr("mailer.llm.openai_compatible.urllib.request.urlopen", lambda *_args, **_kwargs: Response())

    assert openai_compatible.list_models(
        LLMConfig(provider="ollama_external", base_url="http://localhost:11434/v1")
    ) == ["local-model"]


def test_llm_keyring_credentials_are_resolved_after_environment(monkeypatch):
    stored = {}

    class FakeKeyring:
        @staticmethod
        def set_password(service, username, password):
            stored[(service, username)] = password

        @staticmethod
        def get_password(service, username):
            return stored.get((service, username))

    monkeypatch.setitem(sys.modules, "keyring", FakeKeyring)
    monkeypatch.delenv("mailer_LLM_API_KEY", raising=False)

    assert callable(getattr(secrets, "store_llm_api_key", None))
    assert callable(getattr(secrets, "get_llm_api_key", None))
    secrets.store_llm_api_key(provider="openai_compatible", secret="saved-secret")
    assert secrets.get_llm_api_key(provider="openai_compatible", env_name="mailer_LLM_API_KEY") == "saved-secret"

    monkeypatch.setenv("mailer_LLM_API_KEY", "environment-secret")
    assert secrets.get_llm_api_key(provider="openai_compatible", env_name="mailer_LLM_API_KEY") == "environment-secret"


def test_classifier_uses_saved_llm_keyring_credential(monkeypatch):
    class FakeKeyring:
        @staticmethod
        def get_password(service, username):
            assert service == "mailer"
            assert username == "llm:openai_compatible"
            return "saved-secret"

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"choices":[{"message":{"content":"[{\\\"id\\\":\\\"m1\\\",\\\"category\\\":\\\"Promotions\\\",\\\"confidence\\\":0.9}]"}}]}'

    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return Response()

    monkeypatch.setitem(sys.modules, "keyring", FakeKeyring)
    monkeypatch.delenv("mailer_LLM_API_KEY", raising=False)
    monkeypatch.setattr("mailer.llm.openai_compatible.urllib.request.urlopen", fake_urlopen)
    classifier = OpenAICompatibleClassifier(
        LLMConfig(provider="openai_compatible", model="model-a", base_url="https://llm.example/v1")
    )

    classifier.classify_batch(
        [NormalizedMessage(provider="gmail", account_id="personal", message_id="m1", subject="Sale")]
    )

    assert requests[0].get_header("Authorization") == "Bearer saved-secret"


def test_managed_ollama_does_not_receive_remote_api_key(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"choices":[{"message":{"content":"[{\\\"id\\\":\\\"m1\\\",\\\"category\\\":\\\"Promotions\\\",\\\"confidence\\\":0.9}]"}}]}'

    requests = []

    def fake_urlopen(request, timeout):
        requests.append(request)
        return Response()

    monkeypatch.setenv("mailer_LLM_API_KEY", "remote-secret")
    monkeypatch.setattr("mailer.llm.openai_compatible.urllib.request.urlopen", fake_urlopen)
    classifier = OpenAICompatibleClassifier(
        LLMConfig(provider="ollama_managed", model="local-model", base_url="http://localhost:11434/v1")
    )

    classifier.classify_batch(
        [NormalizedMessage(provider="gmail", account_id="personal", message_id="m1", subject="Sale")]
    )

    assert requests[0].get_header("Authorization") is None
