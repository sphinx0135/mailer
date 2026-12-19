from mailer.core.config import AppConfig
from mailer.core.engine import apply_safety_overrides, compute_intended_action
from mailer.core.models import Category, Classification, DecisionSource, IntendedAction, NormalizedMessage


def test_below_threshold_becomes_unknown():
    cfg = AppConfig()
    msg = NormalizedMessage(provider="imap", account_id="a", message_id="1")
    cls = Classification(message_id="1", category=Category.PROMOTIONS, confidence=0.2, source=DecisionSource.LLM)
    out = apply_safety_overrides(msg, cls, cfg)
    assert out.category == Category.UNKNOWN


def test_starred_never_archived():
    cfg = AppConfig()
    msg = NormalizedMessage(provider="imap", account_id="a", message_id="1", starred=True)
    cls = Classification(message_id="1", category=Category.PROMOTIONS, confidence=0.99, source=DecisionSource.LLM)
    out = apply_safety_overrides(msg, cls, cfg)
    action = compute_intended_action(cfg, out.category, tagging_mode="folders", starred=msg.starred, important=msg.important)
    assert out.category == Category.PROMOTIONS
    assert action == IntendedAction.NOOP
