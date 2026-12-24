from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Category(str, Enum):
    NEEDS_ACTION = "Needs-Action"
    PERSONAL = "Personal"
    FINANCE = "Finance"
    TRAVEL = "Travel"
    RECEIPTS = "Receipts"
    NOTIFICATIONS = "Notifications"
    NEWSLETTERS = "Newsletters"
    PROMOTIONS = "Promotions"
    SOCIAL = "Social"
    UNKNOWN = "Unknown"


ARCHIVE_ELIGIBLE_DEFAULT = {
    Category.RECEIPTS,
    Category.NOTIFICATIONS,
    Category.NEWSLETTERS,
    Category.PROMOTIONS,
    Category.SOCIAL,
}
NEVER_ARCHIVE = {Category.NEEDS_ACTION, Category.PERSONAL, Category.UNKNOWN}


class MessageStatus(str, Enum):
    PENDING = "pending"
    CLASSIFIED = "classified"
    APPLIED = "applied"
    ERROR = "error"
    SKIPPED = "skipped"


class DecisionSource(str, Enum):
    CACHE = "cache"
    LLM = "llm"
    MANUAL = "manual"
    OVERRIDE = "override"


class IntendedAction(str, Enum):
    TAG_ONLY = "tag_only"
    TAG_AND_ARCHIVE = "tag_and_archive"
    TRASH = "trash"
    NOOP = "noop"


class ActionType(str, Enum):
    APPLY = "apply"
    REFUSED = "refused"
    UNDO = "undo"
    UNDO_ERROR = "undo_error"


@dataclass(slots=True)
class NormalizedMessage:
    provider: str
    account_id: str
    message_id: str
    thread_id: Optional[str] = None
    sender_address: Optional[str] = None
    sender_name: Optional[str] = None
    subject: str = ""
    date: Optional[str] = None
    unsubscribe: Optional[str] = None
    list_id: Optional[str] = None
    preview: Optional[str] = None
    unread: bool = True
    starred: bool = False
    important: Optional[bool] = None  # None when platform has no concept
    folder: Optional[str] = None  # IMAP
    uidvalidity: Optional[int] = None  # IMAP
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class Classification:
    message_id: str
    category: Category
    confidence: float
    reason: Optional[str] = None
    source: DecisionSource = DecisionSource.LLM
    model: Optional[str] = None

    def normalized_category(self) -> Category:
        try:
            return Category(self.category)
        except Exception:
            return Category.UNKNOWN


@dataclass(slots=True)
class ActionRecord:
    provider: str
    account_id: str
    message_id: str
    run_id: str
    action_type: str
    before_location: Optional[str] = None
    after_location: Optional[str] = None
    before_tags: list[str] = field(default_factory=list)
    after_tags: list[str] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now_iso)
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class Decision:
    message: NormalizedMessage
    classification: Classification
    intended_action: IntendedAction = IntendedAction.NOOP
    destination: Optional[str] = None


@dataclass(slots=True)
class RunRecord:
    run_id: str
    provider: str
    account_id: str
    mode: str
    started_at: str = field(default_factory=utc_now_iso)
    ended_at: Optional[str] = None
    counts: dict[str, int] = field(default_factory=dict)
    config_snapshot: dict[str, Any] = field(default_factory=dict)
