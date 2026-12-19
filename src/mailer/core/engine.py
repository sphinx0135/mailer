from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Any, Iterable, Optional, Sequence

from ..llm.base import Classifier
from ..storage.db import finish_run, get_sender_rule, start_run, upsert_message, upsert_sender_rule
from .config import AppConfig, config_to_dict
from .models import (
    Category,
    Classification,
    Decision,
    DecisionSource,
    IntendedAction,
    MessageStatus,
    NormalizedMessage,
    NEVER_ARCHIVE,
)


def _is_bulk_signal(msg: NormalizedMessage) -> bool:
    return bool(msg.unsubscribe or msg.list_id)


def _eligible_for_sender_cache(category: Category) -> bool:
    return category in {Category.NEWSLETTERS, Category.PROMOTIONS, Category.SOCIAL, Category.NOTIFICATIONS, Category.RECEIPTS}


def compute_intended_action(
    cfg: AppConfig,
    category: Category,
    *,
    tagging_mode: str,
    starred: bool = False,
    important: Optional[bool] = None,
) -> IntendedAction:
    if starred or important is True:
        return IntendedAction.TAG_ONLY if tagging_mode in {"native_tags", "keywords"} else IntendedAction.NOOP
    if category in NEVER_ARCHIVE:
        return IntendedAction.TAG_ONLY if tagging_mode in {"native_tags", "keywords"} else IntendedAction.NOOP
    if category.value in set(cfg.behavior.auto_archive_categories):
        # On folder-fallback accounts, only archive-eligible categories may move.
        if tagging_mode == "folders" and category not in {Category.RECEIPTS, Category.NOTIFICATIONS, Category.NEWSLETTERS, Category.PROMOTIONS, Category.SOCIAL}:
            return IntendedAction.NOOP
        return IntendedAction.TAG_AND_ARCHIVE
    return IntendedAction.TAG_ONLY if tagging_mode in {"native_tags", "keywords"} else IntendedAction.NOOP


def apply_safety_overrides(msg: NormalizedMessage, classification: Classification, cfg: AppConfig) -> Classification:
    cat = classification.normalized_category()
    conf = classification.confidence
    reason = classification.reason
    source = classification.source

    if msg.starred or msg.important is True:
        # never archive/move handled in action computation; category remains informative
        reason = (reason + "; " if reason else "") + "protected-flag"

    if conf < cfg.behavior.confidence_threshold:
        cat = Category.UNKNOWN
        reason = (reason + "; " if reason else "") + "below-threshold"
        source = DecisionSource.OVERRIDE if source != DecisionSource.CACHE else source

    return Classification(
        message_id=classification.message_id,
        category=cat,
        confidence=conf,
        reason=reason,
        source=source,
        model=classification.model,
    )


def _message_row(msg: NormalizedMessage, *, status: MessageStatus, classification: Optional[Classification], intended_action: IntendedAction, error_text: str | None = None) -> dict[str, Any]:
    return {
        "provider": msg.provider,
        "account_id": msg.account_id,
        "message_id": msg.message_id,
        "thread_id": msg.thread_id,
        "sender_address": (msg.sender_address or "").lower() or None,
        "sender_name": msg.sender_name,
        "subject": msg.subject,
        "date": msg.date,
        "status": status.value,
        "category": classification.category.value if classification else None,
        "confidence": classification.confidence if classification else None,
        "source": classification.source.value if classification else None,
        "intended_action": intended_action.value,
        "model_used": classification.model if classification else None,
        "error_text": error_text,
        "folder": msg.folder,
        "uidvalidity": msg.uidvalidity,
        "current_location": f"{msg.folder}:{msg.message_id}" if msg.folder else None,
        "unread": int(bool(msg.unread)),
        "starred": int(bool(msg.starred)),
        "important": None if msg.important is None else int(bool(msg.important)),
    }


