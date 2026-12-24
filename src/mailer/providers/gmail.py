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
from ..core.safety import is_move_protected
from .retry import retry_call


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
    scopes: tuple[str, ...] = ("https://mail.google.com/",)


class GmailProvider:
    """Gmail adapter skeleton (Phase 7).

    Design notes:
    - Uses injected client for tests; real Google API client wiring is added later.
    - Requests full https://mail.google.com/ scope to support confirmed permanent Trash cleaning.
    - Archive means remove INBOX label; never remove UNREAD.
    """

    provider_name = "gmail"

    def __init__(self, config: GmailConfig, *, client: Any | None = None):
        self.config = config
        self.client = client
        self.label_name_to_id: dict[str, str] = {}

    def authenticate(self) -> None:
        if self.client is None:
            # Lazy real-client wiring (optional deps). Tests inject fake client.
            if self.config.credentials_file and self.config.token_file:
                self.client = build_gmail_api_client(self.config)
            else:
                raise GmailProviderError(
                    "Gmail OAuth client not configured. Set provider.gmail_credentials_file and provider.gmail_token_file (BYO OAuth), or inject a client for tests."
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

    def _plan_label_change(self, request: ApplyActionRequest) -> tuple[list[str], list[str], list[str], list[str], str | None, str | None]:
        msg = request.message
        add_ids: list[str] = []
        remove_ids: list[str] = []
        label_name = f"AI/{request.category}" if request.category else None
        if request.intended_action in {IntendedAction.TAG_ONLY, IntendedAction.TAG_AND_ARCHIVE} and label_name:
            mapping = self.ensure_tag_destinations([request.category])
            add_ids.append(mapping[request.category])
        if request.intended_action == IntendedAction.TAG_AND_ARCHIVE:
            remove_ids.append("INBOX")
        # Never remove UNREAD.
        remove_ids = [x for x in remove_ids if x != "UNREAD"]
        raw = (msg.headers or {}).get("X-Gmail-Label-Ids", "")
        before = [x for x in raw.split(",") if x] or ([] if not msg.unread else ["UNREAD"])
        after = sorted(set(before).union(add_ids).difference(remove_ids))
        after_loc = ("ARCHIVE" if "INBOX" in remove_ids else msg.folder)
        return add_ids, remove_ids, before, after, after_loc, label_name

    def apply_action(self, request: ApplyActionRequest) -> ApplyActionResult:
        return self.apply_actions([request])[0]

    def apply_actions(self, requests: Sequence[ApplyActionRequest]) -> list[ApplyActionResult]:
        client = self._require_client()
        # Build plans and batch by identical label mutation to reduce quota usage.
        planned = []
        for req in requests:
            if req.intended_action == IntendedAction.TRASH:
                planned.append({'req': req, 'trash': True})
                continue
            add_ids, remove_ids, before, after, after_loc, label_name = self._plan_label_change(req)
            planned.append({
                'req': req, 'trash': False, 'add': add_ids, 'remove': remove_ids, 'before': before, 'after': after,
                'after_loc': after_loc, 'label_name': label_name,
            })
        results: list[ApplyActionResult | None] = [None] * len(planned)
        groups: dict[tuple[tuple[str,...], tuple[str,...]], list[int]] = {}
        for i, p in enumerate(planned):
            msg = p['req'].message
            if p.get('trash'):
                # Soft-delete to Gmail Trash, never permanent delete; skip protected flags/categories.
                category = p['req'].category
                if is_move_protected(msg, category=category):
                    results[i] = ApplyActionResult(
                        message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder,
                        before_tags=[], after_tags=[], skipped=True, reason="refused: protected",
                        details={"intended_action": IntendedAction.TRASH.value, "refused": "protected"},
                    )
                    continue
                try:
                    client.trash_message(user_id=self.config.user_id, message_id=msg.message_id)
                    results[i] = ApplyActionResult(
                        message_id=msg.message_id, ok=True, before_location=msg.folder, after_location="TRASH",
                        before_tags=[], after_tags=[],
                        details={"intended_action": IntendedAction.TRASH.value, "trashed": True},
                    )
                except Exception as e:
                    results[i] = ApplyActionResult(message_id=msg.message_id, ok=False, before_location=msg.folder, after_location=msg.folder, error=f"{type(e).__name__}: {e}")
                continue
            if p['req'].intended_action in {IntendedAction.TAG_AND_ARCHIVE, IntendedAction.TRASH} and is_move_protected(msg, category=p['req'].category):
                results[i] = ApplyActionResult(
                    message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder,
                    before_tags=p.get('before', []), after_tags=p.get('before', []), skipped=True, reason="refused: protected",
                    details={"intended_action": p['req'].intended_action.value, "refused": "protected"},
                )
                continue
            key = (tuple(sorted(p['add'])), tuple(sorted(p['remove'])))
            if not p['add'] and not p['remove']:
                results[i] = ApplyActionResult(message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=msg.folder, before_tags=p['before'], after_tags=p['after'])
                continue
            groups.setdefault(key, []).append(i)

        for (add_t, rem_t), idxs in groups.items():
            add_ids = list(add_t)
            remove_ids = list(rem_t)
            ids = [planned[i]['req'].message.message_id for i in idxs]
            try:
                if len(ids) == 1 or not hasattr(client, 'batch_modify_messages'):
                    for i in idxs:
                        msg = planned[i]['req'].message
                        client.modify_message_labels(user_id=self.config.user_id, message_id=msg.message_id, add_label_ids=add_ids, remove_label_ids=remove_ids)
                        results[i] = ApplyActionResult(
                            message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=planned[i]['after_loc'],
                            before_tags=planned[i]['before'], after_tags=planned[i]['after'],
                            details={"added_label_ids": add_ids, "removed_label_ids": remove_ids, "label_name": planned[i]['label_name'], "batched": len(ids) > 1},
                        )
                else:
                    client.batch_modify_messages(user_id=self.config.user_id, message_ids=ids, add_label_ids=add_ids, remove_label_ids=remove_ids)
                    for i in idxs:
                        msg = planned[i]['req'].message
                        results[i] = ApplyActionResult(
                            message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=planned[i]['after_loc'],
                            before_tags=planned[i]['before'], after_tags=planned[i]['after'],
                            details={"added_label_ids": add_ids, "removed_label_ids": remove_ids, "label_name": planned[i]['label_name'], "batched": True, "batch_size": len(ids)},
                        )
            except Exception as e:
                # Fallback: try individually so one bad id doesn't hide others; preserve per-message errors.
                for i in idxs:
                    msg = planned[i]['req'].message
                    try:
                        client.modify_message_labels(user_id=self.config.user_id, message_id=msg.message_id, add_label_ids=add_ids, remove_label_ids=remove_ids)
                        results[i] = ApplyActionResult(
                            message_id=msg.message_id, ok=True, before_location=msg.folder, after_location=planned[i]['after_loc'],
                            before_tags=planned[i]['before'], after_tags=planned[i]['after'],
                            details={"added_label_ids": add_ids, "removed_label_ids": remove_ids, "label_name": planned[i]['label_name'], "batched_fallback": True, "batch_error": f"{type(e).__name__}: {e}"},
                        )
                    except Exception as ie:
                        results[i] = ApplyActionResult(message_id=msg.message_id, ok=False, before_location=msg.folder, after_location=msg.folder, before_tags=planned[i]['before'], after_tags=planned[i]['before'], error=f"{type(ie).__name__}: {ie}")
        # type narrowing
        return [r for r in results if r is not None]

    def reverse_action(self, action_log_entry: dict) -> ApplyActionResult:
        client = self._require_client()
        msg_id = str(action_log_entry.get("message_id") or "")
        details = action_log_entry.get("details") if isinstance(action_log_entry.get("details"), dict) else {}
        if details.get("trashed"):
            try:
                client.untrash_message(user_id=self.config.user_id, message_id=msg_id)
            except Exception as e:
                return ApplyActionResult(message_id=msg_id, ok=False, error=f"{type(e).__name__}: {e}")
            return ApplyActionResult(
                message_id=msg_id, ok=True, before_location="TRASH", after_location=action_log_entry.get("before_location"),
                before_tags=[], after_tags=[], details={"untrashed": True},
            )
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

    def list_trash_ids(
        self,
        *,
        older_than_days: Optional[int] = None,
        sender: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> list[str]:
        client = self._require_client()
        q = "in:trash"
        if older_than_days is not None:
            q += f" older_than:{older_than_days}d"
        if sender:
            q += f" from:{sender}"
        resp = client.list_messages(user_id=self.config.user_id, q=q, max_results=limit)
        return [m["id"] for m in resp.get("messages", []) if isinstance(m, dict) and m.get("id")]

    def empty_trash(
        self,
        *,
        older_than_days: Optional[int] = None,
        sender: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> dict[str, object]:
        client = self._require_client()
        ids = self.list_trash_ids(older_than_days=older_than_days, sender=sender, limit=limit)
        deleted: list[str] = []
        errors: list[dict[str, str]] = []
        for mid in ids:
            try:
                client.delete_message_permanently(user_id=self.config.user_id, message_id=mid)
                deleted.append(mid)
            except Exception as e:
                errors.append({"message_id": mid, "error": f"{type(e).__name__}: {e}"})
        return {"ok": not errors, "deleted": len(deleted), "errors": errors}

    def declare_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            provider=self.provider_name,
            supports_multiple_tags=True,
            supports_tag_without_move=True,
            supports_archive_semantics=True,
            supports_server_preview=True,
            supports_importance_flag=True,
            supports_batch_mutation=True,
            supports_trash=True,
            supports_permanent_delete=True,
            has_stable_message_ids=True,
            tagging_mode="native_tags",
            notes=["Gmail adapter: batchModify for label deltas, trash/untrash (soft delete), confirmed empty_trash (permanent)."],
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


class _GoogleApiGmailClient:
    """Thin wrapper around googleapiclient for testable injection boundary."""

    def __init__(self, service, *, max_retries: int = 3):
        self.service = service
        self.max_retries = max_retries

    def authenticate(self) -> None:
        # Service is already built with credentials.
        return None

    def _is_retryable(self, e: Exception) -> bool:
        status = getattr(getattr(e, 'resp', None), 'status', None)
        if status in {429, 500, 502, 503, 504}:
            return True
        # Some googleapiclient errors expose status via .status_code or args payloads; be conservative.
        status2 = getattr(e, 'status_code', None)
        if status2 in {429, 500, 502, 503, 504}:
            return True
        name = type(e).__name__.lower()
        text = str(e).lower()
        return 'ratelimit' in name or 'timeout' in name or 'transport' in name or 'temporarily unavailable' in text

    def _exec(self, req):
        def _do():
            try:
                return req.execute()
            except Exception as e:
                status = getattr(getattr(e, 'resp', None), 'status', None) or getattr(e, 'status_code', None)
                if status == 401:
                    # One refresh attempt for expired/revoked-in-memory creds; caller owns token persistence.
                    try:
                        creds = getattr(self.service, '_http', None)
                        credentials = getattr(self.service, '_credentials', None) or getattr(creds, 'credentials', None)
                        if credentials and getattr(credentials, 'expired', False) and getattr(credentials, 'refresh_token', None):
                            from google.auth.transport.requests import Request
                            credentials.refresh(Request())
                    except Exception:
                        pass
                raise
        return retry_call(_do, max_retries=self.max_retries, base_seconds=1.0, max_seconds=30.0, is_retryable=self._is_retryable)

    def list_messages(self, *, user_id: str, q: str, page_token: str | None, max_results: int | None):
        req = self.service.users().messages().list(userId=user_id, q=q, pageToken=page_token, maxResults=max_results or 100)
        return self._exec(req)

    def get_message_metadata(self, *, user_id: str, message_id: str):
        req = self.service.users().messages().get(
            userId=user_id,
            id=message_id,
            format="metadata",
            metadataHeaders=["From", "Subject", "Date", "Message-ID", "List-Unsubscribe", "List-Id"],
        )
        return self._exec(req)

    def list_labels(self, *, user_id: str):
        return self._exec(self.service.users().labels().list(userId=user_id))

    def create_label(self, *, user_id: str, name: str):
        body = {"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}
        return self._exec(self.service.users().labels().create(userId=user_id, body=body))

    def modify_message_labels(self, *, user_id: str, message_id: str, add_label_ids: list[str], remove_label_ids: list[str]):
        body = {"addLabelIds": add_label_ids, "removeLabelIds": remove_label_ids}
        return self._exec(self.service.users().messages().modify(userId=user_id, id=message_id, body=body))

    def batch_modify_messages(self, *, user_id: str, message_ids: list[str], add_label_ids: list[str], remove_label_ids: list[str]):
        # Gmail allows up to 1000 ids per batchModify.
        for i in range(0, len(message_ids), 1000):
            chunk = message_ids[i:i+1000]
            body = {"ids": chunk, "addLabelIds": add_label_ids, "removeLabelIds": remove_label_ids}
            self._exec(self.service.users().messages().batchModify(userId=user_id, body=body))
        return {"ok": True}

    def trash_message(self, *, user_id: str, message_id: str):
        return self._exec(self.service.users().messages().trash(userId=user_id, id=message_id))

    def untrash_message(self, *, user_id: str, message_id: str):
        return self._exec(self.service.users().messages().untrash(userId=user_id, id=message_id))

    def delete_message_permanently(self, *, user_id: str, message_id: str):
        return self._exec(self.service.users().messages().delete(userId=user_id, id=message_id))


def build_gmail_api_client(config: GmailConfig):
    """Build a real Gmail API client (BYO OAuth). Requires optional google deps."""
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except Exception as e:  # pragma: no cover - depends on optional deps
        raise GmailProviderError(
            "Gmail dependencies missing. Install extras: pip install google-api-python-client google-auth-httplib2 google-auth-oauthlib"
        ) from e

    scopes = list(config.scopes)
    creds = None
    token_path = config.token_file
    cred_path = config.credentials_file
    if token_path:
        try:
            creds = Credentials.from_authorized_user_file(token_path, scopes)
        except Exception:
            creds = None
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if not cred_path:
                raise GmailProviderError("Missing gmail_credentials_file for OAuth flow")
            flow = InstalledAppFlow.from_client_secrets_file(cred_path, scopes)
            creds = flow.run_local_server(port=0)
        if token_path:
            from pathlib import Path
            p = Path(token_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(creds.to_json(), encoding="utf-8")

    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    return _GoogleApiGmailClient(service)


def verify_gmail_connection(config: GmailConfig) -> None:
    provider = GmailProvider(config)
    provider.authenticate()
    provider.list_targets(TargetFilter(unread_only=False, max_messages=1))
