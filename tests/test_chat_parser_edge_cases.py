from __future__ import annotations

import pytest

from mailer.core.chat import parse_action_command
from mailer.core.models import Category, IntendedAction


def test_parser_unknown_token_rejected():
    with pytest.raises(ValueError, match='Unknown filter'):
        parse_action_command('trash promos bogus:value')


def test_parser_duplicate_filter_rejected():
    with pytest.raises(ValueError, match='Duplicate filter: from'):
        parse_action_command('trash promos from:a@example.com from:b@example.com')
    with pytest.raises(ValueError, match='Duplicate filter: limit'):
        parse_action_command('archive promos limit:1 limit:2')


def test_parser_unbalanced_quote_rejected():
    with pytest.raises(ValueError, match='Invalid arguments'):
        parse_action_command('trash promos subject:"Flash sale')


def test_parser_zero_limit_rejected():
    with pytest.raises(ValueError, match='limit'):
        parse_action_command('trash promos limit:0')


def test_parser_quoted_values():
    action, filters = parse_action_command('trash promos from:"Alice Smith" subject:"Flash sale" limit:2')
    assert action == IntendedAction.TRASH
    assert filters.category == Category.PROMOTIONS
    assert filters.from_text == 'Alice Smith'
    assert filters.subject == 'Flash sale'
    assert filters.limit == 2
