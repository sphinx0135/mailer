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
from .retry import retry_call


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
            if self.config.client_id and self.config.token_cache_file:
                self.client = build_graph_api_client(self.config)
            else:
                raise GraphProviderError("Graph client not configured. Set provider.graph_client_id and provider.graph_token_file (BYO OAuth), or inject a client for tests.")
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
        from ..core.safety import is_move_protected
        if request.intended_action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE} and is_move_protected(msg, category=request.category):
            return ApplyActionResult(
                message_id=msg.message_id,
                ok=True,
                before_location=before_loc,
                after_location=before_loc,
                before_tags=[x for x in ((msg.headers or {}).get("X-Graph-Categories", "").split(",")) if x],
                after_tags=categories,
                skipped=True,
                reason="refused: protected",
                details={"intended_action": request.intended_action.value, "refused": "protected"},
            )
        if request.intended_action == IntendedAction.TRASH:
            return ApplyActionResult(message_id=msg.message_id, ok=False, before_location=before_loc, after_location=before_loc, error="Trash action is not supported on Graph yet; use archive or tag")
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
            notes=["Microsoft Graph adapter (Phase 7). OAuth BYO client wiring supported; batching/throttling hardening pending."],
        )


class _MsalGraphClient:
    def __init__(self, config: GraphConfig, *, session=None, token: str, max_retries: int = 3):
        self.config = config
        self.session = session
        self.token = token
        self.base = "https://graph.microsoft.com/v1.0"
        self.max_retries = max_retries

    def authenticate(self) -> None:
        return None

    def _headers(self):
        return {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"}

    def _is_retryable(self, e: Exception) -> bool:
        resp = getattr(e, 'response', None)
        status = getattr(resp, 'status_code', None)
        return status in {429, 500, 502, 503, 504}

    def _request(self, method: str, url: str, **kwargs):
        import requests
        sess = self.session or requests.Session()
        def _do():
            resp = sess.request(method, url, headers=self._headers(), timeout=30, **kwargs)
            if resp.status_code >= 400:
                # Attach response for retry logic
                err = requests.HTTPError(f"Graph HTTP {resp.status_code}", response=resp)
                raise err
            return resp
        resp = retry_call(_do, max_retries=self.max_retries, base_seconds=1.0, max_seconds=30.0, is_retryable=self._is_retryable)
        return resp.json() if resp.content else {"ok": True}

    def list_messages(self, *, user_id: str, folder: str, unread_only: bool, top: int | None, page_token: str | None):
        if page_token:
            return self._request('GET', page_token)
        params = {"": top or 50, "": "id,conversationId,subject,receivedDateTime,isRead,importance,bodyPreview,categories,from"}
        if unread_only:
            params[""] = "isRead eq false"
        url = f"{self.base}/users/{user_id}/mailFolders/{folder}/messages" if user_id != "me" else f"{self.base}/me/mailFolders/{folder}/messages"
        return self._request('GET', url, params=params)

    def get_message(self, *, user_id: str, message_id: str):
        url = f"{self.base}/users/{user_id}/messages/{message_id}" if user_id != "me" else f"{self.base}/me/messages/{message_id}"
        return self._request('GET', url)

    def update_message_categories(self, *, user_id: str, message_id: str, categories: list[str]):
        url = f"{self.base}/users/{user_id}/messages/{message_id}" if user_id != "me" else f"{self.base}/me/messages/{message_id}"
        return self._request('PATCH', url, json={"categories": categories})

    def move_message(self, *, user_id: str, message_id: str, destination_folder: str):
        url = f"{self.base}/users/{user_id}/messages/{message_id}/move" if user_id != "me" else f"{self.base}/me/messages/{message_id}/move"
        return self._request('POST', url, json={"destinationId": destination_folder})


def build_graph_api_client(config: GraphConfig):
    """Build Graph client using MSAL device-code flow (BYO app registration)."""
    try:
        import msal
        import requests  # noqa: F401
    except Exception as e:  # pragma: no cover
        raise GraphProviderError("Graph dependencies missing. Install extras: pip install msal requests") from e
    from pathlib import Path
    import json

    cache = msal.SerializableTokenCache()
    cache_path = Path(config.token_cache_file) if config.token_cache_file else None
    if cache_path and cache_path.exists():
        cache.deserialize(cache_path.read_text(encoding="utf-8"))
    app = msal.PublicClientApplication(config.client_id, authority=f"https://login.microsoftonline.com/{config.tenant_id}", token_cache=cache)
    scopes = list(config.scopes)
    result = None
    accts = app.get_accounts()
    if accts:
        result = app.acquire_token_silent(scopes, account=accts[0])
    if not result:
        flow = app.initiate_device_flow(scopes=scopes)
        if "message" not in flow:
            raise GraphProviderError(f"Failed to start device flow: {flow}")
        print(flow["message"])
        result = app.acquire_token_by_device_flow(flow)
    if not result or "access_token" not in result:
        raise GraphProviderError(f"Graph auth failed: {result}")
    if cache_path and cache.has_state_changed():
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(cache.serialize(), encoding="utf-8")
    return _MsalGraphClient(config, token=result["access_token"])
