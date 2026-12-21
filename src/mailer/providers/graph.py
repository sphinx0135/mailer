from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

from ..core.contracts import (
    ApplyActionRequest,
    ApplyActionResult,
    MessageSummaryPage,
    ProviderCapabilities,
    TargetFilter,
)
from ..core.models import IntendedAction, NormalizedMessage


class GraphProviderError(RuntimeError):
    pass


@dataclass(slots=True)
class GraphConfig:
    account_id: str = "default"
    tenant_id: str = "common"
    client_id: str = ""
    token_cache_file: str = ""
    user_id: str = "me"
    inbox_folder: str = "Inbox"
    archive_folder: str = "Archive"
    scopes: tuple[str, ...] = ("Mail.ReadWrite",)


class GraphProvider:
    """Microsoft Graph adapter skeleton (Phase 7)."""

    provider_name = "graph"

    def __init__(self, config: GraphConfig, *, client: Any | None = None):
        self.config = config
        self.client = client
        self.category_cache: set[str] = set()

    def authenticate(self) -> None:
        if self.client is None:
            raise GraphProviderError("Graph client not configured. Phase 7 skeleton: inject client or configure OAuth/BYO credentials.")
        if hasattr(self.client, "authenticate"):
            self.client.authenticate()

    def _require_client(self) -> Any:
        if self.client is None:
            raise GraphProviderError("Graph client is not authenticated/configured")
        return self.client

    def list_targets(self, target: TargetFilter, page_token: Optional[str] = None) -> MessageSummaryPage:
        client = self._require_client()
        resp = client.list_messages(user_id=self.config.user_id, folder=target.mailbox or self.config.inbox_folder, unread_only=target.unread_only, top=target.max_messages, page_token=page_token)
        ids = [m["id"] for m in resp.get("value", []) if isinstance(m, dict) and m.get("id")]
        return MessageSummaryPage(message_ids=ids, next_page_token=resp.get("@odata.nextLink"))

    def fetch_summaries(self, message_ids: Sequence[str]) -> list[NormalizedMessage]:
        client = self._require_client()
        out: list[NormalizedMessage] = []
        for mid in message_ids:
            msg = client.get_message(user_id=self.config.user_id, message_id=mid)
            out.append(
                NormalizedMessage(
                    provider=self.provider_name,
                    account_id=self.config.account_id,
                    message_id=str(msg.get("id", mid)),
                    thread_id=msg.get("conversationId"),
                    sender_address=((msg.get("from") or {}).get("emailAddress") or {}).get("address"),
                    sender_name=((msg.get("from") or {}).get("emailAddress") or {}).get("name"),
                    subject=msg.get("subject", ""),
                    date=msg.get("receivedDateTime"),
                    unsubscribe=None,
                    list_id=None,
                    preview=msg.get("bodyPreview"),
                    unread=bool(msg.get("isRead") is False),
                    starred=False,
                    important=(str(msg.get("importance", "")).lower() == "high"),
                    folder=self.config.inbox_folder,
                    headers={"X-Graph-Categories": ",".join(str(x) for x in (msg.get("categories") or []))},
                )
            )
        return out

    def ensure_tag_destinations(self, categories: Iterable[str]) -> dict[str, str]:
        # Graph categories are string tags; no server-side create required for basic use.
        mapping = {}
        for cat in categories:
            name = f"AI/{cat}"
            self.category_cache.add(name)
            mapping[cat] = name
        return mapping

    def apply_action(self, request: ApplyActionRequest) -> ApplyActionResult:
        client = self._require_client()
        msg = request.message
        raw = (msg.headers or {}).get("X-Graph-Categories", "")
        categories = [x for x in raw.split(",") if x]
        cat_name = f"AI/{request.category}" if request.category else None
        before_loc = msg.folder or self.config.inbox_folder
        after_loc = before_loc
        if request.intended_action in {IntendedAction.TAG_ONLY, IntendedAction.TAG_AND_ARCHIVE} and cat_name and cat_name not in categories:
            categories.append(cat_name)
        if request.intended_action == IntendedAction.TAG_AND_ARCHIVE:
            client.move_message(user_id=self.config.user_id, message_id=msg.message_id, destination_folder=self.config.archive_folder)
            after_loc = self.config.archive_folder
        # Update categories when tagging/archiving.
        client.update_message_categories(user_id=self.config.user_id, message_id=msg.message_id, categories=categories)
        before_tags = [x for x in ((msg.headers or {}).get("X-Graph-Categories", "").split(",")) if x]
        return ApplyActionResult(
            message_id=msg.message_id,
            ok=True,
            before_location=before_loc,
            after_location=after_loc,
            before_tags=before_tags,
            after_tags=categories,
            details={"category": cat_name, "destination_folder": self.config.archive_folder if request.intended_action == IntendedAction.TAG_AND_ARCHIVE else None},
        )

    def reverse_action(self, action_log_entry: dict) -> ApplyActionResult:
        client = self._require_client()
        msg_id = str(action_log_entry.get("message_id") or "")
        before_loc = action_log_entry.get("before_location") or self.config.inbox_folder
        after_loc = action_log_entry.get("after_location") or self.config.archive_folder
        details = action_log_entry.get("details") if isinstance(action_log_entry.get("details"), dict) else {}
        category = details.get("category")
        # Move back if archived.
        if str(after_loc).lower() == self.config.archive_folder.lower() and str(before_loc).lower() != str(after_loc).lower():
            client.move_message(user_id=self.config.user_id, message_id=msg_id, destination_folder=str(before_loc))
        # Best effort category removal: fetch then patch.
        msg = client.get_message(user_id=self.config.user_id, message_id=msg_id)
        cats = [str(x) for x in (msg.get("categories") or [])]
        if category and category in cats:
            cats = [c for c in cats if c != category]
            client.update_message_categories(user_id=self.config.user_id, message_id=msg_id, categories=cats)
        return ApplyActionResult(message_id=msg_id, ok=True, before_location=str(after_loc), after_location=str(before_loc), before_tags=[], after_tags=cats)

    def declare_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider=self.provider_name,
            supports_multiple_tags=True,
            supports_tag_without_move=True,
            supports_archive_semantics=True,
            supports_server_preview=True,
            supports_importance_flag=True,
            supports_batch_mutation=True,
            has_stable_message_ids=True,
            tagging_mode="native_tags",
            notes=["Microsoft Graph adapter skeleton (Phase 7). OAuth/BYO credentials wiring pending."],
        )
