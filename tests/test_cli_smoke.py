import subprocess
import sys


def test_cli_help_runs():
    r = subprocess.run([sys.executable, "-m", "inboxtriage", "--help"], capture_output=True, text=True)
    assert r.returncode == 0
    assert "inboxtriage" in (r.stdout + r.stderr).lower()
