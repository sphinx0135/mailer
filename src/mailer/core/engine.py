from __future__ import annotations

import json
import uuid
from dataclasses import asdict
from email.utils import parsedate_to_datetime
from typing import Any, Iterable, Optional, Sequence

from ..llm.base import Classifier
from ..storage.db import finish_run, get_sender_rule, start_run, upsert_message, upsert_sender_rule
from .config import AppConfig, config_to_dict
from .models import (
    utc_now_iso,
    Category,
    Classification,
    Decision,
    DecisionSource,
    IntendedAction,
    MessageStatus,
    NormalizedMessage,
)
from .safety import coerce_category, is_move_protected


def _is_bulk_signal(msg: NormalizedMessage) -> bool:
    return bool(msg.unsubscribe or msg.list_id)


def _eligible_for_sender_cache(category: Category) -> bool:
    return category in {Category.NEWSLETTERS, Category.PROMOTIONS, Category.SOCIAL, Category.NOTIFICATIONS, Category.RECEIPTS}


def _tag_fallback_for_mode(tagging_mode: str) -> IntendedAction:
    return IntendedAction.TAG_ONLY if tagging_mode in {"native_tags", "keywords"} else IntendedAction.NOOP


def _infer_tagging_mode(cfg: AppConfig) -> str:
    ptype = str(getattr(getattr(cfg, "provider", None), "type", "") or "").lower()
    if ptype in {"gmail", "graph"}:
        return "native_tags"
    return "folders"


def compute_intended_action(
    cfg: AppConfig,
    category: Category,
    *,
    tagging_mode: str,
    starred: bool = False,
    important: Optional[bool] = None,
    overrides: Optional[dict[Category, IntendedAction]] = None,
) -> IntendedAction:
    tag_fallback = _tag_fallback_for_mode(tagging_mode)
    msg = NormalizedMessage(
        provider="",
        account_id="",
        message_id="",
        subject="",
        starred=starred,
        important=important,
    )
    protected = is_move_protected(msg, category=category)
    if overrides and category in overrides:
        action = overrides[category]
        if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE} and protected:
            return tag_fallback
        return action
    if protected:
        return tag_fallback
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
    progress=None,
    overrides: Optional[dict[Category, IntendedAction]] = None,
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
            action = compute_intended_action(cfg, cls.category, tagging_mode=tagging_mode, starred=msg.starred, important=msg.important, overrides=overrides)
            upsert_message(conn, _message_row(msg, status=MessageStatus.CLASSIFIED, classification=cls, intended_action=action))
            decisions.append(Decision(message=msg, classification=cls, intended_action=action))
            counts["cache_hits"] += 1
            counts["classified"] += 1
        else:
            to_classify.append(msg)

    interrupted = False
    batch_size = max(1, cfg.llm.messages_per_call)
    try:
        for i in range(0, len(to_classify), batch_size):
            batch = to_classify[i : i + batch_size]
            if progress:
                try:
                    progress("classify_batch_start", {"offset": i, "batch_size": len(batch), "total": len(to_classify)})
                except Exception:
                    pass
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
                    action = compute_intended_action(cfg, cls.category, tagging_mode=tagging_mode, starred=msg.starred, important=msg.important, overrides=overrides)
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
            except KeyboardInterrupt:
                interrupted = True
                conn.commit()
                break
            except Exception as e:
                for msg in batch:
                    upsert_message(conn, _message_row(msg, status=MessageStatus.ERROR, classification=None, intended_action=IntendedAction.NOOP, error_text=f"{type(e).__name__}: {e}"))
                    counts["errors"] += 1
            conn.commit()
            if progress:
                try:
                    progress("classify_batch_done", {"offset": i, "batch_size": len(batch), "classified": counts["classified"], "errors": counts["errors"], "llm_calls": counts["llm_calls"]})
                except Exception:
                    pass
    except KeyboardInterrupt:
        interrupted = True

    finish_run(conn, run_id=run_id, counts=counts)
    conn.commit()
    return {"run_id": run_id, "counts": counts, "decisions": [decision_to_dict(d) for d in decisions], "interrupted": interrupted}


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


