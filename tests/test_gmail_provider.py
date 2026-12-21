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

    def list_messages(self, **kwargs):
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
