from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional, Protocol, Sequence

from .models import IntendedAction, NormalizedMessage


@dataclass(slots=True)
class ProviderCapabilities:
    provider: str
    supports_multiple_tags: bool = False
    supports_tag_without_move: bool = False
    supports_archive_semantics: bool = False
    supports_server_preview: bool = False
    supports_importance_flag: bool = False
    supports_batch_mutation: bool = False
    supports_trash: bool = False
    supports_permanent_delete: bool = False
    has_stable_message_ids: bool = True
    tagging_mode: str = "unknown"  # native_tags | keywords | folders | record_only
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TargetFilter:
    mailbox: str = "INBOX"
    unread_only: bool = True
    max_messages: Optional[int] = None
    query: Optional[str] = None


@dataclass(slots=True)
class MessageSummaryPage:
    message_ids: list[str]
    next_page_token: Optional[str] = None


@dataclass(slots=True)
class ApplyActionRequest:
    message: NormalizedMessage
    category: str
    intended_action: IntendedAction
    destination_tag: Optional[str] = None
    destination_folder: Optional[str] = None


@dataclass(slots=True)
class ApplyActionResult:
    message_id: str
    ok: bool
    before_location: Optional[str] = None
    after_location: Optional[str] = None
    before_tags: list[str] = field(default_factory=list)
    after_tags: list[str] = field(default_factory=list)
    error: Optional[str] = None
    skipped: bool = False
    reason: Optional[str] = None
    details: dict[str, object] = field(default_factory=dict)


class MailProvider(Protocol):
    """Provider contract. Implementations must not require core changes."""

    provider_name: str

    def authenticate(self) -> None:
        ...

    def list_targets(self, target: TargetFilter, page_token: Optional[str] = None) -> MessageSummaryPage:
        ...

    def fetch_summaries(self, message_ids: Sequence[str]) -> list[NormalizedMessage]:
        ...

    def ensure_tag_destinations(self, categories: Iterable[str]) -> dict[str, str]:
        """Create missing tag/label/category/folder destinations. Return mapping category->destination."""

    def apply_action(self, request: ApplyActionRequest) -> ApplyActionResult:
        ...

    def reverse_action(self, action_log_entry: dict) -> ApplyActionResult:
        ...

    def declare_capabilities(self) -> ProviderCapabilities:
        ...
