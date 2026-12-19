from inboxtriage.core.models import Category, Classification, Decision, DecisionSource, IntendedAction, NormalizedMessage


def test_unknown_category_fallback():
    msg = NormalizedMessage(provider="imap", account_id="a", message_id="1")
    c = Classification(message_id="1", category="NotARealCategory", confidence=0.2)  # type: ignore[arg-type]
    d = Decision(message=msg, classification=c, intended_action=IntendedAction.NOOP)
    assert d.classification.normalized_category() == Category.UNKNOWN
    assert c.source == DecisionSource.LLM
