"""Regression tests for timestamp interpretation in statistics/analysis.

Measured on main 414341a:

* Every product write path (JSON/CSV import via ``valid_iso_timestamp``,
  cloud sync via ``_iso_timestamp_or_none``) filters uninterpretable
  timestamp values out before storage, falling back to the current
  time. A *parseable but naive* ISO value (no UTC offset -- the form
  other tools commonly export) is stored verbatim, however.
* The five statistics/analysis entry points parsed ``memo["timestamp"]``
  with a bare ``datetime.fromisoformat`` and compared it against an
  aware UTC cutoff. One naive memo therefore aborted the whole report
  with ``TypeError: can't compare offset-naive and offset-aware
  datetimes``, and an uninterpretable value (legacy or hand-edited
  data) aborted it with ``ValueError``.

The fix routes all five entry points through one interpretation:
naive values are read as UTC (matching the sync layer's
``_parse_iso_timestamp`` and the store's canonicalization of aware
values to UTC), and uninterpretable values exclude only their own
memo from the aggregation instead of aborting the report. Display and
export keep their pinned behavior (see test_memo_io_guards.py).
"""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import memo as memo_mod
import memo_api


@pytest.fixture
def api_store(test_db_path, mock_home):
    return memo_api.MemoStore(data_file=test_db_path)


def _insert_crafted_row(db_path, memo_id, content, created_at):
    """Place a row directly in the DB, bypassing the write-path guards."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO memos (id, content, category, tags, status, priority,"
        " created_at, updated_at, checksum) VALUES"
        " (?, ?, 'default', '', 'active', 0, ?, ?, 'crafted')",
        (memo_id, content, created_at, created_at),
    )
    conn.commit()
    conn.close()


def _import_entries(store, db_dir, entries):
    import_file = db_dir / "timestamp-import.json"
    import_file.write_text(json.dumps(entries), encoding="utf-8")
    return memo_api.import_memos(store, str(import_file), "json")


def test_import_naive_timestamp_is_stored_verbatim(api_store, test_db_path):
    count = _import_entries(
        api_store,
        test_db_path.parent,
        [{"text": "naive import", "timestamp": "2025-06-01T10:00:00"}],
    )

    assert count == 1
    (memo,) = api_store.list_all(limit=0)
    assert memo["timestamp"] == "2025-06-01T10:00:00"


@pytest.mark.parametrize(
    "bad_value", ["not-a-date", "", "2025-13-40T99:99:99", 12345, None]
)
def test_import_uninterpretable_timestamp_falls_back_to_now(
    api_store, test_db_path, bad_value
):
    before = memo_mod.datetime.now(memo_mod.timezone.utc)
    count = _import_entries(
        api_store,
        test_db_path.parent,
        [{"text": "bad ts import", "timestamp": bad_value}],
    )
    after = memo_mod.datetime.now(memo_mod.timezone.utc)

    assert count == 1
    (memo,) = api_store.list_all(limit=0)
    stored = memo_mod.datetime.fromisoformat(memo["timestamp"])
    assert stored.tzinfo is not None
    assert before <= stored <= after


def test_stats_report_counts_naive_memo_as_utc(api_store, test_db_path):
    _import_entries(
        api_store,
        test_db_path.parent,
        [{"text": "naive import", "timestamp": "2999-06-01T10:00:00"}],
    )
    api_store.add("aware memo")

    stats = memo_api.generate_stats_report(api_store, days=36500)

    assert stats["total_memos"] == 2
    # The naive value is read as UTC, so the far-future memo is recent.
    assert stats["recent_memos"] == 2
    assert stats["activity_by_day"] != {}


def test_analysis_entry_points_survive_naive_timestamps(
    api_store, test_db_path, capsys
):
    _import_entries(
        api_store,
        test_db_path.parent,
        [{"text": "naive import", "timestamp": "2025-06-01T10:00:00"}],
    )
    api_store.add("aware memo")

    memo_api.analyze_trends(api_store, 36500)
    memo_api.analyze_habits(api_store, 36500)
    memo_api.analyze_productivity(api_store, 36500)
    memo_mod.show_statistics(api_store, 36500, use_color=False)
    out = capsys.readouterr().out

    assert "Trend Analysis" in out
    assert "Habit Analysis" in out
    assert "Productivity Analysis" in out
    assert "Memo Statistics" in out


def test_analysis_entry_points_skip_uninterpretable_timestamps(
    api_store, test_db_path, capsys
):
    api_store.add("good memo one")
    api_store.add("good memo two")
    _insert_crafted_row(test_db_path, "crafted-bad", "crafted bad ts", "not-a-date")

    stats = memo_api.generate_stats_report(api_store, days=36500)
    assert stats["total_memos"] == 3
    assert stats["recent_memos"] == 2

    memo_api.analyze_trends(api_store, 36500)
    memo_api.analyze_habits(api_store, 36500)
    memo_api.analyze_productivity(api_store, 36500)
    memo_mod.show_statistics(api_store, 36500, use_color=False)
    out = capsys.readouterr().out

    assert "Total memos: 3" in out
    assert "Recent memos: 2" in out


def test_analysis_timestamp_interpretation():
    helper = memo_mod._memo_timestamp_for_analysis

    naive = helper({"timestamp": "2025-06-01T10:00:00"})
    assert naive is not None
    assert naive.tzinfo is memo_mod.timezone.utc
    assert (naive.hour, naive.minute) == (10, 0)

    aware = helper({"timestamp": "2025-06-01T10:00:00+09:00"})
    assert aware is not None
    assert aware.utcoffset() == memo_mod.timedelta(hours=9)

    assert helper({"timestamp": "not-a-date"}) is None
    assert helper({"timestamp": ""}) is None
    assert helper({"timestamp": 12345}) is None
    assert helper({}) is None
