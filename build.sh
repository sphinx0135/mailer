#!/usr/bin/env bash
set -euo pipefail

case "$(uname -s)" in
    MINGW*|MSYS*|CYGWIN*) ;;
    *)
        echo "This script builds the Windows executable/installer; run it from Git Bash on Windows." >&2
        exit 1
        ;;
esac

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$repo_root"

if [[ -n "${PYTHON:-}" ]]; then
    python_cmd=("$PYTHON")
elif command -v py >/dev/null 2>&1; then
    python_cmd=(py -3)
elif command -v python >/dev/null 2>&1; then
    python_cmd=(python)
else
    echo "Python was not found. Install Python or set PYTHON to its executable." >&2
    exit 1
fi

echo "[check] Python/PyInstaller"
"${python_cmd[@]}" -m PyInstaller --version >/dev/null

echo "[check] provider SDKs"
missing_sdks=()
for module in googleapiclient google_auth_oauthlib msal; do
    if ! "${python_cmd[@]}" -c "import ${module}" >/dev/null 2>&1; then
        missing_sdks+=("$module")
    fi
done
if [[ ${#missing_sdks[@]} -gt 0 ]]; then
    echo "Missing provider SDK modules: ${missing_sdks[*]}" >&2
    echo "Install them with: python -m pip install -e \".[gmail,graph]\"" >&2
    exit 1
fi

echo "[check] tests"
if ! PYTHONPATH=src "${python_cmd[@]}" -m pytest -q; then
    echo "Tests failed (or pytest is missing). Install test dependencies with: python -m pip install -e \".[dev]\"" >&2
    exit 1
fi

echo "[build] clean"
rm -rf build dist
find src tests -type d \( -name '__pycache__' -o -name '.pytest_cache' \) -prune -exec rm -rf {} + 2>/dev/null || true

echo "[build] pyinstaller (onefile)"
icon_args=()
if [[ -f assets/mailer.ico ]]; then
    icon_args=(--icon "assets/mailer.ico")
else
    echo "[warn] assets/mailer.ico not found; building without custom icon (place your icon at assets/mailer.ico)"
fi
"${python_cmd[@]}" -m PyInstaller --noconfirm --clean --name mailer --onefile --console --paths src --collect-submodules mailer --add-data "pyproject.toml;." ${icon_args[@]+"${icon_args[@]}"} src/mailer/__main__.py

if [[ ! -f dist/mailer.exe ]]; then
    echo "Build finished, but dist/mailer.exe was not created." >&2
    exit 1
fi

if ! app_version="$("${python_cmd[@]}" -c "from mailer import __version__; print(__version__)")"; then
    echo "Could not read the app version with the selected Python." >&2
    exit 1
fi

if [[ -n "${POWERSHELL:-}" ]]; then
    powershell_cmd="$POWERSHELL"
elif command -v powershell.exe >/dev/null 2>&1; then
    powershell_cmd="powershell.exe"
elif command -v powershell >/dev/null 2>&1; then
    powershell_cmd="powershell"
else
    echo "PowerShell was not found; it is required to build the installer." >&2
    exit 1
fi

echo "[build] installer"
"$powershell_cmd" -NoProfile -ExecutionPolicy Bypass \
    -File scripts/build_installer.ps1 -Version "$app_version"

if [[ ! -f dist/installer/mailer-Setup.exe ]]; then
    echo "Installer build finished, but dist/installer/mailer-Setup.exe was not created." >&2
    exit 1
fi

echo "Built $repo_root/dist/installer/mailer-Setup.exe"
