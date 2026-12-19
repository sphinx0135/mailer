"""Shared provider contract test helpers (Phase 2 scaffold).

Real adapter contract tests will use these assertions against fake/provider fixtures.
"""

from inboxtriage.core.contracts import MailProvider


def assert_provider_contract_shape(provider: MailProvider) -> None:
    caps = provider.declare_capabilities()
    assert caps.provider
    assert isinstance(caps.tagging_mode, str)
    # Behavior-level contract tests (no read-state mutation, undo, UIDVALIDITY, etc.)
    # are added in adapter phases with concrete fixtures/fakes.
