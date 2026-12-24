from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Optional

from ..providers.imap import IMAPConfig, IMAPProvider
from ..runtime.ollama import OllamaRuntime
from ..storage.db import default_db_path
from .config import AppConfig, default_config_path
from .secrets import SecretError, get_secret


@dataclass(slots=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str


def run_doctor(cfg: AppConfig) -> dict[str, Any]:
    checks: list[DoctorCheck] = []
    cfg_path = default_config_path()
    checks.append(DoctorCheck("config_exists", cfg_path.exists(), str(cfg_path)))
    checks.append(DoctorCheck("db_path", True, str(default_db_path())))
    checks.append(DoctorCheck("provider", True, cfg.provider.type))
    if cfg.provider.type == "imap":
        if not cfg.provider.host:
            checks.append(DoctorCheck("imap_host", False, "provider.host is required for IMAP"))
        if not cfg.provider.username:
            checks.append(DoctorCheck("imap_username", False, "provider.username is required for IMAP"))
        if not (cfg.provider.inbox_folder or "").strip():
            checks.append(DoctorCheck("imap_inbox_folder", False, "provider.inbox_folder is required"))

    try:
        ollama = OllamaRuntime().detect()
        # Optional feature: missing Ollama is informational, not a failure.
        ok = True
        checks.append(DoctorCheck("ollama", ok, ollama.detail))
    except Exception as e:
        checks.append(DoctorCheck("ollama", False, f"{type(e).__name__}: {e}"))

    caps: Optional[dict[str, Any]] = None
    if cfg.provider.type == "imap":
        try:
            secret = get_secret(account_id=cfg.provider.account_id, username=cfg.provider.username)
            imap = IMAPProvider(
                IMAPConfig(
                    host=cfg.provider.host,
                    port=cfg.provider.port,
                    security=cfg.provider.security,
                    username=cfg.provider.username,
                    password=secret.value,
                    inbox_folder=cfg.provider.inbox_folder,
                    archive_folder=cfg.provider.archive_folder,
                    account_id=cfg.provider.account_id,
                )
            )
            imap.authenticate()
            caps_obj = imap.declare_capabilities()
            caps = asdict(caps_obj)
            checks.append(DoctorCheck("imap_auth", True, f"authenticated as {cfg.provider.username} ({secret.source})"))
            checks.append(DoctorCheck("imap_folder", True, f"inbox={cfg.provider.inbox_folder} archive={cfg.provider.archive_folder}"))
            checks.append(DoctorCheck("tagging_mode", True, caps_obj.tagging_mode))
            imap.close()
        except SecretError as e:
            checks.append(DoctorCheck("imap_auth", False, str(e)))
        except Exception as e:
            checks.append(DoctorCheck("imap_auth", False, f"{type(e).__name__}: {e}"))
    elif cfg.provider.type == "gmail":
        try:
            from ..providers.gmail import GmailConfig, verify_gmail_connection

            verify_gmail_connection(
                GmailConfig(
                    account_id=cfg.provider.account_id,
                    credentials_file=cfg.provider.gmail_credentials_file,
                    token_file=cfg.provider.gmail_token_file,
                    user_id=cfg.provider.gmail_user_id or "me",
                )
            )
            checks.append(DoctorCheck("provider_auth", True, "Gmail OAuth authenticated; inbox access confirmed"))
        except Exception as e:
            checks.append(DoctorCheck("provider_auth", False, f"{type(e).__name__}: {e}"))
    elif cfg.provider.type == "graph":
        checks.append(DoctorCheck("provider_adapter", True, "graph adapter skeleton present (OAuth/client wiring pending)"))
        checks.append(DoctorCheck("provider_auth", False, "graph OAuth/client configuration not wired in CLI yet"))
    else:
        checks.append(DoctorCheck("provider_supported", False, f"{cfg.provider.type} adapter not implemented yet"))

    return {
        "ok": all(c.ok for c in checks),
        "checks": [asdict(c) for c in checks],
        "capabilities": caps,
    }
