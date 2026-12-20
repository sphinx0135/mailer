import json
import os
from pathlib import Path

import pytest

from mailer.runtime.ollama import OllamaConfig, OllamaRuntime, cleanup_stale_lockfiles


def test_ollama_runtime_detect_no_binary(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    monkeypatch.setattr("pathlib.Path.exists", lambda self: False)
    runtime = OllamaRuntime(OllamaConfig())
    status = runtime.detect()
    assert status.running is False
    assert "not installed" in status.detail.lower()


def test_ollama_runtime_start_session_no_binary(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    monkeypatch.setattr("pathlib.Path.exists", lambda self: False)
    runtime = OllamaRuntime(OllamaConfig())
    with pytest.raises(RuntimeError, match="Ollama not installed"):
        runtime.start_session(model="llama3")


def test_detect_external_instance_read_only(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "ollama")

    class _Resp:
        status = 200
        def read(self): return b'{"version":"0.5.0"}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp())
    status = OllamaRuntime(OllamaConfig()).detect()
    assert status.running is True
    assert status.managed is False
    assert status.endpoint == "http://127.0.0.1:11434"


def test_start_session_uses_external_without_launch(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "ollama")

    class _Resp:
        status = 200
        def read(self): return b'{"version":"0.5.0"}'
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: _Resp())
    launched = []
    monkeypatch.setattr("subprocess.Popen", lambda *a, **k: launched.append((a, k)))
    status = OllamaRuntime(OllamaConfig()).start_session(model="llama3.2")
    assert status.managed is False
    assert status.endpoint == "http://127.0.0.1:11434"
    assert launched == []


def test_managed_session_writes_and_removes_lockfile(tmp_path, monkeypatch):
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr("shutil.which", lambda _: "ollama")
    monkeypatch.setattr(OllamaRuntime, "_probe", lambda self, endpoint: None if endpoint.startswith("http://127.0.0.1:11434") else {"version": "test"})
    monkeypatch.setattr(OllamaRuntime, "_pick_free_port", lambda self: 32123)
    monkeypatch.setattr(OllamaRuntime, "list_models", lambda self: ["llama3.2"])

    class _P:
        pid = 4242
        def poll(self): return None
        def terminate(self): self.terminated = True
        def wait(self, timeout=None): return 0
        def kill(self): return None

    popen_calls = {}
    def fake_popen(cmd, **kwargs):
        popen_calls["cmd"] = cmd
        popen_calls["kwargs"] = kwargs
        return _P()

    monkeypatch.setattr("subprocess.Popen", fake_popen)

    rt = OllamaRuntime(OllamaConfig())
    status = rt.start_session(model="llama3.2")
    lockfile = tmp_path / "mailer-ollama-locks" / "ollama-32123.lock"
    assert status.managed is True
    assert lockfile.exists()
    data = json.loads(lockfile.read_text())
    assert data["server_pid"] == 4242
    assert data["port"] == 32123

    rt.stop_session()
    assert not lockfile.exists()
    assert popen_calls["cmd"][1] == "serve"
    assert popen_calls["kwargs"]["env"]["OLLAMA_HOST"] == "127.0.0.1:32123"


def test_cleanup_stale_lockfiles_removes_dead_owner(tmp_path, monkeypatch):
    lockdir = tmp_path / "mailer-ollama-locks"
    lockdir.mkdir()
    lockfile = lockdir / "ollama-12345.lock"
    lockfile.write_text(json.dumps({"owner_pid": 999999, "server_pid": 999998, "server_start_time": 1, "port": 12345}))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr("mailer.runtime.ollama._pid_alive", lambda pid: False)
    cleaned = cleanup_stale_lockfiles()
    assert not lockfile.exists()
    assert str(lockfile) in cleaned


def test_cleanup_stale_lockfiles_keeps_live_owner(tmp_path, monkeypatch):
    lockdir = tmp_path / "mailer-ollama-locks"
    lockdir.mkdir()
    lockfile = lockdir / "ollama-12345.lock"
    lockfile.write_text(json.dumps({"owner_pid": os.getpid(), "server_pid": 999998, "server_start_time": 1, "port": 12345}))
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr("mailer.runtime.ollama._pid_alive", lambda pid: True)
    cleaned = cleanup_stale_lockfiles()
    assert lockfile.exists()
    assert cleaned == []


def test_estimate_memory_fit_returns_tuple():
    fits, msg = OllamaRuntime(OllamaConfig()).estimate_memory_fit("llama3.2-8b")
    assert isinstance(fits, bool)
    assert isinstance(msg, str)
