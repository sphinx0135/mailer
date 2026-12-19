from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional


SERVICE_NAME = "mailer"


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
