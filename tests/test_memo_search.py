"""Regression tests for the advanced in-memory search helpers."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_search import AdvancedSearch, SearchQuery


@pytest.mark.parametrize("pattern", ["[", "(", "\\", "*", "(?P<broken", "a{2,1}"])
def test_invalid_regex_filter_returns_no_results_without_raising(pattern):
    memos = [{"text": "Ticket ABC-123 resolved", "tags": [], "category": "work"}]
    query = SearchQuery().add_filter("text", "regex", pattern)

    assert AdvancedSearch().search(memos, query) == []
