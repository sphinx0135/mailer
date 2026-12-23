from __future__ import annotations

from pathlib import Path


def test_protection_logic_centralized():
    root = Path("src/mailer")
    allowed = {
        root / "core" / "safety.py",
        root / "core" / "engine.py",  # apply_safety_overrides reason annotation only
        root / "core" / "models.py",  # NEVER_ARCHIVE definition only
    }
    offenders = []
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if path in allowed:
            if path.name == "engine.py":
                if "is_move_protected" not in text:
                    offenders.append(str(path) + ": missing shared guard use")
                before = text.split("def apply_safety_overrides")[0]
                if "NEVER_ARCHIVE" in before:
                    offenders.append(str(path) + ": NEVER_ARCHIVE outside safety")
                if "msg.starred or msg.important" in before:
                    offenders.append(str(path) + ": starred/important gate outside safety")
            continue
        if "NEVER_ARCHIVE" in text:
            offenders.append(str(path) + ": NEVER_ARCHIVE")
        # flag direct gating patterns, not mere field access
        if "msg.starred or msg.important is True" in text or "msg.starred or msg.important is True:" in text:
            offenders.append(str(path) + ": starred/important gate")
        if "if msg.starred or msg.important" in text and ("trash" in text.lower() or "archive" in text.lower()):
            offenders.append(str(path) + ": starred/important gate")
    assert offenders == []
