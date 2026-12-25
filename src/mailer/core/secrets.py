from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Optional, Sequence


SERVICE_NAME = "mailer"

REDACTED_MARK = "[REDACTED]"
_MAX_ERROR_LENGTH = 200
_BEARER_RE = re.compile(r"(?i)Bearer\s+[^\s\"',;<>]+")


class SecretError(RuntimeError):
    pass


@dataclass(slots=True)
class SecretResolution:
    value: str
    source: str  # keyring|env|prompt|file (never config)


def get_secret(*, account_id: str, username: str, env_name: str = "mailer_IMAP_PASSWORD", allow_keyring: bool = True) -> SecretResolution:
    env_val = os.environ.get(env_name)
    if env_val:
        return SecretResolution(value=env_val, source="env")

    if allow_keyring:
        try:
            import keyring  # type: ignore

            key = f"{account_id}:{username}"
            val = keyring.get_password(SERVICE_NAME, key)
            if val:
                return SecretResolution(value=val, source="keyring")
        except Exception:
            # Keyring may be unavailable; fall through to actionable error.
            pass

    raise SecretError(
        "No IMAP password found. Set mailer_IMAP_PASSWORD or store it in the OS keyring "
        f"(service='{SERVICE_NAME}', username='{account_id}:{username}')."
    )


def set_secret_in_keyring(*, account_id: str, username: str, secret: str) -> None:
    try:
        import keyring  # type: ignore
    except Exception as e:  # pragma: no cover
        raise SecretError("keyring package/backend is not available") from e
    keyring.set_password(SERVICE_NAME, f"{account_id}:{username}", secret)


def get_llm_api_key(*, provider: str, env_name: str) -> Optional[str]:
    env_val = os.environ.get(env_name)
    if env_val:
        return env_val

    try:
        import keyring  # type: ignore
    except ImportError:
        return None

    try:
        return keyring.get_password(SERVICE_NAME, f"llm:{provider}")
    except Exception as e:
        raise SecretError("Could not read the LLM API key from the OS keyring.") from e


def store_llm_api_key(*, provider: str, secret: str) -> None:
    if not secret:
        raise SecretError("LLM API key cannot be empty.")
    try:
        import keyring  # type: ignore
    except ImportError as e:  # pragma: no cover - dependency is installed with Mailer
        raise SecretError("OS keyring support is unavailable; install the keyring package.") from e
    try:
        keyring.set_password(SERVICE_NAME, f"llm:{provider}", secret)
    except Exception as e:
        raise SecretError("Could not store the LLM API key in the OS keyring.") from e


def known_secret_values() -> list[str]:
    """Best-effort list of secret values currently available to this process."""
    values = [
        os.environ.get("mailer_LLM_API_KEY") or "",
        os.environ.get("mailer_IMAP_PASSWORD") or "",
    ]
    try:
        values.append(get_llm_api_key(provider="openai_compatible", env_name="mailer_LLM_API_KEY") or "")
    except Exception:
        pass
    return [v for v in values if v]


def redact_error_text(text: object, *, secrets: Optional[Sequence[Optional[str]]] = None) -> str:
    """Sanitize error text that may echo server responses or secret values."""
    value = str(text)
    value = _BEARER_RE.sub(REDACTED_MARK, value)
    known = list(secrets) if secrets is not None else known_secret_values()
    for secret in known:
        if secret:
            value = value.replace(secret, REDACTED_MARK)
    value = "".join(ch for ch in value if ch.isprintable() or ch == " ")
    if len(value) > _MAX_ERROR_LENGTH:
        value = value[: _MAX_ERROR_LENGTH - 3].rstrip() + "..."
    return value
