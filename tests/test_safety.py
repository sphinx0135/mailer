from mailer.core.models import Category, IntendedAction, NormalizedMessage
from mailer.core.safety import coerce_category, is_move_protected


def _msg(**kw):
    base = dict(provider="gmail", account_id="a", message_id="m1", subject="s")
    base.update(kw)
    return NormalizedMessage(**base)


def test_is_move_protected_starred():
    assert is_move_protected(_msg(starred=True), category=Category.PROMOTIONS) is True


def test_is_move_protected_important_true():
    assert is_move_protected(_msg(important=True), category=Category.PROMOTIONS) is True


def test_is_move_protected_important_none_not_protected():
    assert is_move_protected(_msg(important=None), category=Category.PROMOTIONS) is False


def test_is_move_protected_never_archive_categories():
    for cat in [Category.NEEDS_ACTION, Category.PERSONAL, Category.UNKNOWN]:
        assert is_move_protected(_msg(), category=cat) is True


def test_is_move_protected_normal_category():
    assert is_move_protected(_msg(), category=Category.PROMOTIONS) is False


def test_is_move_protected_category_none_fails_closed():
    assert is_move_protected(_msg(), category=None) is True


def test_is_move_protected_invalid_string_fails_closed():
    assert is_move_protected(_msg(), category="NotARealCategory") is True
    assert is_move_protected(_msg(), category="") is True


def test_coerce_category_accepts_enum_and_string():
    assert coerce_category(Category.PERSONAL) == Category.PERSONAL
    assert coerce_category("Personal") == Category.PERSONAL
    assert coerce_category("nope") is None
