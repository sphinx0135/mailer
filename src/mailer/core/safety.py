from __future__ import annotations

from typing import Optional

from .models import Category, NEVER_ARCHIVE, NormalizedMessage


def coerce_category(value: object) -> Optional[Category]:
    if isinstance(value, Category):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return Category(value.strip())
        except ValueError:
            return None
    return None


def is_move_protected(msg: NormalizedMessage, *, category: object = None) -> bool:
    if bool(getattr(msg, "starred", False)):
        return True
    if getattr(msg, "important", None) is True:
        return True
    cat = coerce_category(category)
    if cat is None:
        return True
    return cat in NEVER_ARCHIVE
