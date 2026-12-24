from __future__ import annotations

from mailer.core.models import NormalizedMessage


def make_message(message_id='m1', subject='Big promo sale', *, provider='imap', account_id='default', sender_address='promo@example.com', sender_name='Promo', date=None, starred=False, important=None, folder='INBOX'):
    return NormalizedMessage(
        provider=provider,
        account_id=account_id,
        message_id=message_id,
        thread_id=None,
        sender_address=sender_address,
        sender_name=sender_name,
        subject=subject,
        date=date,
        folder=folder,
        uidvalidity=1,
        unread=True,
        starred=starred,
        important=important,
    )


class FakeChatProvider:
    """Minimal provider for chat runner tests; never implements production guards."""

    provider_name = 'imap'

    def __init__(self, messages=None, batches=None):
        self._messages = {m.message_id: m for m in (messages or [])}
        self._batches = list(batches or [])
        self.calls = []

    def authenticate(self):
        self.calls.append('authenticate')
        return None

    def list_targets(self, target):
        self.calls.append('list_targets')
        class Page:
            pass
        page = Page()
        page.message_ids = self._batches.pop(0) if self._batches else [m.message_id for m in self._messages.values()]
        return page

    def fetch_summaries(self, ids):
        self.calls.append('fetch_summaries')
        return [self._messages[i] for i in ids if i in self._messages]

    def close(self):
        self.calls.append('close')
        return None

    def ensure_tag_destinations(self, categories):
        self.calls.append('ensure_tag_destinations')
        return {c: c for c in categories}

    def apply_action(self, request):
        self.calls.append('apply_action')
        raise AssertionError('unexpected apply_action')

    def apply_actions(self, requests):
        self.calls.append('apply_actions')
        raise AssertionError('unexpected apply_actions')


class RefusingProvider:
    """Simulates a provider-level refusal (no production guard logic)."""

    provider_name = 'gmail'

    def ensure_tag_destinations(self, categories):
        return {c: c for c in categories}

    def apply_action(self, request):
        from mailer.core.contracts import ApplyActionResult
        return ApplyActionResult(
            message_id=request.message.message_id,
            ok=True,
            before_location=request.message.folder,
            after_location=request.message.folder,
            skipped=True,
            reason='refused: protected',
            details={'intended_action': request.intended_action.value, 'refused': 'protected'},
        )


class StrictNoMutationProvider:
    """Fails loudly if any provider capability is invoked (confirmed=False tests)."""

    provider_name = 'imap'

    def __getattr__(self, name):
        def forbidden(*a, **k):
            raise AssertionError(f'provider method {name} must not be called without confirmation')
        return forbidden
