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

def test_imap_apply_resolves_moved_uid_and_undo():
    fake = FakeIMAP4()
    provider = IMAPProvider(
        IMAPConfig(host="imap.example", username="u", password="p", account_id="acct"),
        connection_factory=lambda _cfg: fake,
    )
    provider.authenticate()
    msgs = provider.fetch_summaries(["2"])
    from mailer.core.contracts import ApplyActionRequest
    from mailer.core.models import IntendedAction

    req = ApplyActionRequest(message=msgs[0], category="Promotions", intended_action=IntendedAction.TAG_AND_ARCHIVE, destination_folder="AI/Promotions")
    res = provider.apply_action(req)
    assert res.ok is True
    assert res.before_location == "INBOX:2"
    assert res.after_location.startswith("AI/Promotions:")
    assert res.after_location != "AI/Promotions:unknown"
    assert res.details["dest_uid"] == res.after_location.split(":",1)[1]
    assert res.details["message_id_header"] == "<m2@example.com>"

    undo = provider.reverse_action({
        "message_id": "2",
        "before_location": res.before_location,
        "after_location": res.after_location,
        "details_json": res.details,
    })
    assert undo.ok is True
    assert undo.after_location == "INBOX:unknown"


def test_imap_apply_refuses_protected_archive_per_message():
    fake = FakeIMAP4()
    provider = IMAPProvider(
        IMAPConfig(host="imap.example", username="u", password="p", account_id="acct"),
        connection_factory=lambda _cfg: fake,
    )
    provider.authenticate()
    msgs = provider.fetch_summaries(["2"])
    from mailer.core.contracts import ApplyActionRequest
    from mailer.core.models import IntendedAction

    protected = [
        ("Personal", False, None),
        ("Needs-Action", False, None),
        ("Unknown", False, None),
        ("Promotions", True, None),
        ("Promotions", False, True),
        (None, False, None),
        ("NotARealCategory", False, None),
    ]
    for cat, starred, important in protected:
        msg = msgs[0]
        msg.starred = starred
        msg.important = important
        req = ApplyActionRequest(message=msg, category=cat, intended_action=IntendedAction.TAG_AND_ARCHIVE, destination_folder="AI/Promotions")
        res = provider.apply_action(req)
        assert res.ok is True
        assert res.skipped is True
        assert res.reason == "refused: protected"
        assert res.after_location == "INBOX:2"
    # message still in INBOX, not moved
    assert "2" in fake.folders["INBOX"]
    assert not any(uid == "2" for folder, msgs in fake.folders.items() if folder != "INBOX" for uid in msgs)

    # unprotected still archives
    msg = msgs[0]
    msg.starred = False
    msg.important = None
    req = ApplyActionRequest(message=msg, category="Promotions", intended_action=IntendedAction.TAG_AND_ARCHIVE, destination_folder="AI/Promotions")
    res = provider.apply_action(req)
    assert res.ok is True
    assert not res.skipped
    assert res.after_location.startswith("AI/Promotions:")


