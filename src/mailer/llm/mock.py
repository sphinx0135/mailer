from __future__ import annotations

from typing import Sequence

from ..core.models import Category, Classification, DecisionSource, NormalizedMessage
from .base import Classifier, LLMResponse


class MockClassifier(Classifier):
    name = "mock"

    def __init__(self, model: str = "mock-model"):
        self.model = model

    def classify_batch(self, messages: Sequence[NormalizedMessage]) -> LLMResponse:
        out: list[Classification] = []
        for m in messages:
            text = f"{m.sender_address or ''} {m.subject} {m.list_id or ''} {m.unsubscribe or ''}".lower()
            if "promo" in text or "sale" in text:
                cat, conf = Category.PROMOTIONS, 0.95
            elif "newsletter" in text or m.list_id:
                cat, conf = Category.NEWSLETTERS, 0.92
            elif "receipt" in text or "invoice" in text:
                cat, conf = Category.RECEIPTS, 0.96
            elif "bank" in text or "statement" in text:
                cat, conf = Category.FINANCE, 0.93
            else:
                cat, conf = Category.UNKNOWN, 0.4
            out.append(Classification(message_id=m.message_id, category=cat, confidence=conf, reason="mock-rule", source=DecisionSource.LLM, model=self.model))
        return LLMResponse(classifications=out, raw_text="[mock]")
