from __future__ import annotations

from mailer.core.contracts import ApplyActionResult
from mailer.core.models import IntendedAction


class RefusingByMessageIdProvider:
    """Engine test double that refuses explicitly configured message IDs.

    Contains no protection guard logic; the refused IDs are supplied by the test.
    """

    provider_name = 'gmail'

    def __init__(self, refused_ids=()):
        self.refused_ids = set(refused_ids)
        self.trashed = []
        self.modified = []

    def ensure_tag_destinations(self, categories):
        return {c: c for c in categories}

    def apply_action(self, request):
        msg = request.message
        if msg.message_id in self.refused_ids and request.intended_action in {
            IntendedAction.TRASH, IntendedAction.TAG_AND_ARCHIVE,
        }:
            return ApplyActionResult(
                message_id=msg.message_id, ok=True,
                before_location=msg.folder, after_location=msg.folder,
                skipped=True, reason='refused: protected',
                details={'refused': 'protected', 'intended_action': request.intended_action.value},
            )
        if request.intended_action == IntendedAction.TRASH:
            self.trashed.append(msg.message_id)
            return ApplyActionResult(
                message_id=msg.message_id, ok=True,
                before_location=msg.folder, after_location='TRASH',
                details={'trashed': True},
            )
        self.modified.append(msg.message_id)
        return ApplyActionResult(
            message_id=msg.message_id, ok=True,
            before_location=msg.folder, after_location=msg.folder,
        )
