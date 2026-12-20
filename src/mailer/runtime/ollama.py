from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .base import LocalModelRuntime, RuntimeStatus


@dataclass(slots=True)
class OllamaConfig:
    ollama_path: str = ""
    host: str = "127.0.0.1"
    port: int = 0  # 0 = ephemeral
    keep_alive: str = "5m"
    max_loaded_models: int = 1
    num_parallel: int = 1
    models_dir: str = ""


class OllamaRuntime(LocalModelRuntime):
    name = "ollama"

    def __init__(self, config: Optional[OllamaConfig] = None):
        self.config = config or OllamaConfig()
        self._process: Optional[subprocess.Popen] = None
        self._port: int = 0
        self._lockfile: Optional[Path] = None
        self._start_time: float = 0

    def _find_ollama_binary(self) -> Optional[str]:
        if self.config.ollama_path:
            if Path(self.config.ollama_path).exists():
                return self.config.ollama_path
            return None
        # Check PATH
        binary = shutil.which("ollama")
        if binary:
            return binary
        # Check common install locations
        common_paths = [
            Path.home() / ".local" / "bin" / "ollama",
            Path("/usr/local/bin/ollama"),
            Path("/opt/homebrew/bin/ollama"),
        ]
        if os.name == "nt":
            common_paths.extend([
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
                Path(os.environ.get("PROGRAMFILES", "")) / "Ollama" / "ollama.exe",
            ])
        for p in common_paths:
            if p.exists():
                return str(p)
        return None

    def _pick_free_port(self) -> int:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((self.config.host, 0))
            return s.getsockname()[1]

    def _lock_dir(self) -> Path:
        d = Path(tempfile.gettempdir()) / "mailer-ollama-locks"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _write_lockfile(self) -> None:
        if self._lockfile is None:
            self._lockfile = self._lock_dir() / f"ollama-{self._port}.lock"
        server_pid = self._process.pid if self._process else None
        lock_data = {
            "owner_pid": os.getpid(),
            "pid": server_pid,  # server pid (back-compat name)
            "server_pid": server_pid,
            "server_start_time": _process_start_time(server_pid) if server_pid else None,
            "port": self._port,
            "host": self.config.host,
            "created_at": self._start_time,
        }
        self._lockfile.write_text(json.dumps(lock_data), encoding="utf-8")

    def _remove_lockfile(self) -> None:
        if self._lockfile and self._lockfile.exists():
            try:
                self._lockfile.unlink()
            except Exception:
                pass

    def _external_endpoint(self) -> str:
        return "http://127.0.0.1:11434"

    def _probe(self, endpoint: str) -> Optional[dict]:
        try:
            with urllib.request.urlopen(f"{endpoint}/api/version", timeout=2) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode())
        except Exception:
            return None
        return None

    def detect(self) -> RuntimeStatus:
        binary = self._find_ollama_binary()
        if not binary:
            return RuntimeStatus(running=False, detail="Ollama not installed")
        ext = self._probe(self._external_endpoint())
        if ext is not None:
            return RuntimeStatus(
                running=True,
                endpoint=self._external_endpoint(),
                managed=False,
                detail=f"External Ollama {ext.get('version', 'unknown')}",
            )
        return RuntimeStatus(running=False, detail=f"Ollama binary found at {binary}")

    def start_session(self, *, model: str) -> RuntimeStatus:
        binary = self._find_ollama_binary()
        if not binary:
            raise RuntimeError("Ollama not installed. Please install Ollama first.")

        ext = self._probe(self._external_endpoint())
        if ext is not None:
            # Decision 2A: never take over external instance.
            return RuntimeStatus(
                running=True,
                endpoint=self._external_endpoint(),
                managed=False,
                detail="External Ollama detected - using as-is (read-only)",
            )

        self._port = self._pick_free_port()
        endpoint = f"http://{self.config.host}:{self._port}"

        env = os.environ.copy()
        env["OLLAMA_HOST"] = f"{self.config.host}:{self._port}"
        env["OLLAMA_KEEP_ALIVE"] = self.config.keep_alive
        env["OLLAMA_MAX_LOADED_MODELS"] = str(self.config.max_loaded_models)
        env["OLLAMA_NUM_PARALLEL"] = str(self.config.num_parallel)
        if self.config.models_dir:
            env["OLLAMA_MODELS"] = self.config.models_dir

        kwargs: dict = {
            "env": env,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            creationflags = 0
            creationflags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            creationflags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
            kwargs["creationflags"] = creationflags
        else:
            kwargs["start_new_session"] = True

        self._process = subprocess.Popen([binary, "serve"], **kwargs)
        self._start_time = time.time()
        self._write_lockfile()

        for _ in range(30):
            if self._process.poll() is not None:
                self._remove_lockfile()
                self._process = None
                self._port = 0
                raise RuntimeError("Managed Ollama exited before becoming healthy")
            if self._probe(endpoint) is not None:
                break
            time.sleep(1)
        else:
            self.stop_session()
            raise RuntimeError("Managed Ollama failed to start within 30 seconds")

        models = self.list_models()
        if model and model not in models:
            # Decision 3A: warn only (no auto-pull, no hard block).
            print(f"Warning: model '{model}' is not present locally. Pull it explicitly before relying on it.")

        return RuntimeStatus(
            running=True,
            endpoint=endpoint,
            managed=True,
            pid=self._process.pid,
            detail=f"Managed Ollama started on {self.config.host}:{self._port}",
        )

    def stop_session(self) -> None:
        if self._process is None:
            self._remove_lockfile()
            return
        try:
            if os.name == "nt":
                self._process.terminate()
            else:
                try:
                    os.killpg(os.getpgid(self._process.pid), signal.SIGTERM)
                except Exception:
                    self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                if os.name == "nt":
                    self._process.kill()
                else:
                    try:
                        os.killpg(os.getpgid(self._process.pid), signal.SIGKILL)
                    except Exception:
                        self._process.kill()
                self._process.wait(timeout=5)
        except Exception:
            pass
        finally:
            self._remove_lockfile()
            self._process = None
            self._port = 0

    def _endpoint(self) -> str:
        if self._port:
            return f"http://{self.config.host}:{self._port}"
        return self._external_endpoint()

    def health(self) -> RuntimeStatus:
        if self._process is None or self._process.poll() is not None:
            return RuntimeStatus(running=False, detail="Managed process not running")
        data = self._probe(self._endpoint())
        if data is not None:
            return RuntimeStatus(
                running=True,
                endpoint=self._endpoint(),
                managed=True,
                pid=self._process.pid,
                detail=f"Healthy ({data.get('version', 'unknown')})",
            )
        return RuntimeStatus(running=False, detail="Health check failed")

    def list_models(self) -> list[str]:
        try:
            with urllib.request.urlopen(f"{self._endpoint()}/api/tags", timeout=5) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode())
                    return [m["name"] for m in data.get("models", []) if isinstance(m, dict) and m.get("name")]
        except Exception:
            pass
        return []

    def pull_model(self, model: str) -> None:
        req = urllib.request.Request(
            f"{self._endpoint()}/api/pull",
            data=json.dumps({"name": model, "stream": False}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=300) as resp:
            if resp.status != 200:
                raise RuntimeError(f"Failed to pull model {model}")

    def estimate_memory_fit(self, model: str) -> tuple[bool, str]:
        """Conservative memory estimation (decision 3A: warn only)."""
        model_lower = model.lower()
        if "70b" in model_lower:
            size_gb = 40.0
        elif "30b" in model_lower or "34b" in model_lower:
            size_gb = 20.0
        elif "13b" in model_lower or "14b" in model_lower:
            size_gb = 8.0
        elif "7b" in model_lower or "8b" in model_lower:
            size_gb = 4.5
        elif "1b" in model_lower or "1.5b" in model_lower or "3b" in model_lower:
            size_gb = 2.0
        else:
            size_gb = 8.0
        total_gb = size_gb + 2.0

        try:
            import ctypes

            if os.name == "nt":
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]

                stat = MEMORYSTATUSEX()
                stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
                if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                    return True, "Could not determine available memory"
                available_gb = float(stat.ullAvailPhys) / (1024**3)
            else:
                pages = os.sysconf("SC_AVPHYS_PAGES")
                page_size = os.sysconf("SC_PAGE_SIZE")
                available_gb = (pages * page_size) / (1024**3)
        except Exception:
            return True, "Could not determine available memory"

        if available_gb < total_gb:
            return False, (
                f"Warning: Model '{model}' may need ~{total_gb:.1f}GB; "
                f"only {available_gb:.1f}GB detected available. Proceed only if you are sure."
            )
        return True, "OK"


