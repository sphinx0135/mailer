from __future__ import annotations

import imaplib
import re
from dataclasses import dataclass
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from typing import Iterable, Optional, Sequence

from ..core.contracts import ApplyActionRequest, ApplyActionResult, MailProvider, MessageSummaryPage, ProviderCapabilities, TargetFilter
from ..core.models import IntendedAction, NormalizedMessage


def _decode(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _addr_parts(raw: str) -> tuple[Optional[str], Optional[str]]:
    raw = _decode(raw)
    m = re.search(r"(?:(?P<name>.*?))?\s*<(?P<addr>[^>]+)>", raw)
    if m:
        name = (m.group("name") or "").strip().strip('"') or None
        return m.group("addr").strip(), name
    raw = raw.strip()
    return (raw or None), None


def _bool_flag(flags: list[bytes], name: bytes) -> bool:
    n = name.lower()
    return any(n == f.lower() or n in f.lower() for f in flags)


@dataclass
class IMAPConfig:
    host: str
    port: int = 993
    security: str = "ssl"
    username: str = ""
    password: str = ""
    inbox_folder: str = "INBOX"
    archive_folder: str = "Archive"
    account_id: str = "default"


class IMAPProvider(MailProvider):
    provider_name = "imap"

    def __init__(self, config: IMAPConfig, connection_factory=None):
        self.config = config
        self.conn: Optional[imaplib.IMAP4] = None
        self.capabilities: set[str] = set()
        self.uidvalidity: Optional[int] = None
        self.selected_folder: Optional[str] = None
        self._connection_factory = connection_factory

    def _require_conn(self) -> imaplib.IMAP4:
        if self.conn is None:
            raise RuntimeError("IMAP not connected. Call authenticate() first.")
        return self.conn

    def authenticate(self) -> None:
        if self._connection_factory is not None:
            conn = self._connection_factory(self.config)
        elif self.config.security == "ssl":
            conn = imaplib.IMAP4_SSL(self.config.host, self.config.port)
        else:
            conn = imaplib.IMAP4(self.config.host, self.config.port)
            if self.config.security == "starttls":
                conn.starttls()
        typ, _ = conn.login(self.config.username, self.config.password)
        if typ != "OK":
            raise RuntimeError("IMAP login failed")
        self.conn = conn
        self._refresh_capabilities()
        self._select(self.config.inbox_folder)

    def _refresh_capabilities(self) -> None:
        conn = self._require_conn()
        typ, data = conn.capability()
        caps: set[str] = set()
        if typ == "OK" and data:
            for chunk in data:
                if isinstance(chunk, bytes):
                    caps.update(part.upper() for part in chunk.decode(errors="ignore").split())
        self.capabilities = caps

    def _select(self, folder: str, readonly: bool = True) -> None:
        conn = self._require_conn()
        # readonly=True preserves read/unread state by avoiding implicit flag changes.
        typ, data = conn.select(f'"{folder}"', readonly=readonly)
        if typ != "OK":
            raise RuntimeError(f"Could not select folder: {folder}")
        self.selected_folder = folder
        self.uidvalidity = self._parse_uidvalidity(data)

    def _parse_uidvalidity(self, select_data) -> Optional[int]:
        conn = self._require_conn()
        # imaplib may expose UIDVALIDITY via response(); also parse select_data defensively.
        try:
            typ, resp = conn.response("UIDVALIDITY")
            if typ == "OK" and resp and resp[0]:
                return int(resp[0])
        except Exception:
            pass
        for item in select_data or []:
            if isinstance(item, bytes):
                m = re.search(br"UIDVALIDITY\s+(\d+)", item, re.IGNORECASE)
                if m:
                    return int(m.group(1))
        return None

    def list_targets(self, target: TargetFilter, page_token: Optional[str] = None) -> MessageSummaryPage:
        conn = self._require_conn()
        if self.selected_folder != target.mailbox:
            self._select(target.mailbox, readonly=True)
        criteria = "UNSEEN" if target.unread_only else "ALL"
        typ, data = conn.uid("SEARCH", None, criteria)
        if typ != "OK":
            raise RuntimeError("IMAP search failed")
        ids = (data[0] or b"").decode(errors="ignore").split() if data and data[0] else []
        start = int(page_token or "0")
        max_n = target.max_messages or len(ids)
        page = ids[start : start + max_n]
        next_token = str(start + len(page)) if (start + len(page)) < len(ids) and not target.max_messages else None
        # if max_messages is used, we intentionally return one page for the run cap
        return MessageSummaryPage(message_ids=page, next_page_token=next_token)

    def fetch_summaries(self, message_ids: Sequence[str]) -> list[NormalizedMessage]:
        conn = self._require_conn()
        if not message_ids:
            return []
        if self.selected_folder is None:
            self._select(self.config.inbox_folder, readonly=True)
        uid_set = ",".join(message_ids)
        # BODY.PEEK[...] ensures read/unread is not modified.
        typ, data = conn.uid("FETCH", uid_set, "(UID FLAGS BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID LIST-UNSUBSCRIBE LIST-ID)])")
        if typ != "OK":
            raise RuntimeError("IMAP fetch failed")
        out: list[NormalizedMessage] = []
        for item in data or []:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            meta = item[0].decode(errors="ignore") if isinstance(item[0], bytes) else str(item[0])
            raw = item[1] if isinstance(item[1], (bytes, bytearray)) else b""
            uid_m = re.search(r"UID\s+(\d+)", meta)
            uid = uid_m.group(1) if uid_m else ""
            flags = [f.encode() if isinstance(f, str) else f for f in re.findall(r"\\[^\s)]+", meta)]
            msg: Message = message_from_bytes(raw)
            sender_addr, sender_name = _addr_parts(msg.get("From", ""))
            out.append(
                NormalizedMessage(
                    provider=self.provider_name,
                    account_id=self.config.account_id,
                    message_id=uid,
                    thread_id=None,
                    sender_address=sender_addr,
                    sender_name=sender_name,
                    subject=_decode(msg.get("Subject")),
                    date=_decode(msg.get("Date")),
                    unsubscribe=_decode(msg.get("List-Unsubscribe")) or None,
                    list_id=_decode(msg.get("List-Id")) or None,
                    preview=None,
                    unread=not _bool_flag(flags, b"\\Seen"),
                    starred=_bool_flag(flags, b"\\Flagged"),
                    important=None,
                    folder=self.selected_folder,
                    uidvalidity=self.uidvalidity,
                    headers={
                        "Message-ID": _decode(msg.get("Message-ID")),
                        "List-Unsubscribe": _decode(msg.get("List-Unsubscribe")),
                        "List-Id": _decode(msg.get("List-Id")),
                    },
                )
            )
        return out

    def ensure_tag_destinations(self, categories: Iterable[str]) -> dict[str, str]:
        # Phase 3 baseline: folder fallback support; keyword support detected later.
        conn = self._require_conn()
        mapping: dict[str, str] = {}
        for cat in categories:
            folder = f"AI/{cat}"
            # CREATE is idempotent enough for our use; ignore "already exists" errors.
            conn.create(f'"{folder}"')
            mapping[cat] = folder
        return mapping

    def _resolve_uid_by_message_id(self, folder: str, message_id_header: str) -> tuple[Optional[str], Optional[int]]:
        conn = self._require_conn()
        if not message_id_header:
            return None, self.uidvalidity
        if self.selected_folder != folder:
            self._select(folder, readonly=True)
        # PEEK-only header fetch; do not mark messages as seen.
        typ, data = conn.uid("SEARCH", None, "HEADER", "Message-ID", message_id_header)
        if typ != "OK" or not data or not data[0]:
            return None, self.uidvalidity
        ids = (data[0] or b"").decode(errors="ignore").split()
        if not ids:
            return None, self.uidvalidity
        # If duplicates exist, refuse to guess.
        if len(ids) > 1:
            return None, self.uidvalidity
        return ids[0], self.uidvalidity

    def _fetch_message_id_for_uid(self, folder: str, uid: str) -> Optional[str]:
        conn = self._require_conn()
        if not uid:
            return None
        if self.selected_folder != folder:
            self._select(folder, readonly=True)
        typ, data = conn.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
        if typ != "OK" or not data:
            return None
        for item in data:
            if not isinstance(item, tuple) or len(item) < 2:
                continue
            raw = item[1] if isinstance(item[1], (bytes, bytearray)) else b""
            msg = message_from_bytes(raw)
            val = _decode(msg.get("Message-ID"))
            return val or None
        return None

    def apply_action(self, request: ApplyActionRequest) -> ApplyActionResult:
        conn = self._require_conn()
        msg = request.message
        folder = msg.folder or self.config.inbox_folder
        if self.selected_folder != folder:
            self._select(folder, readonly=False)
        before_location = f"{folder}:{msg.message_id}"
        before_tags: list[str] = []
        from ..core.safety import is_move_protected
        if request.intended_action in {IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE} and is_move_protected(msg, category=request.category):
            return ApplyActionResult(
                message_id=msg.message_id,
                ok=True,
                before_location=before_location,
                after_location=before_location,
                before_tags=before_tags,
                after_tags=before_tags,
                skipped=True,
                reason="refused: protected",
                details={"intended_action": request.intended_action.value, "refused": "protected"},
            )
        if request.intended_action == IntendedAction.TRASH:
            return ApplyActionResult(message_id=msg.message_id, ok=False, before_location=before_location, after_location=before_location, error="Trash action is not supported on IMAP; use archive or tag")
        if request.intended_action == IntendedAction.NOOP:
            return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=before_location, after_location=before_location, before_tags=before_tags, after_tags=before_tags)
        if request.intended_action != IntendedAction.TAG_AND_ARCHIVE or not request.destination_folder:
            return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=before_location, after_location=before_location, before_tags=before_tags, after_tags=before_tags)

        dest = request.destination_folder
        moved = False
        if "MOVE" in self.capabilities:
            typ, _ = conn.uid("MOVE", msg.message_id, f'"{dest}"')
            moved = typ == "OK"
        if not moved:
            typ, _ = conn.uid("COPY", msg.message_id, f'"{dest}"')
            if typ != "OK":
                return ApplyActionResult(message_id=msg.message_id, ok=False, before_location=before_location, after_location=before_location, error="IMAP COPY failed")
            typ, _ = conn.uid("STORE", msg.message_id, "+FLAGS.SILENT", r"(\Deleted)")
            if typ != "OK":
                return ApplyActionResult(message_id=msg.message_id, ok=False, before_location=before_location, after_location=before_location, error="IMAP delete-flag failed")
            if "UIDPLUS" in self.capabilities:
                conn.uid("EXPUNGE", msg.message_id)
            else:
                conn.expunge()

        # Capture Message-ID before move so undo can locate destination UID safely.
        msgid_header = (msg.headers or {}).get("Message-ID") or ""
        if not msgid_header:
            msgid_header = self._fetch_message_id_for_uid(folder, msg.message_id) or ""
        new_uid, dest_uidvalidity = self._resolve_uid_by_message_id(dest, msgid_header)
        after_location = f"{dest}:{new_uid}" if new_uid else f"{dest}:unknown"
        details = {
            "source_uid": msg.message_id,
            "source_folder": folder,
            "source_uidvalidity": msg.uidvalidity,
            "dest_folder": dest,
            "dest_uid": new_uid,
            "dest_uidvalidity": dest_uidvalidity,
            "message_id_header": msgid_header,
            "undo_confidence": "message_id" if (new_uid and msgid_header) else "weak",
        }
        # Move already happened; record success but keep warning in details.
        if not new_uid:
            details["warning"] = "Applied move but could not resolve destination UID; undo may be unavailable"
            details["undo_available"] = False
        else:
            details["undo_available"] = True
        return ApplyActionResult(message_id=msg.message_id, ok=True, before_location=before_location, after_location=after_location, before_tags=before_tags, after_tags=before_tags, details=details)

    def reverse_action(self, action_log_entry: dict) -> ApplyActionResult:
        conn = self._require_conn()
        message_id = str(action_log_entry.get("message_id") or "")
        before_location = action_log_entry.get("before_location") or ""
        after_location = action_log_entry.get("after_location") or ""
        details = action_log_entry.get("details_json")
        if isinstance(details, str):
            try:
                import json as _json
                details = _json.loads(details)
            except Exception:
                details = {}
        if not isinstance(details, dict):
            details = {}

        before_folder = before_location.split(":", 1)[0] if ":" in before_location else (details.get("source_folder") or self.config.inbox_folder)
        after_folder = after_location.split(":", 1)[0] if ":" in after_location else (details.get("dest_folder") or None)
        if not after_folder or not message_id:
            return ApplyActionResult(message_id=message_id, ok=False, error="Missing undo location metadata", details={"before_location": before_location, "after_location": after_location})

        after_uid = after_location.split(":", 1)[1] if ":" in after_location else ""
        if not after_uid or after_uid == "unknown":
            after_uid = str(details.get("dest_uid") or "")
        msgid_header = str(details.get("message_id_header") or "")
        if (not after_uid or after_uid == "unknown") and msgid_header:
            resolved_uid, resolved_uv = self._resolve_uid_by_message_id(after_folder, msgid_header)
            after_uid = resolved_uid or ""
            if resolved_uv is not None:
                details["dest_uidvalidity"] = resolved_uv
        if not after_uid or after_uid == "unknown":
            return ApplyActionResult(message_id=message_id, ok=False, before_location=after_location or None, after_location=before_location or None, error="Cannot undo IMAP move: resulting UID unknown", details={"dest_folder": after_folder, "message_id_header": msgid_header, "hint": "Open mailbox and locate by Message-ID manually; no safe UID to undo."})

        # Always select target folder in read-write mode before mutation.
        self._select(after_folder, readonly=False)

        # Extra safety: if we have both UID and Message-ID, verify the target message matches.
        if msgid_header and after_uid:
            actual = self._fetch_message_id_for_uid(after_folder, after_uid)
            if actual and actual != msgid_header:
                return ApplyActionResult(
                    message_id=message_id,
                    ok=False,
                    before_location=after_location,
                    after_location=after_location,
                    error="Cannot undo IMAP move: UID does not match recorded Message-ID",
                    details={"dest_folder": after_folder, "dest_uid": after_uid, "expected_message_id": msgid_header, "actual_message_id": actual},
                )

        # If we know UIDVALIDITY, refuse when it doesn't match (safety).
        expected_uidvalidity = details.get("dest_uidvalidity")
        if expected_uidvalidity is not None and self.uidvalidity is not None and str(expected_uidvalidity) != str(self.uidvalidity):
            return ApplyActionResult(message_id=message_id, ok=False, error="Cannot undo IMAP move: UIDVALIDITY changed")

        if "MOVE" in self.capabilities:
            typ, _ = conn.uid("MOVE", after_uid, f'"{before_folder}"')
            ok = typ == "OK"
        else:
            typ, _ = conn.uid("COPY", after_uid, f'"{before_folder}"')
            if typ != "OK":
                return ApplyActionResult(message_id=message_id, ok=False, before_location=after_location, after_location=after_location, error="IMAP COPY failed during undo")
            typ, _ = conn.uid("STORE", after_uid, "+FLAGS.SILENT", r"(\Deleted)")
            ok = typ == "OK"
            if ok:
                if "UIDPLUS" in self.capabilities:
                    conn.uid("EXPUNGE", after_uid)
                else:
                    conn.expunge()
        if not ok:
            return ApplyActionResult(message_id=message_id, ok=False, before_location=after_location, after_location=after_location, error="IMAP undo move failed")
        return ApplyActionResult(message_id=message_id, ok=True, before_location=f"{after_folder}:{after_uid}", after_location=f"{before_folder}:unknown", details={"undo_from_uid": after_uid})

    def declare_capabilities(self) -> ProviderCapabilities:
        caps = {c.upper() for c in self.capabilities}
        return ProviderCapabilities(
            provider=self.provider_name,
            supports_multiple_tags=False,
            supports_tag_without_move="PERMANENTFLAGS" in caps,  # refined in later phase
            supports_archive_semantics=True,
            supports_server_preview=False,
            supports_importance_flag=False,
            supports_batch_mutation=True,
            has_stable_message_ids=False,  # UID scoped by UIDVALIDITY
            tagging_mode="folders",
            notes=["IMAP baseline adapter (Phase 3 scaffold)"]
        )

    def close(self) -> None:
        if self.conn is None:
            return
        try:
            self.conn.logout()
        finally:
            self.conn = None
