from mailer.core.contracts import TargetFilter
from mailer.providers.imap import IMAPConfig, IMAPProvider
from tests.fakes.fake_imap import FakeIMAP4


def test_imap_fetch_uses_peek_and_preserves_unread():
    fake = FakeIMAP4()
    provider = IMAPProvider(
        IMAPConfig(host="imap.example", username="u", password="p", account_id="acct"),
        connection_factory=lambda _cfg: fake,
    )
    provider.authenticate()
    page = provider.list_targets(TargetFilter(mailbox="INBOX", unread_only=True))
    assert page.message_ids == ["2"]
    msgs = provider.fetch_summaries(page.message_ids)
    assert len(msgs) == 1
    assert msgs[0].unread is True
    # fake would mark seen only if non-peek were used; state remains unchanged
    assert fake.messages["2"]["flags"] == []


def test_imap_capabilities_and_uidvalidity():
    fake = FakeIMAP4()
    provider = IMAPProvider(
        IMAPConfig(host="imap.example", username="u", password="p", account_id="acct"),
        connection_factory=lambda _cfg: fake,
    )
    provider.authenticate()
    caps = provider.declare_capabilities()
    assert caps.provider == "imap"
    assert caps.tagging_mode == "folders"
    msgs = provider.fetch_summaries(["2"])
    assert msgs[0].uidvalidity == 12345