def _parse_message_date(raw: object) -> Optional[Any]:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        dt = parsedate_to_datetime(text)
        if dt is not None:
            return dt
    except Exception:
        pass
    try:
        # fallback for ISO-ish dates
        from datetime import datetime
        cleaned = text.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned)
    except Exception:
        return None


def _matches_filters(row: dict[str, Any], filters: Any, *, now=None) -> tuple[bool, bool]:
    """Return (matches, missing_date_excluded). missing_date_excluded counts only date-filter misses."""
    from datetime import datetime, timezone

    from_text = (getattr(filters, "from_text", None) or "").lower()
    if from_text:
        hay = f"{row.get('sender_address') or ''} {row.get('sender_name') or ''}".lower()
        if from_text not in hay:
            return False, False
    subject = (getattr(filters, "subject", None) or "").lower()
    if subject:
        if subject not in str(row.get("subject") or "").lower():
            return False, False

    needs_date = getattr(filters, "newer_than_days", None) is not None or getattr(filters, "older_than_days", None) is not None
    if needs_date:
        dt = _parse_message_date(row.get("date"))
        if dt is None:
            return False, True
        now = _normalize_dt_utc(now or datetime.now(timezone.utc))
        dt = _normalize_dt_utc(dt)
        age_days = (now - dt).total_seconds() / 86400.0
        newer = getattr(filters, "newer_than_days", None)
        older = getattr(filters, "older_than_days", None)
        if newer is not None and age_days > float(newer):
            return False, False
        if older is not None and age_days < float(older):
            return False, False
    return True, False


def _normalize_dt_utc(dt: Any):
    from datetime import timezone
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _date_sort_key(raw: object, message_id: str):
    from datetime import datetime

    dt = _normalize_dt_utc(_parse_message_date(raw))
    # missing/unparseable dates sort last
    return (1 if dt is None else 0, dt or _normalize_dt_utc(datetime.max), str(message_id))


def preview_chat_overrides(
    conn,
    *,
    cfg: AppConfig,
    action: IntendedAction,
    filters: Any,
    tagging_mode: str = "folders",
) -> dict[str, Any]:
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    rows = conn.execute(
        "SELECT * FROM messages WHERE provider=? AND account_id=? AND status='classified' AND category=?",
        (cfg.provider.type, cfg.provider.account_id, filters.category.value),
    ).fetchall()
    counts = {"matched": 0, "protected": 0, "unchanged": 0, "missing_date": 0, "eligible": 0, "selected": 0}
    eligible_rows: list[dict[str, Any]] = []
    for row in rows:
        d = dict(row)
        matches, missing_date = _matches_filters(d, filters, now=now)
        if missing_date:
            counts["missing_date"] += 1
            continue
        if not matches:
            continue
        counts["matched"] += 1
        msg = NormalizedMessage(
            provider=str(d.get("provider") or cfg.provider.type),
            account_id=str(d.get("account_id") or cfg.provider.account_id),
            message_id=str(d.get("message_id") or ""),
            subject=str(d.get("subject") or ""),
            sender_address=d.get("sender_address"),
            sender_name=d.get("sender_name"),
            date=d.get("date"),
            starred=bool(d.get("starred")),
            important=None if d.get("important") is None else bool(d.get("important")),
        )
        if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE} and is_move_protected(msg, category=filters.category):
            counts["protected"] += 1
            continue
        if str(d.get("intended_action") or "") == action.value:
            counts["unchanged"] += 1
            continue
        counts["eligible"] += 1
        eligible_rows.append(d)

    eligible_rows.sort(key=lambda d: _date_sort_key(d.get("date"), str(d.get("message_id") or "")))
    limit = getattr(filters, "limit", None)
    selected_ids = [str(d["message_id"]) for d in (eligible_rows[:limit] if limit is not None else eligible_rows)]
    counts["selected"] = len(selected_ids)
    counts["limited"] = counts["eligible"] - counts["selected"]
    return {"counts": counts, "selected_ids": selected_ids}


