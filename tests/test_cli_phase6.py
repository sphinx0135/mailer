
import json
import os
import subprocess
import sys
from pathlib import Path


def _run(args, cwd, env):
    return subprocess.run([sys.executable, "-m", "mailer", *args], cwd=cwd, env=env, capture_output=True, text=True)


def test_cli_init_noninteractive_and_apply_confirm_guard(tmp_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd() / "src")
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    env["XDG_CONFIG_HOME"] = str(tmp_path / "cfg")
    env["XDG_STATE_HOME"] = str(tmp_path / "state")

    # init in non-interactive mode
    r = _run(["--json", "init"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    payload = json.loads(r.stdout)
    assert payload["ok"] is True
    config_path = Path(payload["config_path"])
    assert config_path.exists()

    # doctor (should work without IMAP secrets and report config/db paths)
    r = _run(["--json", "doctor"], cwd=Path.cwd(), env=env)
    payload = json.loads(r.stdout)
    assert "checks" in payload

    # classify from fixture (dry-run)
    fixture = Path.cwd() / "tests" / "fixtures" / "sample_messages.json"
    r = _run(["--json", "classify", "--input-json", str(fixture), "--llm", "mock"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    payload = json.loads(r.stdout)
    assert payload["ok"] is True
    assert payload["counts"]["classified"] == 5

    # apply without confirmation should be refused in non-interactive/json mode
    r = _run(["--json", "apply"], cwd=Path.cwd(), env=env)
    assert r.returncode == 2
    payload = json.loads(r.stdout)
    assert payload["ok"] is False
    assert "confirmation" in payload["error"].lower()

    # rules/accounts/config commands basic smoke
    r = _run(["--json", "rules", "add", "promo@shop.example", "Promotions"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    r = _run(["--json", "rules", "list"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    rules = json.loads(r.stdout)["rules"]
    assert any(x["sender_address"] == "promo@shop.example" for x in rules)
    r = _run(["--json", "accounts"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    r = _run(["--json", "config", "path"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0

def test_cli_classify_skips_already_classified(tmp_path):
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path.cwd() / "src")
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    fixture = Path.cwd() / "tests" / "fixtures" / "sample_messages.json"

    r0 = _run(["--json", "init"], cwd=Path.cwd(), env=env)
    assert r0.returncode == 0

    r = _run(["--json", "classify", "--input-json", str(fixture), "--llm", "mock"], cwd=Path.cwd(), env=env)
    assert r.returncode == 0
    first = json.loads(r.stdout)
    assert first["counts"]["total"] == 5

    r2 = _run(["--json", "classify", "--input-json", str(fixture), "--llm", "mock"], cwd=Path.cwd(), env=env)
    assert r2.returncode == 0
    second = json.loads(r2.stdout)
    assert second["counts"]["total"] == 0
    assert second["counts"]["classified"] == 0
