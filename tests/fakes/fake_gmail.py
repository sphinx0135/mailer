from __future__ import annotations


class FakeGmailClient:
    def __init__(self):
        self.labels = [{"id": "INBOX", "name": "INBOX"}, {"id": "UNREAD", "name": "UNREAD"}]
        self.messages = {
            "m1": {
                "id": "m1",
                "threadId": "t1",
                "snippet": "Hi there",
                "labelIds": ["INBOX", "UNREAD"],
                "payload": {"headers": [
                    {"name": "From", "value": "Alice <alice@example.com>"},
                    {"name": "Subject", "value": "Hello"},
                    {"name": "Date", "value": "Fri, 1 Jan 2026 00:00:00 +0000"},
                    {"name": "Message-ID", "value": "<m1@example.com>"},
                ]},
            }
        }
        self.modified = []
        self.batch_calls = []
        self.trashed = []
        self.untrashed = []
        self.deleted = []
        self.list_calls = []

    def list_messages(self, **kwargs):
        self.list_calls.append(kwargs)
        q = kwargs.get("q") or ""
        if "in:trash" in q:
            return {"messages": [{"id": mid} for mid in self.messages if mid != "m1" or "TRASH" in self.messages[mid]["labelIds"]]}
        return {"messages": [{"id": "m1"}]}

    def get_message_metadata(self, **kwargs):
        return self.messages[kwargs["message_id"]]

    def list_labels(self, **kwargs):
        return {"labels": list(self.labels)}

    def create_label(self, **kwargs):
        name = kwargs["name"]
        lid = f"LBL_{len(self.labels)+1}"
        self.labels.append({"id": lid, "name": name})
        return {"id": lid, "name": name}

    def modify_message_labels(self, **kwargs):
        self.modified.append(kwargs)
        msg = self.messages[kwargs["message_id"]]
        labels = set(msg.get("labelIds", []))
        for x in kwargs.get("remove_label_ids", []) or []:
            labels.discard(x)
        for x in kwargs.get("add_label_ids", []) or []:
            labels.add(x)
        msg["labelIds"] = sorted(labels)
        return {"id": kwargs["message_id"], "labelIds": msg["labelIds"]}

    def batch_modify_messages(self, **kwargs):
        self.batch_calls.append(kwargs)
        for mid in kwargs.get("message_ids", []) or []:
            self.modify_message_labels(user_id=kwargs.get("user_id"), message_id=mid, add_label_ids=kwargs.get("add_label_ids", []), remove_label_ids=kwargs.get("remove_label_ids", []))
        return {"ok": True}

    def trash_message(self, **kwargs):
        self.trashed.append(kwargs)
        self.messages[kwargs["message_id"]]["labelIds"] = ["TRASH"]
        return {"id": kwargs["message_id"], "labelIds": ["TRASH"]}

    def untrash_message(self, **kwargs):
        self.untrashed.append(kwargs)
        self.messages[kwargs["message_id"]]["labelIds"] = ["INBOX", "UNREAD"]
        return {"id": kwargs["message_id"], "labelIds": ["INBOX", "UNREAD"]}

    def delete_message_permanently(self, **kwargs):
        self.deleted.append(kwargs)
        self.messages.pop(kwargs["message_id"], None)
        return {"ok": True}


class FlakyGmailClient(FakeGmailClient):
    def __init__(self):
        super().__init__()
        self.failures = 1

    def modify_message_labels(self, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise TimeoutError('rate limit')
        return super().modify_message_labels(**kwargs)


class FakeTrashClient:
    def __init__(self):
        self.deleted = []

    def list_messages(self, **kwargs):
        return {"messages": [{"id": "m1"}]}

    def delete_message_permanently(self, **kwargs):
        self.deleted.append(kwargs)
        return {"ok": True}