def classify_messages(
    *,
    conn,
    cfg: AppConfig,
    messages: Sequence[NormalizedMessage],
    classifier: Classifier,
    tagging_mode: str = "folders",
    run_id: str | None = None,
    mode: str = "classify",
) -> dict[str, Any]:
    run_id = run_id or str(uuid.uuid4())
    config_snapshot = config_to_dict(cfg)
    # Never persist managed Ollama runtime values (defensive; config validator also blocks them).
    for k in list(config_snapshot.keys()):
        if "managed_ollama" in k.lower():
            config_snapshot.pop(k, None)
    llm_cfg = config_snapshot.get("llm", {})
    if isinstance(llm_cfg, dict):
        llm_cfg.pop("managed_runtime", None)

    start_run(conn, run_id=run_id, provider=cfg.provider.type, account_id=cfg.provider.account_id, mode=mode, config_snapshot=config_snapshot)

    counts = {"total": len(messages), "cache_hits": 0, "llm_calls": 0, "classified": 0, "errors": 0}
    decisions: list[Decision] = []
    to_classify: list[NormalizedMessage] = []

    # sender counts for conservative cache eligibility
    sender_counts: dict[str, int] = {}
    for m in messages:
        if m.sender_address:
            sender_counts[m.sender_address.lower()] = sender_counts.get(m.sender_address.lower(), 0) + 1

    for msg in messages:
        sender = (msg.sender_address or "").lower()
        rule = get_sender_rule(conn, cfg.provider.type, cfg.provider.account_id, sender) if sender else None
        if rule and _eligible_for_sender_cache(Category(rule["category"])):
            cls = Classification(
                message_id=msg.message_id,
                category=Category(rule["category"]),
                confidence=float(rule["confidence"]),
                reason="sender-cache",
                source=DecisionSource.CACHE,
                model=None,
            )
            cls = apply_safety_overrides(msg, cls, cfg)
            action = compute_intended_action(cfg, cls.category, tagging_mode=tagging_mode, starred=msg.starred, important=msg.important)
            upsert_message(conn, _message_row(msg, status=MessageStatus.CLASSIFIED, classification=cls, intended_action=action))
            decisions.append(Decision(message=msg, classification=cls, intended_action=action))
            counts["cache_hits"] += 1
            counts["classified"] += 1
        else:
            to_classify.append(msg)

    batch_size = max(1, cfg.llm.messages_per_call)
    for i in range(0, len(to_classify), batch_size):
        batch = to_classify[i : i + batch_size]
        try:
            resp = classifier.classify_batch(batch)
            counts["llm_calls"] += 1
            by_id = {c.message_id: c for c in resp.classifications}
            for msg in batch:
                cls = by_id.get(msg.message_id)
                if cls is None:
                    cls = Classification(message_id=msg.message_id, category=Category.UNKNOWN, confidence=0.0, reason="missing-from-llm-response", source=DecisionSource.OVERRIDE, model=getattr(classifier, "model", None))
                else:
                    cls = Classification(
                        message_id=msg.message_id,
                        category=cls.normalized_category(),
                        confidence=cls.confidence,
                        reason=cls.reason,
                        source=DecisionSource.LLM,
                        model=cls.model or getattr(classifier, "model", None),
                    )
                cls = apply_safety_overrides(msg, cls, cfg)
                action = compute_intended_action(cfg, cls.category, tagging_mode=tagging_mode, starred=msg.starred, important=msg.important)
                upsert_message(conn, _message_row(msg, status=MessageStatus.CLASSIFIED, classification=cls, intended_action=action))
                decisions.append(Decision(message=msg, classification=cls, intended_action=action))
                counts["classified"] += 1

                sender = (msg.sender_address or "").lower()
                if sender and _eligible_for_sender_cache(cls.category) and _is_bulk_signal(msg) and sender_counts.get(sender, 0) >= cfg.behavior.min_sender_count_for_cache and cls.category != Category.UNKNOWN:
                    upsert_sender_rule(
                        conn,
                        provider=cfg.provider.type,
                        account_id=cfg.provider.account_id,
                        sender_address=sender,
                        category=cls.category.value,
                        confidence=cls.confidence,
                        evidence_count=sender_counts.get(sender, 0),
                        source="llm",
                    )
        except Exception as e:
            for msg in batch:
                upsert_message(conn, _message_row(msg, status=MessageStatus.ERROR, classification=None, intended_action=IntendedAction.NOOP, error_text=f"{type(e).__name__}: {e}"))
                counts["errors"] += 1
        conn.commit()

    finish_run(conn, run_id=run_id, counts=counts)
    conn.commit()
    return {"run_id": run_id, "counts": counts, "decisions": [decision_to_dict(d) for d in decisions]}


def decision_to_dict(d: Decision) -> dict[str, Any]:
    return {
        "message_id": d.message.message_id,
        "sender": d.message.sender_address,
        "subject": d.message.subject,
        "category": d.classification.category.value,
        "confidence": d.classification.confidence,
        "source": d.classification.source.value,
        "intended_action": d.intended_action.value,
        "reason": d.classification.reason,
    }
