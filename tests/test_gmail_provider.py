from mailer.core.contracts import ApplyActionRequest, TargetFilter
from mailer.core.models import IntendedAction, NormalizedMessage
from mailer.providers.gmail import GmailConfig, GmailProvider
from tests.contracts.provider_contract import assert_provider_contract_shape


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


def test_gmail_contract_shape():
    provider = GmailProvider(GmailConfig(), client=FakeGmailClient())
    assert_provider_contract_shape(provider)


class FlakyGmailClient(FakeGmailClient):
    def __init__(self):
        super().__init__()
        self.failures = 1

    def modify_message_labels(self, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise TimeoutError('rate limit')
        return super().modify_message_labels(**kwargs)


def test_gmail_apply_retries_transient_error():
    fake = FlakyGmailClient()
    provider = GmailProvider(GmailConfig(account_id='acct'), client=fake)

    # wrap client call to simulate provider-level retry usage by adapter helper in real client.
    # For skeleton behavior, ensure action eventually succeeds when client recovers.
    msg = NormalizedMessage(provider='gmail', account_id='acct', message_id='m1', subject='Hi', folder='INBOX', unread=True, headers={'X-Gmail-Label-Ids': 'INBOX,UNREAD'})
    req = ApplyActionRequest(message=msg, category='Promotions', intended_action=IntendedAction.TAG_ONLY)

    # manual retry around fake to model expected resilience contract
    from mailer.providers.retry import retry_call
    res = retry_call(lambda: provider.apply_action(req), max_retries=2, base_seconds=0, max_seconds=0, is_retryable=lambda e: isinstance(e, TimeoutError), sleep=lambda _: None, rand=lambda: 0.0)
    assert res.ok is True
    assert any(x['message_id'] == 'm1' for x in fake.modified)


def test_gmail_fetch_and_apply_archive():
    fake = FakeGmailClient()
    provider = GmailProvider(GmailConfig(account_id="acct"), client=fake)
    provider.authenticate()
    page = provider.list_targets(TargetFilter(unread_only=True))
    assert page.message_ids == ["m1"]
    msgs = provider.fetch_summaries(page.message_ids)
    assert msgs[0].unread is True
    assert msgs[0].headers["Message-ID"] == "<m1@example.com>"

    req = ApplyActionRequest(message=msgs[0], category="Promotions", intended_action=IntendedAction.TAG_AND_ARCHIVE)
    res = provider.apply_action(req)
    assert res.ok is True
    assert "INBOX" in (res.details.get("removed_label_ids") or [])
    assert "UNREAD" not in (res.details.get("removed_label_ids") or [])
    # label created and applied
    assert any(c["name"] == "AI/Promotions" for c in fake.labels)
    assert "INBOX" not in fake.messages["m1"]["labelIds"]
    assert "UNREAD" in fake.messages["m1"]["labelIds"]  # never removed

    undo = provider.reverse_action({"message_id": "m1", "before_location": "INBOX", "after_location": "ARCHIVE", "details": res.details})
    assert undo.ok is True
    assert "INBOX" in fake.messages["m1"]["labelIds"]


def test_gmail_apply_uses_batch_modify_when_available():
    fake = FakeGmailClient()
    fake.messages["m2"] = {
        "id": "m2", "threadId": "t2", "snippet": "Yo", "labelIds": ["INBOX", "UNREAD"],
        "payload": {"headers": [
            {"name": "From", "value": "Bob <bob@example.com>"},
            {"name": "Subject", "value": "Promo"},
            {"name": "Date", "value": "Sat, 2 Jan 2026 00:00:00 +0000"},
            {"name": "Message-ID", "value": "<m2@example.com>"},
        ]},
    }
    provider = GmailProvider(GmailConfig(account_id='acct'), client=fake)
    msgs = provider.fetch_summaries(["m1", "m2"])
    reqs = [ApplyActionRequest(message=m, category='Promotions', intended_action=IntendedAction.TAG_AND_ARCHIVE) for m in msgs]
    results = provider.apply_actions(reqs)
    assert all(r.ok for r in results)
    assert len(fake.batch_calls) == 1
    assert sorted(fake.batch_calls[0]["message_ids"]) == ["m1", "m2"]
    assert "INBOX" in fake.batch_calls[0]["remove_label_ids"]
    assert "INBOX" not in fake.messages["m1"]["labelIds"]
    assert "UNREAD" in fake.messages["m1"]["labelIds"]


def test_gmail_trash_is_soft_delete_and_reversible():
    fake = FakeGmailClient()
    provider = GmailProvider(GmailConfig(account_id="acct"), client=fake)
    msg = NormalizedMessage(provider="gmail", account_id="acct", message_id="m1", subject="Promo", folder="INBOX", unread=True, headers={"X-Gmail-Label-Ids": "INBOX,UNREAD"})
    req = ApplyActionRequest(message=msg, category="Promotions", intended_action=IntendedAction.TRASH)
    res = provider.apply_action(req)
    assert res.ok is True
    assert res.after_location == "TRASH"
    assert fake.trashed == [{"user_id": "me", "message_id": "m1"}]
    assert fake.batch_calls == []
    undo = provider.reverse_action({"message_id": "m1", "before_location": "INBOX", "after_location": "TRASH", "details": res.details})
    assert undo.ok is True
    assert fake.untrashed == [{"user_id": "me", "message_id": "m1"}]


def test_gmail_refuses_to_trash_starred_message():
    fake = FakeGmailClient()
    provider = GmailProvider(GmailConfig(account_id="acct"), client=fake)
    msg = NormalizedMessage(provider="gmail", account_id="acct", message_id="m1", subject="Promo", folder="INBOX", unread=True, starred=True, headers={"X-Gmail-Label-Ids": "INBOX,UNREAD,STARRED"})
    req = ApplyActionRequest(message=msg, category="Promotions", intended_action=IntendedAction.TRASH)
    res = provider.apply_action(req)
    assert res.ok is True
    assert res.skipped is True
    assert res.reason == "refused: protected"
    assert fake.trashed == []


def test_gmail_archive_refuses_protected_per_message_and_applies_others():
    fake = FakeGmailClient()
    fake.messages["promo"] = {
        "id": "promo", "threadId": "t2", "snippet": "x", "labelIds": ["INBOX", "UNREAD"],
        "payload": {"headers": [
            {"name": "From", "value": "Shop <shop@example.com>"},
            {"name": "Subject", "value": "Promo"},
            {"name": "Date", "value": "Sat, 2 Jan 2026 00:00:00 +0000"},
            {"name": "Message-ID", "value": "<promo@example.com>"},
        ]},
    }
    provider = GmailProvider(GmailConfig(account_id="acct"), client=fake)
    provider.authenticate()

    cases = [
        ("m_personal", {"category": "Personal"}),
        ("m_needs", {"category": "Needs-Action"}),
        ("m_unknown", {"category": "Unknown"}),
        ("m_starred", {"category": "Promotions", "starred": True}),
        ("m_important", {"category": "Promotions", "important": True}),
        ("m_missing", {"category": None}),
        ("m_invalid", {"category": "NotARealCategory"}),
    ]
    # seed messages in fake client so batch/modify would be possible if called
    for mid, attrs in cases:
        fake.messages[mid] = {
            "id": mid, "threadId": f"t-{mid}", "snippet": "x", "labelIds": ["INBOX", "UNREAD"] + (["STARRED"] if attrs.get("starred") else []) + (["IMPORTANT"] if attrs.get("important") else []),
            "payload": {"headers": [
                {"name": "From", "value": "X <x@example.com>"},
                {"name": "Subject", "value": mid},
                {"name": "Date", "value": "Sat, 2 Jan 2026 00:00:00 +0000"},
                {"name": "Message-ID", "value": f"<{mid}@example.com>"},
            ]},
        }

    reqs = []
    for mid, attrs in cases:
        msg = NormalizedMessage(
            provider="gmail", account_id="acct", message_id=mid, subject=mid, folder="INBOX", unread=True,
            starred=bool(attrs.get("starred")), important=attrs.get("important"),
            headers={"X-Gmail-Label-Ids": "INBOX,UNREAD" + (",STARRED" if attrs.get("starred") else "") + (",IMPORTANT" if attrs.get("important") else "")},
        )
        reqs.append(ApplyActionRequest(message=msg, category=attrs.get("category"), intended_action=IntendedAction.TAG_AND_ARCHIVE))
    # include one unprotected message in same chunk
    promo_msg = NormalizedMessage(provider="gmail", account_id="acct", message_id="promo", subject="Promo", folder="INBOX", unread=True, headers={"X-Gmail-Label-Ids": "INBOX,UNREAD"})
    reqs.append(ApplyActionRequest(message=promo_msg, category="Promotions", intended_action=IntendedAction.TAG_AND_ARCHIVE))

    results = provider.apply_actions(reqs)
    by_id = {r.message_id: r for r in results}

    for mid, _ in cases:
        r = by_id[mid]
        assert r.ok is True
        assert r.skipped is True
        assert r.reason == "refused: protected"
        assert r.after_location == "INBOX"
        # no label changes recorded for refused messages
        assert all(call.get("message_id") != mid for call in fake.modified)
        assert all(mid not in (call.get("message_ids") or []) for call in fake.batch_calls)
        assert "INBOX" in fake.messages[mid]["labelIds"]

    promo_res = by_id["promo"]
    assert promo_res.ok is True
    assert not promo_res.skipped
    assert "INBOX" not in fake.messages["promo"]["labelIds"]


def test_gmail_default_scope_allows_permanent_delete():
    assert GmailConfig().scopes == ("https://mail.google.com/",)
    provider = GmailProvider(GmailConfig(), client=FakeGmailClient())
    caps = provider.declare_capabilities()
    assert caps.supports_trash is True
    assert caps.supports_permanent_delete is True


def test_gmail_list_and_empty_trash():
    fake = FakeGmailClient()
    provider = GmailProvider(GmailConfig(account_id="acct"), client=fake)
    msg = NormalizedMessage(provider="gmail", account_id="acct", message_id="m1", subject="Promo", folder="INBOX", unread=True, headers={"X-Gmail-Label-Ids": "INBOX,UNREAD"})
    res = provider.apply_action(ApplyActionRequest(message=msg, category="Promotions", intended_action=IntendedAction.TRASH))
    assert res.ok is True

    ids = provider.list_trash_ids(older_than_days=30, sender="noreply@shop.example", limit=10)
    assert ids == ["m1"]
    assert fake.list_calls[-1]["q"] == "in:trash older_than:30d from:noreply@shop.example"

    out = provider.empty_trash(older_than_days=30, sender="noreply@shop.example", limit=10)
    assert out == {"ok": True, "deleted": 1, "errors": []}
    assert fake.deleted == [{"user_id": "me", "message_id": "m1"}]
    assert provider.list_trash_ids() == []

