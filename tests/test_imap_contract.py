from mailer.providers.imap import IMAPConfig, IMAPProvider
from tests.contracts.provider_contract import assert_provider_contract_shape
from tests.fakes.fake_imap import FakeIMAP4


def test_imap_provider_contract_shape():
    provider = IMAPProvider(
        IMAPConfig(host="imap.example", username="u", password="p", account_id="acct"),
        connection_factory=lambda _cfg: FakeIMAP4(),
    )
    # declare_capabilities should work before/without live auth in this scaffold
    assert_provider_contract_shape(provider)