def apply_chat_overrides(
    conn,
    *,
    cfg: AppConfig,
    overrides: dict[Category, IntendedAction] | None = None,
    action: Optional[IntendedAction] = None,
    tagging_mode: str = "folders",
    filters: Any = None,
    selected_ids: Optional[Sequence[str]] = None,
) -> dict[str, int]:
    """Re-plan already-classified pending messages using chat action overrides.

    Only affects status='classified' rows; never touches applied messages or
    protected (starred/important/NEVER_ARCHIVE) moves.
    """
    counts = {"updated": 0, "protected": 0, "matched": 0}
    extra = {"unchanged": 0, "missing_date": 0, "skipped": 0}
    if selected_ids is not None:
        if action is None:
            raise ValueError("action is required when selected_ids is provided")
        by_id = {
            str(r["message_id"]): dict(r)
            for r in conn.execute(
                "SELECT * FROM messages WHERE provider=? AND account_id=? AND status='classified'",
                (cfg.provider.type, cfg.provider.account_id),
            ).fetchall()
        }
        for message_id in selected_ids:
            d = by_id.get(str(message_id))
            if d is None:
                # Row was applied, skipped or otherwise left classified status since preview.
                extra["skipped"] += 1
                continue
            counts["matched"] += 1
            if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE}:
                try:
                    cat = Category(d["category"]) if d.get("category") else Category.UNKNOWN
                except Exception:
                    cat = Category.UNKNOWN
                msg = NormalizedMessage(
                    provider=str(d.get("provider") or cfg.provider.type),
                    account_id=str(d.get("account_id") or cfg.provider.account_id),
                    message_id=str(d.get("message_id") or ""),
                    subject=str(d.get("subject") or ""),
                    sender_address=d.get("sender_address"),
                    sender_name=d.get("sender_name"),
                    date=d.get("date"),
                    starred=bool(d.get("starred")),
                    important=None if d.get("important") is None else bool(d.get("important")),
                )
                if is_move_protected(msg, category=cat):
                    counts["protected"] += 1
                    continue
            if str(d.get("intended_action") or "") == action.value:
                extra["unchanged"] += 1
                continue
            conn.execute(
                "UPDATE messages SET intended_action=?, updated_at=? WHERE provider=? AND account_id=? AND message_id=?",
                (action.value, utc_now_iso(), cfg.provider.type, cfg.provider.account_id, d["message_id"]),
            )
            counts["updated"] += 1
        conn.commit()
        return {**counts, **extra}

    rows = conn.execute(
        "SELECT * FROM messages WHERE provider=? AND account_id=? AND status='classified'",
        (cfg.provider.type, cfg.provider.account_id),
    ).fetchall()
    for row in rows:
        d = dict(row)
        try:
            cat = Category(d["category"]) if d.get("category") else Category.UNKNOWN
        except Exception:
            cat = Category.UNKNOWN
        action = (overrides or {}).get(cat)
        if action is None:
            continue
        if filters is not None and getattr(filters, "category", None) != cat:
            continue
        if filters is not None:
            matches, missing_date = _matches_filters(d, filters)
            if missing_date:
                extra["missing_date"] += 1
                continue
            if not matches:
                continue
        counts["matched"] += 1
        msg = NormalizedMessage(
            provider=str(d.get("provider") or cfg.provider.type),
            account_id=str(d.get("account_id") or cfg.provider.account_id),
            message_id=str(d.get("message_id") or ""),
            subject=str(d.get("subject") or ""),
            sender_address=d.get("sender_address"),
            sender_name=d.get("sender_name"),
            date=d.get("date"),
            starred=bool(d.get("starred")),
            important=None if d.get("important") is None else bool(d.get("important")),
        )
        if action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE} and is_move_protected(msg, category=cat):
            counts["protected"] += 1
            continue
        if str(d.get("intended_action") or "") == action.value:
            extra["unchanged"] += 1
            continue
        conn.execute(
            "UPDATE messages SET intended_action=?, updated_at=? WHERE provider=? AND account_id=? AND message_id=?",
            (action.value, utc_now_iso(), cfg.provider.type, cfg.provider.account_id, d["message_id"]),
        )
        counts["updated"] += 1
    conn.commit()
    return {**counts, **extra}


