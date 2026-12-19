from __future__ import annotations

import json
import re
from typing import Any

from ..core.models import Category


def _extract_json_candidate(text: str) -> str:
    text = text.strip()
    if not text:
        return text
    # fenced block
    m = re.search(r"```(?:json)?\s*(\{.*?\}|\[.*?\])\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    # first object/array (pick whichever appears first)
    starts = [(text.find(ch), ch) for ch in ("[", "{") if text.find(ch) != -1]
    if not starts:
        return text
    _, open_ch = min(starts, key=lambda x: x[0])
    close_ch = "]" if open_ch == "[" else "}"
    start = text.find(open_ch)
    end = text.rfind(close_ch)
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text


def parse_classification_response(text: str) -> list[dict[str, Any]]:
    raw = _extract_json_candidate(text)
    data = json.loads(raw)
    if isinstance(data, dict) and isinstance(data.get("results"), list):
        items = data["results"]
    elif isinstance(data, list):
        items = data
    else:
        raise ValueError("Classification response must be a JSON array or object with 'results'")

    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Each classification item must be an object")
        msg_id = str(item.get("id") or item.get("message_id") or "").strip()
        if not msg_id:
            raise ValueError("Classification item missing id/message_id")
        cat_raw = str(item.get("category") or "Unknown")
        try:
            category = Category(cat_raw).value
        except Exception:
            category = Category.UNKNOWN.value
        conf = item.get("confidence", 0.0)
        try:
            confidence = float(conf)
        except Exception:
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        reason = item.get("reason")
        out.append(
            {
                "message_id": msg_id,
                "category": category,
                "confidence": confidence,
                "reason": str(reason) if reason is not None else None,
            }
        )
    return out
