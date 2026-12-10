"""Regression tests for the advanced in-memory search helpers."""

import sys
from datetime import datetime, timedelta, timezone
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


def test_search_recent_with_aware_memo_timestamp_returns_memo():
    aware_memo = {
        "id": "aware-recent",
        "text": "recent memo",
        "timestamp": (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
    }

    results = AdvancedSearch().search_recent([aware_memo], hours=24)

    assert results == [aware_memo]


def test_search_by_date_range_naive_memo_with_aware_bounds_is_read_as_utc():
    naive_memo = {
        "id": "naive-in-range",
        "text": "naive timestamp",
        "timestamp": "2025-06-01T10:00:00",
    }
    outside_memo = {
        "id": "naive-out-of-range",
        "text": "outside naive timestamp",
        "timestamp": "2025-06-01T09:59:59",
    }
    start = datetime(2025, 6, 1, 10, 0, tzinfo=timezone.utc)
    end = datetime(2025, 6, 1, 11, 0, tzinfo=timezone.utc)

    results = AdvancedSearch().search_by_date_range(
        [naive_memo, outside_memo], start, end
    )

    assert results == [naive_memo]


def test_search_by_date_range_aware_memo_with_naive_bounds_is_read_as_utc():
    aware_memo = {
        "id": "aware-in-range",
        "text": "aware timestamp",
        # 2025-06-01 01:00:00 UTC, inside the naive UTC bounds below.
        "timestamp": "2025-06-01T10:00:00+09:00",
    }
    outside_memo = {
        "id": "aware-out-of-range",
        "text": "outside aware timestamp",
        # 2025-06-01 03:00:00 UTC, outside the naive UTC bounds below.
        "timestamp": "2025-06-01T12:00:00+09:00",
    }
    start = datetime(2025, 6, 1, 0, 0)
    end = datetime(2025, 6, 1, 2, 0)

    results = AdvancedSearch().search_by_date_range(
        [aware_memo, outside_memo], start, end
    )

    assert results == [aware_memo]


def test_search_by_date_range_skips_uninterpretable_timestamp_and_returns_others():
    good_memo = {
        "id": "good",
        "text": "valid timestamp",
        "timestamp": "2025-06-01T10:00:00+00:00",
    }
    bad_memo = {
        "id": "bad",
        "text": "invalid timestamp",
        "timestamp": "not-a-date",
    }
    start = datetime(2025, 6, 1, 0, 0, tzinfo=timezone.utc)
    end = datetime(2025, 6, 2, 0, 0, tzinfo=timezone.utc)

    results = AdvancedSearch().search_by_date_range([bad_memo, good_memo], start, end)

    assert results == [good_memo]