def plan_apply(conn, *, cfg: AppConfig, limit: Optional[int] = None, tagging_mode: str | None = None) -> list[dict[str, Any]]:
    from ..storage.db import list_pending_actions

    mode = tagging_mode or _infer_tagging_mode(cfg)
    tag_fallback = _tag_fallback_for_mode(mode)
    rows = list_pending_actions(conn, cfg.provider.type, cfg.provider.account_id, limit=limit)
    plan = []
    for row in rows:
        action = row.get("intended_action") or IntendedAction.NOOP.value
        dest = None
        downgraded = False
        msg = NormalizedMessage(
            provider=str(row.get("provider") or cfg.provider.type),
            account_id=str(row.get("account_id") or cfg.provider.account_id),
            message_id=str(row.get("message_id") or ""),
            subject=str(row.get("subject") or ""),
            sender_address=row.get("sender_address"),
            sender_name=row.get("sender_name"),
            date=row.get("date"),
            starred=bool(row.get("starred")),
            important=None if row.get("important") is None else bool(row.get("important")),
            folder=row.get("folder"),
            uidvalidity=row.get("uidvalidity"),
        )
        if action in {IntendedAction.TAG_AND_ARCHIVE.value, IntendedAction.TRASH.value} and is_move_protected(msg, category=row.get("category")):
            downgraded = True
            action = tag_fallback.value
            conn.execute(
                "UPDATE messages SET intended_action=?, updated_at=? WHERE provider=? AND account_id=? AND message_id=?",
                (action, utc_now_iso(), cfg.provider.type, cfg.provider.account_id, row["message_id"]),
            )
            # Downgrade is stable in DB; do not plan a mailbox move.
            plan.append({
                "message_id": row["message_id"],
                "category": row.get("category"),
                "intended_action": action,
                "destination_folder": None,
                "current_location": row.get("current_location") or (f"{row.get('folder')}:{row.get('message_id')}" if row.get("folder") else None),
                "subject": row.get("subject"),
                "downgraded_protected": True,
            })
            continue
        if action == IntendedAction.TAG_AND_ARCHIVE.value and row.get("category"):
            dest = f"AI/{row['category']}"
        plan.append({
            "message_id": row["message_id"],
            "category": row.get("category"),
            "intended_action": action,
            "destination_folder": dest,
            "current_location": row.get("current_location") or (f"{row.get('folder')}:{row.get('message_id')}" if row.get("folder") else None),
            "subject": row.get("subject"),
        })
    if any(item.get('downgraded_protected') for item in plan):
        conn.commit()
    return plan


