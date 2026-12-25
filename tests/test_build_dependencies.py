from __future__ import annotations

import builtins
import contextlib
import importlib.metadata
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from email.parser import Parser
from pathlib import Path

import pytest

from mailer.chat_repl import run_chat_repl
from tests.fakes.fake_chat_runner import FakeRunner

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENT_FILES = {
    "": "requirements.txt",
    "gmail": "requirements-gmail.txt",
    "graph": "requirements-graph.txt",
    "dev": "requirements-dev.txt",
}


def _requirement_lines(path: Path) -> list[str]:
    return [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _metadata_from_wheel(wheel: Path) -> str:
    with zipfile.ZipFile(wheel) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".dist-info/METADATA"))
        return zf.read(name).decode("utf-8")


def test_textual_import_failure_falls_back_to_plain_repl(monkeypatch, capsys):
    # Blocking the package via sys.modules=None avoids unbinding terminal_ui
    # from other tests that already hold a reference to the module object.
    monkeypatch.setitem(sys.modules, "mailer.terminal_ui", None)
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "textual" or name.startswith("textual."):
            raise ImportError("No module named 'textual'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.setattr("builtins.input", lambda *a: "/exit")

    runner = FakeRunner()
    assert run_chat_repl(runner, use_tui=True) == 0
    out = capsys.readouterr().out
    assert "Full-screen UI unavailable; using plain mode." in out
    assert "/exit" in out or "Commands:" in out
    assert "Textual" not in out


def test_build_sh_fails_when_provider_sdks_are_missing(tmp_path):
    bash = shutil.which("bash")
    if not bash:
        pytest.skip("bash is required to test build.sh")
    fake_python = tmp_path / "fake-python.sh"
    fake_python.write_text(
        '#!/usr/bin/env bash\n'
        'if [[ "$1" == "-m" && "$2" == "PyInstaller" ]]; then exit 0; fi\n'
        'exit 1\n',
        encoding="utf-8",
        newline="\n",
    )
    fake_python.chmod(0o755)
    env = os.environ.copy()
    env["PYTHON"] = str(fake_python).replace("\\", "/")
    env.pop("POWERSHELL", None)

    result = subprocess.run(
        [bash, "build.sh"], cwd=ROOT, env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Missing provider SDK modules:" in result.stderr
    assert 'python -m pip install -e ".[gmail,graph]"' in result.stderr
    assert 'python -m pip install -e ".[dev]"' not in result.stderr


@pytest.fixture(scope="module")
def built_distributions(tmp_path_factory):
    from setuptools import build_meta

    tmp = tmp_path_factory.mktemp("dist-build")
    pkg = tmp / "pkg"
    pkg.mkdir()
    for name in ["pyproject.toml", "MANIFEST.in", "README.md", "LICENSE.md", *REQUIREMENT_FILES.values()]:
        shutil.copy2(ROOT / name, pkg / name)
    shutil.copytree(
        ROOT / "src", pkg / "src",
        ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
    )
    dist = tmp / "dist"
    dist.mkdir()
    original = os.getcwd()
    os.chdir(pkg)
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            sdist_name = build_meta.build_sdist(str(dist))
            wheel_name = build_meta.build_wheel(str(dist))
    finally:
        os.chdir(original)
    return dist / sdist_name, dist / wheel_name


def test_sdist_includes_all_requirements_files(built_distributions):
    sdist, _ = built_distributions
    with tarfile.open(sdist) as tf:
        names = tf.getnames()
    for filename in REQUIREMENT_FILES.values():
        assert any(n.endswith("/" + filename) for n in names)


def test_wheel_and_installed_metadata_match_requirements_files(built_distributions):
    _, wheel = built_distributions
    parsed = Parser().parsestr(_metadata_from_wheel(wheel))
    actual_requires = set(parsed.get_all("Requires-Dist") or [])
    expected_requires = set()
    for extra, filename in REQUIREMENT_FILES.items():
        for line in _requirement_lines(ROOT / filename):
            expected_requires.add(line if not extra else f'{line}; extra == "{extra}"')
    assert actual_requires == expected_requires
    assert set(parsed.get_all("Provides-Extra") or []) == {"gmail", "graph", "dev"}

    # Also confirm the installed distribution metadata (if present) agrees.
    try:
        installed = importlib.metadata.metadata("mailer")
        installed_requires = set(importlib.metadata.requires("mailer") or [])
    except importlib.metadata.PackageNotFoundError:
        return
    assert installed.get_all("Provides-Extra") == ["gmail", "graph", "dev"] or set(
        installed.get_all("Provides-Extra") or []
    ) == {"gmail", "graph", "dev"}
    assert installed_requires == expected_requires


def test_wheel_installs_into_clean_venv_and_runs_version(built_distributions):
    _, wheel = built_distributions
    tmp = wheel.parent
    venv = tmp / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True)
    site_packages = venv / "Lib" / "site-packages"
    with zipfile.ZipFile(wheel) as zf:
        zf.extractall(site_packages)
    env = os.environ.copy()
    env["PYTHONPATH"] = str(site_packages)
    result = subprocess.run(
        [str(venv / "Scripts" / "python.exe"), "-m", "mailer", "version"],
        capture_output=True, text=True, env=env,
    )
    assert result.returncode == 0
    assert "ok: True" in result.stdout
    assert "version:" in result.stdout


def test_no_tracked_mailer_spec_and_no_duplicate_dependency_declarations():
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    assert "mailer.spec" not in tracked
    for path in tracked:
        if not path.startswith("tests/") and path.endswith((".py", ".sh", ".ps1", ".toml", ".md", ".txt")):
            content = (ROOT / path).read_text(encoding="utf-8", errors="replace")
            assert "mailer.spec" not in content
    assert "mailer.spec" in (ROOT / ".gitignore").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'dynamic = ["dependencies", "optional-dependencies"]' in pyproject
    for filename in REQUIREMENT_FILES.values():
        for line in _requirement_lines(ROOT / filename):
            if line.startswith("-"):
                continue
            package = line.split(">")[0].split("=")[0].strip()
            assert f'"{package}>=' not in pyproject
