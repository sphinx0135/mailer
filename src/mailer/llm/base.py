from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence

from ..core.models import Classification, NormalizedMessage


@dataclass(slots=True)
class LLMResponse:
    classifications: list[Classification]
    raw_text: str = ""


class Classifier(Protocol):
    name: str

    def classify_batch(self, messages: Sequence[NormalizedMessage]) -> LLMResponse:
        ...
