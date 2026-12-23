from mailer.core.contracts import ApplyActionRequest, TargetFilter
from mailer.core.models import IntendedAction, NormalizedMessage
from mailer.providers.graph import GraphConfig, GraphProvider
from tests.contracts.provider_contract import assert_provider_contract_shape


class FakeGraphClient:
    def __init__(self):
        self.messages = {
            "g1": {
                "id": "g1",
                "conversationId": "c1",
                "subject": "Invoice",
                "receivedDateTime": "2026-01-01T00:00:00Z",
                "isRead": False,
                "importance": "normal",
                "bodyPreview": "Preview",
                "categories": [],
                "from": {"emailAddress": {"name": "Billing", "address": "bill@example.com"}},
            }
        }
        self.moved = []

    def list_messages(self, **kwargs):
        return {"value": [{"id": "g1"}]}

    def get_message(self, **kwargs):
        return self.messages[kwargs["message_id"]]

    def update_message_categories(self, **kwargs):
        self.messages[kwargs["message_id"]]["categories"] = list(kwargs["categories"])
        return {"ok": True}

    def move_message(self, **kwargs):
        self.moved.append(kwargs)
        self.messages[kwargs["message_id"]]["parentFolderId"] = kwargs["destination_folder"]
        return {"id": kwargs["message_id"]}


def test_graph_contract_shape():
    provider = GraphProvider(GraphConfig(), client=FakeGraphClient())
    assert_provider_contract_shape(provider)


class FlakyGraphClient(FakeGraphClient):
    def __init__(self):
        super().__init__()
        self.failures = 1

    def update_message_categories(self, **kwargs):
        if self.failures > 0:
            self.failures -= 1
            raise TimeoutError('throttled')
        return super().update_message_categories(**kwargs)


def test_graph_apply_retries_transient_error():
    fake = FlakyGraphClient()
    provider = GraphProvider(GraphConfig(account_id='acct'), client=fake)
    msg = NormalizedMessage(provider='graph', account_id='acct', message_id='g1', subject='Invoice', folder='Inbox', unread=True, headers={'X-Graph-Categories': ''})
    req = ApplyActionRequest(message=msg, category='Receipts', intended_action=IntendedAction.TAG_ONLY)
    from mailer.providers.retry import retry_call
    res = retry_call(lambda: provider.apply_action(req), max_retries=2, base_seconds=0, max_seconds=0, is_retryable=lambda e: isinstance(e, TimeoutError), sleep=lambda _: None, rand=lambda: 0.0)
    assert res.ok is True
    assert fake.messages['g1']['categories'] == ['AI/Receipts']


def test_graph_apply_and_undo():
    fake = FakeGraphClient()
    provider = GraphProvider(GraphConfig(account_id="acct"), client=fake)
    provider.authenticate()
    page = provider.list_targets(TargetFilter(unread_only=True))
    assert page.message_ids == ["g1"]
    msg = provider.fetch_summaries(["g1"])[0]
    assert msg.unread is True

    req = ApplyActionRequest(message=msg, category="Receipts", intended_action=IntendedAction.TAG_AND_ARCHIVE)
    res = provider.apply_action(req)
    assert res.ok is True
    assert fake.moved[-1]["destination_folder"] == "Archive"
    assert "AI/Receipts" in fake.messages["g1"]["categories"]

    undo = provider.reverse_action({"message_id": "g1", "before_location": "Inbox", "after_location": "Archive", "details": res.details})
    assert undo.ok is True
    assert fake.moved[-1]["destination_folder"] == "Inbox"
    assert "AI/Receipts" not in fake.messages["g1"]["categories"]


def test_graph_apply_refuses_protected_archive_per_message():
    fake = FakeGraphClient()
    provider = GraphProvider(GraphConfig(account_id="acct"), client=fake)

    cases = [
        ("p_personal", "Personal", False, None),
        ("p_needs", "Needs-Action", False, None),
        ("p_unknown", "Unknown", False, None),
        ("p_starred", "Promotions", True, None),
        ("p_important", "Promotions", False, True),
        ("p_missing", None, False, None),
        ("p_invalid", "NotARealCategory", False, None),
    ]
    for mid, cat, starred, important in cases:
        fake.messages[mid] = {"id": mid, "subject": mid, "isRead": False, "importance": "high" if important else "normal", "categories": []}
        msg = NormalizedMessage(provider="graph", account_id="acct", message_id=mid, subject=mid, folder="Inbox", unread=True, starred=starred, important=important, headers={"X-Graph-Categories": ""})
        res = provider.apply_action(ApplyActionRequest(message=msg, category=cat, intended_action=IntendedAction.TAG_AND_ARCHIVE))
        assert res.ok is True
        assert res.skipped is True
        assert res.reason == "refused: protected"
        assert fake.messages[mid].get("parentFolderId") is None
        assert all(m.get("message_id") != mid for m in fake.moved)

    fake.messages["ok"] = {"id":"ok","subject":"ok","isRead":False,"importance":"normal","categories":[]}
    ok_msg = NormalizedMessage(provider="graph",account_id="acct",message_id="ok",subject="ok",folder="Inbox",unread=True,headers={"X-Graph-Categories":""})
    ok = provider.apply_action(ApplyActionRequest(message=ok_msg, category="Promotions", intended_action=IntendedAction.TAG_AND_ARCHIVE))
    assert ok.ok is True and not ok.skipped
    assert fake.messages["ok"].get("parentFolderId") == "Archive"
