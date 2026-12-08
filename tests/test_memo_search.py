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


@pytest.mark.parametrize("field", ["updated_at", "created_at", "title"])
@pytest.mark.parametrize("order", ["asc", "desc"])
def test_sort_ties_are_deterministic_regardless_of_input_order(field, order):
    timestamp = "2026-01-01T00:00:00+00:00"
    memos = [
        {
            "id": memo_id,
            "title": "same title",
            "created_at": timestamp,
            "updated_at": timestamp,
            "text": "same text",
            "tags": [],
        }
        for memo_id in ["tie-c", "tie-a", "tie-b"]
    ]
    query = SearchQuery().set_sort(field, order)
    expected = ["tie-a", "tie-b", "tie-c"]

    forward = [memo["id"] for memo in AdvancedSearch().search(memos, query)]
    reversed_input = [
        memo["id"] for memo in AdvancedSearch().search(list(reversed(memos)), query)
    ]

    assert forward == expected
    assert reversed_input == expected
