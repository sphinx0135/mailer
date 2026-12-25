from __future__ import annotations

import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

from mailer import __version__
from mailer import _resolve_version, _version_from_pyproject

ROOT = Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)["project"]["version"]


def test_version_matches_installed_package_metadata_and_pyproject():
    assert __version__ == metadata.version("mailer")
    assert __version__ == _pyproject_version()


def test_version_fallback_reads_bundled_pyproject(monkeypatch, tmp_path):
    import mailer

    monkeypatch.setattr(mailer.metadata, "version", lambda _name: (_ for _ in ()).throw(metadata.PackageNotFoundError))
    monkeypatch.setattr(mailer.sys, "_MEIPASS", str(tmp_path), raising=False)
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n', encoding="utf-8")
    assert _version_from_pyproject() == "9.8.7"
    assert _resolve_version() == "9.8.7"


def test_mailer_version_and_dash_version_print_same_value():
    sub = subprocess.run(
        [sys.executable, "-m", "mailer", "version"],
        capture_output=True, text=True, check=True,
    )
    flag = subprocess.run(
        [sys.executable, "-m", "mailer", "--version"],
        capture_output=True, text=True, check=True,
    )
    assert f"version: {__version__}" in sub.stdout
    assert f"mailer {__version__}" in flag.stdout
