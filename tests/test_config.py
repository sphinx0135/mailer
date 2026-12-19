from pathlib import Path

import pytest

from inboxtriage.core.config import AppConfig, ConfigError, config_from_dict, save_config, load_config


def test_config_roundtrip(tmp_path: Path):
    p = tmp_path / "config.json"
    cfg = AppConfig()
    save_config(p, cfg)
    loaded = load_config(p)
    assert loaded.provider.type == "imap"
    assert loaded.behavior.confidence_threshold == 0.7


def test_rejects_managed_ollama_persisted_setting():
    with pytest.raises(ConfigError):
        config_from_dict({"provider": {"type": "imap", "account_id": "a"}, "managed_ollama_port": 12345})


def test_rejects_unsafe_auto_archive_category():
    with pytest.raises(ConfigError):
        config_from_dict(
            {
                "provider": {"type": "imap", "account_id": "a"},
                "behavior": {"auto_archive_categories": ["Personal"]},
            }
        )
