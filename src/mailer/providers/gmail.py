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


class GmailProviderError(RuntimeError):
    pass


@dataclass(slots=True)
class GmailConfig:
    account_id: str = "default"
    credentials_file: str = ""
    token_file: str = ""
    inbox_label: str = "INBOX"
    archive_remove_inbox: bool = True
    user_id: str = "me"
    scopes: tuple[str, ...] = ("https://www.googleapis.com/auth/gmail.modify",)


class GmailProvider:
    """Gmail adapter skeleton (Phase 7).

    Design notes:
    - Uses injected client for tests; real Google API client wiring is added later.
    - Never requests scopes beyond gmail.modify.
    - Archive means remove INBOX label; never remove UNREAD.
    """

    provider_name = "gmail"

    def __init__(self, config: GmailConfig, *, client: Any | None = None):
        self.config = config
        self.client = client
        self.label_name_to_id: dict[str, str] = {}

    def authenticate(self) -> None:
        if self.client is None:
            raise GmailProviderError(
                "Gmail OAuth client not configured. Phase 7 skeleton: provide credentials/token setup (BYO OAuth) or inject a client for tests."
            )
        # Real implementation will perform consent/refresh here.
        if hasattr(self.client, "authenticate"):
            self.client.authenticate()

    def _require_client(self) -> Any:
        if self.client is None:
            raise GmailProviderError("Gmail client is not authenticated/configured")
        return self.client

    def list_targets(self, target: TargetFilter, page_token: Optional[str] = None) -> MessageSummaryPage:
        client = self._require_client()
        q = target.query
        if not q:
            q = f"in:{target.mailbox.lower() if target.mailbox else 'inbox'}"
            if target.unread_only:
                q += " is:unread"
        resp = client.list_messages(user_id=self.config.user_id, q=q, page_token=page_token, max_results=target.max_messages)
        ids = [m["id"] for m in resp.get("messages", []) if isinstance(m, dict) and m.get("id")]
        return MessageSummaryPage(message_ids=ids, next_page_token=resp.get("nextPageToken"))

    def fetch_summaries(self, message_ids: Sequence[str]) -> list[NormalizedMessage]:
        client = self._require_client()
        out: list[NormalizedMessage] = []
        for mid in message_ids:
            msg = client.get_message_metadata(user_id=self.config.user_id, message_id=mid)
            payload = msg.get("payload", {}) if isinstance(msg, dict) else {}
            headers = {h.get("name", ""): h.get("value", "") for h in payload.get("headers", []) if isinstance(h, dict)}
            label_ids = set(msg.get("labelIds", []) if isinstance(msg, dict) else [])
            out.append(
                NormalizedMessage(
                    provider=self.provider_name,
                    account_id=self.config.account_id,
                    message_id=str(msg.get("id", mid)),
                    thread_id=msg.get("threadId"),
                    sender_address=_from_address(headers.get("From", "")),
                    sender_name=_from_name(headers.get("From", "")),
                    subject=headers.get("Subject", ""),
                    date=headers.get("Date"),
                    unsubscribe=headers.get("List-Unsubscribe") or None,
                    list_id=headers.get("List-Id") or None,
                    preview=msg.get("snippet"),
                    unread="UNREAD" in label_ids,
                    starred="STARRED" in label_ids,
                    important="IMPORTANT" in label_ids,
                    folder="INBOX" if "INBOX" in label_ids else None,
                    headers={
                        "Message-ID": headers.get("Message-ID", ""),
                        "List-Unsubscribe": headers.get("List-Unsubscribe", ""),
                        "List-Id": headers.get("List-Id", ""),
                        "X-Gmail-Label-Ids": ",".join(sorted(label_ids)),
                    },
                )
            )
        return out

    def ensure_tag_destinations(self, categories: Iterable[str]) -> dict[str, str]:
        client = self._require_client()
        existing = client.list_labels(user_id=self.config.user_id)
        by_name = {lab.get("name"): lab.get("id") for lab in existing.get("labels", []) if isinstance(lab, dict)}
        mapping: dict[str, str] = {}
        for cat in categories:
            name = f"AI/{cat}"
            label_id = by_name.get(name)
            if not label_id:
                created = client.create_label(user_id=self.config.user_id, name=name)
                label_id = created.get("id") if isinstance(created, dict) else None
                if not label_id:
                    raise GmailProviderError(f"Failed to create/find Gmail label: {name}")
                by_name[name] = label_id
            mapping[cat] = str(label_id)
            self.label_name_to_id[name] = str(label_id)
        return mapping

    def apply_action(self, request: ApplyActionRequest) -> ApplyActionResult:
        client = self._require_client()
        msg = request.message
        add_ids: list[str] = []
        remove_ids: list[str] = []
        label_name = f"AI/{request.category}" if request.category else None
        if request.intended_action in {IntendedAction.TAG_ONLY, IntendedAction.TAG_AND_ARCHIVE} and label_name:
            # ensure destination exists / resolve
            mapping = self.ensure_tag_destinations([request.category])
            add_ids.append(mapping[request.category])
        if request.intended_action == IntendedAction.TAG_AND_ARCHIVE:
            remove_ids.append("INBOX")
        # Never remove UNREAD.
        remove_ids = [x for x in remove_ids if x != "UNREAD"]
        raw = (msg.headers or {}).get("X-Gmail-Label-Ids", "")
        before = [x for x in raw.split(",") if x] or ([] if not msg.unread else ["UNREAD"])
        if not add_ids and not remove_ids:
            return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder, before_tags=before, after_tags=before)
        client.modify_message_labels(user_id=self.config.user_id, message_id=msg.message_id, add_label_ids=add_ids, remove_label_ids=remove_ids)
        after = sorted(set(before).union(add_ids).difference(remove_ids))
        return ApplyActionResult(
            message_id=msg.message_id,
            ok=True,
            before_location=msg.folder,
            after_location=("ARCHIVE" if "INBOX" in remove_ids else msg.folder),
            before_tags=before,
            after_tags=after,
            details={"added_label_ids": add_ids, "removed_label_ids": remove_ids, "label_name": label_name},
        )

    def reverse_action(self, action_log_entry: dict) -> ApplyActionResult:
        client = self._require_client()
        details = action_log_entry.get("details") if isinstance(action_log_entry.get("details"), dict) else {}
        add_back = [str(x) for x in (details.get("removed_label_ids") or [])]
        remove_again = [str(x) for x in (details.get("added_label_ids") or [])]
        # Never touch UNREAD on undo.
        add_back = [x for x in add_back if x != "UNREAD"]
        remove_again = [x for x in remove_again if x != "UNREAD"]
        msg_id = str(action_log_entry.get("message_id") or "")
        if not msg_id:
            return ApplyActionResult(message_id=msg_id, ok=False, error="Missing message_id in action log")
        client.modify_message_labels(user_id=self.config.user_id, message_id=msg_id, add_label_ids=add_back, remove_label_ids=remove_again)
        before_loc = action_log_entry.get("after_location")
        after_loc = action_log_entry.get("before_location")
        return ApplyActionResult(message_id=msg_id, ok=True, before_location=before_loc, after_location=after_loc, before_tags=[], after_tags=[], details={"restored_label_ids": add_back, "removed_label_ids": remove_again})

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
            notes=["Gmail adapter skeleton (Phase 7). OAuth/BYO credentials wiring pending."],
        )


def _from_address(value: str) -> str | None:
    if "<" in value and ">" in value:
        return value.split("<", 1)[1].split(">", 1)[0].strip() or None
    value = value.strip()
    return value or None


def _from_name(value: str) -> str | None:
    if "<" in value:
        name = value.split("<", 1)[0].strip().strip('"')
        return name or None
    return None
