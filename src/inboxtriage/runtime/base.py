from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol


@dataclass(slots=True)
class RuntimeStatus:
    running: bool
    endpoint: Optional[str] = None
    managed: bool = False
    pid: Optional[int] = None
    detail: str = ""


class LocalModelRuntime(Protocol):
    """Small internal interface (Decision 4A) for local model runtimes."""

    name: str

    def detect(self) -> RuntimeStatus:
        ...

    def start_session(self, *, model: str) -> RuntimeStatus:
        ...

    def stop_session(self) -> None:
        ...

    def health(self) -> RuntimeStatus:
        ...

    def list_models(self) -> list[str]:
        ...

    def pull_model(self, model: str) -> None:
        ...
