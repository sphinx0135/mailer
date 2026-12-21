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