def apply_planned_actions(
    *,
    conn,
    cfg: AppConfig,
    provider,
    plan: list[dict[str, Any]],
    run_id: Optional[str] = None,
    mode: str = "apply",
    progress=None,
) -> dict[str, Any]:
    from ..storage.db import finish_run, get_run, list_actions_for_run, mark_message_applied, mark_message_error, record_action, start_run
    from ..core.contracts import ApplyActionRequest

    run_id = run_id or str(uuid.uuid4())
    run = get_run(conn, run_id)
    if run is None:
        start_run(conn, run_id=run_id, provider=cfg.provider.type, account_id=cfg.provider.account_id, mode=mode, config_snapshot=config_to_dict(cfg))
    else:
        # Resume must stay on the same account/provider context.
        if str(run.get('provider')) != cfg.provider.type or str(run.get('account_id')) != cfg.provider.account_id:
            raise ValueError(f'run_id belongs to a different account: {run.get("provider")}:{run.get("account_id")}')

    already = {a["message_id"] for a in list_actions_for_run(conn, run_id) if a.get("action_type") == "apply"}
    counts = {"planned": len(plan), "applied": 0, "skipped": 0, "errors": 0, "refused": 0}
    # Folder fallback: ensure destinations exist before mutating.
    cats = sorted({p["category"] for p in plan if p.get("destination_folder") and p.get("category")})
    if cats and hasattr(provider, "ensure_tag_destinations"):
        provider.ensure_tag_destinations(cats)

    interrupted = False
    work: list[dict[str, Any]] = []
    for idx, item in enumerate(plan):
        message_id = str(item["message_id"])
        if message_id in already:
            counts["skipped"] += 1
            if progress:
                try:
                    progress("apply_item_done", {"index": idx, "total": len(plan), "message_id": message_id, "status": "skipped"})
                except Exception:
                    pass
            continue
        row = conn.execute(
            "SELECT * FROM messages WHERE provider=? AND account_id=? AND message_id=?",
            (cfg.provider.type, cfg.provider.account_id, message_id),
        ).fetchone()
        if row is None:
            counts["errors"] += 1
            if progress:
                try:
                    progress("apply_item_done", {"index": idx, "total": len(plan), "message_id": message_id, "status": "error"})
                except Exception:
                    pass
            continue
        rowd = dict(row)
        # Fix 3: refused/downgraded rows leave pending queue; skip rows no longer pending.
        if str(rowd.get("status") or "") != MessageStatus.CLASSIFIED.value:
            counts["skipped"] += 1
            if progress:
                try:
                    progress("apply_item_done", {"index": idx, "total": len(plan), "message_id": message_id, "status": "skipped"})
                except Exception:
                    pass
            continue
        msg = NormalizedMessage(
            provider=rowd["provider"],
            account_id=rowd["account_id"],
            message_id=rowd["message_id"],
            thread_id=rowd.get("thread_id"),
            sender_address=rowd.get("sender_address"),
            sender_name=rowd.get("sender_name"),
            subject=rowd.get("subject") or "",
            date=rowd.get("date"),
            unread=bool(rowd["unread"]) if rowd.get("unread") is not None else True,
            starred=bool(rowd["starred"]) if rowd.get("starred") is not None else False,
            important=None if rowd.get("important") is None else bool(rowd["important"]),
            folder=rowd.get("folder"),
            uidvalidity=rowd.get("uidvalidity"),
            headers={"Message-ID": rowd.get("message_id_header") or ""},
        )
        action = IntendedAction(item.get("intended_action") or rowd.get("intended_action") or IntendedAction.NOOP.value)
        # Downgraded protected rows were stabilized in DB by plan_apply; never mutate mailbox for them.
        if item.get("downgraded_protected") and action in {IntendedAction.NOOP, IntendedAction.TAG_ONLY}:
            # If downgraded to TAG_ONLY on a native-tags account it's safe, but only when provider supports it.
            # For NOOP (folder fallback) skip entirely.
            if action == IntendedAction.NOOP:
                counts["skipped"] += 1
                if progress:
                    try:
                        progress("apply_item_done", {"index": idx, "total": len(plan), "message_id": message_id, "status": "skipped"})
                    except Exception:
                        pass
                continue
        req = ApplyActionRequest(message=msg, category=str(rowd.get("category") or "Unknown"), intended_action=action, destination_folder=item.get("destination_folder"))
        work.append({"idx": idx, "rowd": rowd, "msg": msg, "action": action, "req": req, "message_id": message_id})

    def _record(entry, result):
        rowd = entry["rowd"]; msg = entry["msg"]; action = entry["action"]; idx = entry["idx"]; message_id = entry["message_id"]
        if not result.ok:
            mark_message_error(conn, cfg.provider.type, cfg.provider.account_id, message_id, result.error or "apply failed")
            counts["errors"] += 1
            conn.commit()
            status = "error"
        elif getattr(result, "skipped", False) or getattr(result, "reason", None):
            details = {"intended_action": action.value, "category": rowd.get("category"), "source_uid": msg.message_id, "source_folder": msg.folder, "uidvalidity": msg.uidvalidity, "reason": result.reason}
            if getattr(result, "details", None):
                details.update(result.details)
            record_action(conn, run_id=run_id, provider=cfg.provider.type, account_id=cfg.provider.account_id, message_id=message_id, action_type="refused", before_location=result.before_location, after_location=result.after_location, before_tags=result.before_tags, after_tags=result.after_tags, details=details)
            # Refused rows must leave pending queue (Fix 3): downgrade intended action to tag-fallback/noop and mark skipped (no schema change).
            tag_fallback = _tag_fallback_for_mode(_infer_tagging_mode(cfg))
            downgraded_action = tag_fallback.value
            conn.execute(
                "UPDATE messages SET status=?, intended_action=?, error_text=?, updated_at=? WHERE provider=? AND account_id=? AND message_id=?",
                (MessageStatus.SKIPPED.value, downgraded_action, str(result.reason or "refused")[:500], utc_now_iso(), cfg.provider.type, cfg.provider.account_id, message_id),
            )
            counts["refused"] += 1
            conn.commit()
            status = "refused"
        else:
            details = {"intended_action": action.value, "category": rowd.get("category"), "source_uid": msg.message_id, "source_folder": msg.folder, "uidvalidity": msg.uidvalidity}
            if getattr(result, "details", None):
                details.update(result.details)
            record_action(conn, run_id=run_id, provider=cfg.provider.type, account_id=cfg.provider.account_id, message_id=message_id, action_type="apply", before_location=result.before_location, after_location=result.after_location, before_tags=result.before_tags, after_tags=result.after_tags, details=details)
            mark_message_applied(conn, cfg.provider.type, cfg.provider.account_id, message_id, after_location=result.after_location, intended_action=action.value)
            if getattr(result, "details", None) and result.details.get("warning"):
                conn.execute("UPDATE messages SET error_text=?, updated_at=? WHERE provider=? AND account_id=? AND message_id=?", (str(result.details.get("warning"))[:500], utc_now_iso(), cfg.provider.type, cfg.provider.account_id, message_id))
            counts["applied"] += 1
            conn.commit()
            status = "applied"
        if progress:
            try:
                progress("apply_item_done", {"index": idx, "total": len(plan), "message_id": message_id, "status": status})
            except Exception:
                pass

    try:
        use_batch = bool(work) and hasattr(provider, "apply_actions") and cfg.provider.type == "gmail"
        if use_batch:
            chunk_size = 100  # checkpoint/resume-friendly; batchModify allows up to 1000 ids
            for i in range(0, len(work), chunk_size):
                chunk = work[i:i+chunk_size]
                for e in chunk:
                    if progress:
                        try:
                            progress("apply_item_start", {"index": e["idx"], "total": len(plan), "message_id": e["message_id"]})
                        except Exception:
                            pass
                try:
                    results = provider.apply_actions([e["req"] for e in chunk])
                except KeyboardInterrupt:
                    interrupted = True
                    conn.commit()
                    break
                except Exception:
                    results = []
                if len(results) != len(chunk):
                    results = []
                    for e in chunk:
                        try:
                            results.append(provider.apply_action(e["req"]))
                        except Exception as ex:
                            results.append(ApplyActionResult(message_id=e["message_id"], ok=False, error=f"{type(ex).__name__}: {ex}"))
                for e, r in zip(chunk, results):
                    try:
                        _record(e, r)
                    except KeyboardInterrupt:
                        interrupted = True
                        conn.commit()
                        break
                if interrupted:
                    break
        else:
            for entry in work:
                if progress:
                    try:
                        progress("apply_item_start", {"index": entry["idx"], "total": len(plan), "message_id": entry["message_id"]})
                    except Exception:
                        pass
                try:
                    result = provider.apply_action(entry["req"])
                except KeyboardInterrupt:
                    interrupted = True
                    conn.commit()
                    break
                except Exception as e:
                    mark_message_error(conn, cfg.provider.type, cfg.provider.account_id, entry["message_id"], f"{type(e).__name__}: {e}")
                    counts["errors"] += 1
                    conn.commit()
                    if progress:
                        try:
                            progress("apply_item_done", {"index": entry["idx"], "total": len(plan), "message_id": entry["message_id"], "status": "error"})
                        except Exception:
                            pass
                    continue
                _record(entry, result)
    except KeyboardInterrupt:
        interrupted = True
    finish_run(conn, run_id=run_id, counts=counts)
    conn.commit()
    return {"run_id": run_id, "counts": counts, "resumed": bool(already), "interrupted": interrupted}