def _pid_alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            import ctypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                STILL_ACTIVE = 259
                return code.value == STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def _process_start_time(pid: int) -> Optional[float]:
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, int(pid))
            if not handle:
                return None
            try:
                creation = FILETIME()
                exit_t = FILETIME()
                kernel = FILETIME()
                user = FILETIME()
                ok = ctypes.windll.kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation),
                    ctypes.byref(exit_t),
                    ctypes.byref(kernel),
                    ctypes.byref(user),
                )
                if not ok:
                    return None
                value = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
                # Windows FILETIME is 100-ns intervals since 1601-01-01.
                return value / 10_000_000
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        # POSIX fallback: best-effort; only used for stale-lock identity checks.
        return float(Path(f"/proc/{pid}/stat").stat().st_mtime) if Path(f"/proc/{pid}/stat").exists() else None
    except Exception:
        return None


def cleanup_stale_lockfiles() -> list[str]:
    """Clean stale session lockfiles; only stop a process when PID+start-time identity matches."""
    lockdir = Path(tempfile.gettempdir()) / "mailer-ollama-locks"
    if not lockdir.exists():
        return []
    cleaned: list[str] = []
    for lockfile in lockdir.glob("ollama-*.lock"):
        try:
            data = json.loads(lockfile.read_text(encoding="utf-8"))
            server_pid = data.get("server_pid", data.get("pid"))
            recorded_start = data.get("server_start_time")
            owner_pid = data.get("owner_pid")

            owner_alive = isinstance(owner_pid, int) and _pid_alive(owner_pid)
            server_alive = isinstance(server_pid, int) and _pid_alive(server_pid)
            identity_match = False
            if server_alive and isinstance(server_pid, int) and isinstance(recorded_start, (int, float)):
                actual_start = _process_start_time(server_pid)
                if actual_start is not None:
                    identity_match = abs(float(actual_start) - float(recorded_start)) <= 2.0

            # If owner is gone and we can positively identify our orphaned server, stop it.
            if (not owner_alive) and server_alive and identity_match and isinstance(server_pid, int):
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/PID", str(server_pid), "/T", "/F"], capture_output=True, text=True, timeout=10)
                    else:
                        os.kill(server_pid, signal.SIGTERM)
                except Exception:
                    pass

            # Remove lockfile only when no matching live server remains.
            if server_alive and identity_match and not owner_alive:
                # give termination a moment; if still alive, leave lockfile for next pass
                time.sleep(0.1)
                if isinstance(server_pid, int) and _pid_alive(server_pid):
                    continue
            if server_alive and owner_alive:
                continue

            lockfile.unlink()
            cleaned.append(str(lockfile))
        except Exception:
            try:
                lockfile.unlink()
                cleaned.append(str(lockfile))
            except Exception:
                pass
    return cleaned
