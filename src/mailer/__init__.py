from __future__ import annotations

import sys
import tomllib
from importlib import metadata
from pathlib import Path

__all__ = ["__version__"]


def _version_from_pyproject() -> str | None:
    """Read the single version declaration for source runs and frozen builds."""
    candidates: list[Path] = []
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        candidates.append(Path(bundle) / "pyproject.toml")
    candidates.extend(parent / "pyproject.toml" for parent in Path(__file__).resolve().parents)
    for path in candidates:
        try:
            with path.open("rb") as fh:
                data = tomllib.load(fh)
        except (OSError, ValueError):
            continue
        version = data.get("project", {}).get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    return None


def _resolve_version() -> str:
    try:
        return metadata.version("mailer")
    except metadata.PackageNotFoundError:
        pass
    return _version_from_pyproject() or "0.0.0"


__version__ = _resolve_version()