def undo_run(*, conn, cfg: AppConfig, provider, run_id: str) -> dict[str, Any]:
    from ..storage.db import finish_run, list_actions_for_run, record_action, start_run

    actions = list_actions_for_run(conn, run_id)
    to_undo = [a for a in actions if a.get("action_type") == "apply"]
    undo_run_id = str(uuid.uuid4())
    start_run(conn, run_id=undo_run_id, provider=cfg.provider.type, account_id=cfg.provider.account_id, mode="undo", config_snapshot=config_to_dict(cfg))
    counts = {"selected": len(to_undo), "undone": 0, "errors": 0}
    for action in reversed(to_undo):  # reverse chronological for safety
        try:
            result = provider.reverse_action(action)
        except Exception as e:
            counts["errors"] += 1
            record_action(
                conn,
                run_id=undo_run_id,
                provider=str(action.get("provider") or cfg.provider.type),
                account_id=str(action.get("account_id") or cfg.provider.account_id),
                message_id=str(action.get("message_id")),
                action_type="undo_error",
                before_location=action.get("after_location"),
                after_location=action.get("before_location"),
                before_tags=[],
                after_tags=[],
                details={"source_run_id": run_id, "source_action_id": action.get("id"), "error": f"{type(e).__name__}: {e}"},
            )
            conn.commit()
            continue
        details = action.get("details") if isinstance(action.get("details"), dict) else {}
        original_action = details.get("intended_action")
        if result.ok:
            conn.execute(
                "UPDATE messages SET status='classified', intended_action=COALESCE(?, 'noop'), current_location=COALESCE(?, current_location), error_text=NULL, updated_at=? WHERE provider=? AND account_id=? AND message_id=?",
                (original_action, result.after_location or action.get("before_location"), utc_now_iso(), cfg.provider.type, cfg.provider.account_id, str(action.get("message_id"))),
            )
            record_action(
                conn,
                run_id=undo_run_id,
                provider=cfg.provider.type,
                account_id=cfg.provider.account_id,
                message_id=str(action.get("message_id")),
                action_type="undo",
                before_location=result.before_location,
                after_location=result.after_location,
                before_tags=result.before_tags,
                after_tags=result.after_tags,
                details={"source_run_id": run_id, "source_action_id": action.get("id"), "result": getattr(result, "details", None)},
            )
            counts["undone"] += 1
        else:
            counts["errors"] += 1
            record_action(
                conn,
                run_id=undo_run_id,
                provider=cfg.provider.type,
                account_id=cfg.provider.account_id,
                message_id=str(action.get("message_id")),
                action_type="undo_error",
                before_location=result.before_location or action.get("after_location"),
                after_location=result.after_location or action.get("before_location"),
                before_tags=result.before_tags,
                after_tags=result.after_tags,
                details={"source_run_id": run_id, "source_action_id": action.get("id"), "error": result.error, "result": getattr(result, "details", None)},
            )
        conn.commit()
    finish_run(conn, run_id=undo_run_id, counts=counts)
    conn.commit()
    return {"run_id": undo_run_id, "target_run_id": run_id, "counts": counts}


