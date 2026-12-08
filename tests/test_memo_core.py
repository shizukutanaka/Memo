"""Core functionality tests for the memo system.

These tests run against the real storage API in ``memo.py``
(:class:`MemoStore`). An earlier version of this file was written against
a ``MemoSystem`` class that never existed in ``memo.py``; the resulting
ImportError was swallowed by a module-level ``pytest.skip``, so the suite
collected zero tests and reported success without verifying anything.
"""

import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

import memo as memo_module
from memo import MemoStore, ValidationError, export_memos, generate_stats_report


@pytest.fixture
def store(test_db_path, mock_home):
    """A MemoStore backed by a temporary database and home directory."""
    return MemoStore(data_file=test_db_path)


def add_memo(store, data):
    """Add a memo described by a fixture dict through the real API."""
    return store.add(
        data["content"],
        tags=data.get("tags"),
        category=data.get("category"),
        status=data.get("status"),
    )


def capture_direct_fts_updates(monkeypatch):
    """Capture direct SQL UPDATE statements against memos_fts."""
    events = []
    real_connect = memo_module.sqlite3.connect

    def connect_with_authorizer(*args, **kwargs):
        conn = real_connect(*args, **kwargs)

        def authorizer(action, table_name, column_name, database_name, source_name):
            if (
                action == memo_module.sqlite3.SQLITE_UPDATE
                and table_name == "memos_fts"
                and source_name is None
            ):
                events.append((column_name, database_name))
            return memo_module.sqlite3.SQLITE_OK

        conn.set_authorizer(authorizer)
        return conn

    monkeypatch.setattr(memo_module.sqlite3, "connect", connect_with_authorizer)
    return events


class TestMemoStore:
    """Test suite for core MemoStore functionality."""

    def test_add_memo_success(self, store, sample_memo_data):
        """Test adding a memo successfully."""
        memo = add_memo(store, sample_memo_data)

        assert isinstance(memo, dict)
        assert isinstance(memo["id"], str)
        assert memo["id"]
        assert memo["content"] == sample_memo_data["content"]

    def test_add_memo_minimal(self, store):
        """Test adding a memo with minimal information."""
        memo = store.add("Simple memo")

        assert isinstance(memo, dict)
        assert memo["id"]
        assert memo["content"] == "Simple memo"

    def test_add_memo_empty_content_raises_error(self, store):
        """Test that empty content raises a validation error."""
        with pytest.raises(ValidationError):
            store.add("")

        with pytest.raises(ValidationError):
            store.add("   ")

    def test_list_memos(self, store, multiple_memos):
        """Test listing memos."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        memos = store.list_all(limit=10)

        assert len(memos) == len(multiple_memos)
        assert all(isinstance(m, dict) for m in memos)
        assert all("content" in m for m in memos)

    def test_search_memos(self, store, multiple_memos):
        """Test searching memos by keyword."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        results = store.search("testing")

        assert len(results) > 0
        assert any("testing" in m["content"].lower() for m in results)

    @pytest.mark.parametrize("query", ["議", "整理", "AI", "%", "_"])
    def test_short_search_matches_literal_content(self, store, query):
        match = store.add("議事録を整理する; ai 10% foo_bar")
        store.add("Unrelated notes")

        assert [memo["id"] for memo in store.search(query)] == [match["id"]]

    def test_short_search_respects_filters(self, store):
        match = store.add("整理 current", tags=["work"])
        store.add("整理 completed", tags=["work"], status="completed")
        store.add("整理 personal", tags=["personal"])

        results = store.search("整理", statuses=["active"], tags=["work"])

        assert [memo["id"] for memo in results] == [match["id"]]
        assert results[0]["text"] == "整理 current"
        assert not store.search("整理", from_date=datetime.max.replace(tzinfo=timezone.utc))

    @pytest.mark.parametrize(
        "needle",
        ["aaa+bbb", "aaa^bbb", "aaa*bbb", "aaa%bbb", 'aaa"bbb', "日本語@example.com"],
    )
    def test_search_matches_special_characters_literally(self, store, needle):
        match = store.add(f"Literal marker {needle} in notes")
        store.add("Decoy aaa bbb without the exact marker")

        results = store.search(needle)

        assert [memo["id"] for memo in results] == [match["id"]]

    def test_regex_search_uses_pattern_matching(self, store):
        match = store.add("Ticket ABC-123 resolved")
        store.add("Ticket ABC-XYZ resolved")
        store.add("Unrelated notes")

        results = store.search(r"ABC-\d+", regex=True)

        assert [memo["id"] for memo in results] == [match["id"]]

    def test_regex_search_is_case_insensitive_unless_case_sensitive(self, store):
        match = store.add("ticket abc-123 resolved")

        assert [
            memo["id"] for memo in store.search(r"ABC-\d+", regex=True)
        ] == [match["id"]]
        assert store.search(r"ABC-\d+", regex=True, case_sensitive=True) == []

    def test_invalid_regex_search_returns_no_results(self, store):
        store.add("Ticket ABC-123 resolved")

        assert store.search("[", regex=True) == []

    def test_search_returns_all_matches_when_result_set_exceeds_100(self, store, test_db_path):
        timestamp = "2026-01-01T00:00:00+00:00"
        rows = [
            (
                f"bulk-{i:03d}",
                f"bulkneedle memo {i:03d} 整理",
                "default",
                "",
                "active",
                0,
                timestamp,
                timestamp,
                f"checksum-{i:03d}",
            )
            for i in range(150)
        ]
        conn = sqlite3.connect(test_db_path)
        conn.executemany(
            """
            INSERT INTO memos (id, content, category, tags, status, priority,
                               created_at, updated_at, checksum)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
        conn.close()

        expected_ids = {row[0] for row in rows}

        assert {memo["id"] for memo in store.search("bulkneedle")} == expected_ids
        assert {memo["id"] for memo in store.search("整理")} == expected_ids

    def test_search_rank_ties_keep_stable_order_when_synced_memo_is_restored(self, store):
        timestamp = "2026-01-01T00:00:00+00:00"
        for memo_id in ["search-tie-a", "search-tie-b", "search-tie-c", "search-tie-d"]:
            store._add_synced_memo(
                memo_id,
                "shared tie memo",
                tags=["tie"],
                category="ties",
                created_at=timestamp,
                updated_at=timestamp,
            )

        before = [memo["id"] for memo in store.search("shared")]
        victim = before[1]

        store._delete_synced_memo(victim)
        store._add_synced_memo(
            victim,
            "shared tie memo",
            tags=["tie"],
            category="ties",
            created_at=timestamp,
            updated_at=timestamp,
        )

        after = [memo["id"] for memo in store.search("shared")]
        assert after == before

    def test_get_memo_by_id(self, store, sample_memo_data):
        """Test retrieving a specific memo by ID."""
        added = add_memo(store, sample_memo_data)
        memo = store.get_by_id(added["id"])

        assert memo is not None
        assert memo["id"] == added["id"]
        assert memo["content"] == sample_memo_data["content"]

    def test_duplicate_memo_is_independent_of_original(self, store):
        original = store.add("original text", tags=["alpha", "beta"], category="work")

        duplicate = store.duplicate_memo(original["id"])

        assert duplicate is not None
        assert duplicate["id"] != original["id"]
        assert duplicate["text"] == "original text"
        assert duplicate["tags"] == ["alpha", "beta"]
        assert duplicate["category"] == "work"

        store.edit(original["id"], "original edited", new_tags=["original-only"])
        duplicate_after_original_edit = store.get_by_id(duplicate["id"])
        assert duplicate_after_original_edit["text"] == "original text"
        assert duplicate_after_original_edit["tags"] == ["alpha", "beta"]

        store.edit(duplicate["id"], "duplicate edited", new_tags=["duplicate-only"])
        original_after_duplicate_edit = store.get_by_id(original["id"])
        assert original_after_duplicate_edit["text"] == "original edited"
        assert original_after_duplicate_edit["tags"] == ["original-only"]

        assert store.delete(original["id"]) is True
        duplicate_after_original_delete = store.get_by_id(duplicate["id"])
        assert duplicate_after_original_delete is not None
        assert duplicate_after_original_delete["text"] == "duplicate edited"

    def test_update_tags_bulk_propagates_to_cached_records(self, store):
        """Bulk tag updates invalidate stale cached records without damaging rows."""
        first = store.add("first bulk tag target", tags=["alpha"], category="work")
        second = store.add("second bulk tag target", tags=["alpha", "keep"], category="work")
        untouched = store.add("untouched bulk tag sibling", tags=["alphaextended"], category="work")

        first_before = store.get_by_id(first["id"])
        second_before = store.get_by_id(second["id"])
        untouched_before = store.get_by_id(untouched["id"])
        assert first_before["tags"] == ["alpha"]
        assert second_before["tags"] == ["alpha", "keep"]

        result = store.update_tags_bulk(
            [first["id"], second["id"]], add_tags=["beta"], remove_tags=["alpha"]
        )

        assert result == {"updated": 2, "added": 2, "removed": 2}
        assert store.get_by_id(first["id"])["tags"] == ["beta"]
        assert store.get_by_id(second["id"])["tags"] == ["keep", "beta"]
        assert store.get_by_id(untouched["id"])["tags"] == ["alphaextended"]

        assert not store.search_by_tag("alpha")
        assert {memo["id"] for memo in store.search_by_tag("beta")} == {
            first["id"],
            second["id"],
        }
        alpha_fts_ids = {memo["id"] for memo in store.search("alpha")}
        assert first["id"] not in alpha_fts_ids
        assert second["id"] not in alpha_fts_ids
        assert {first["id"], second["id"]} <= {
            memo["id"] for memo in store.search("beta")
        }

        checksums_after = {
            memo["id"]: memo["checksum"] for memo in store.list_all(limit=0)
        }
        assert checksums_after[first["id"]] == first_before["checksum"]
        assert checksums_after[second["id"]] == second_before["checksum"]
        assert checksums_after[untouched["id"]] == untouched_before["checksum"]

    def test_update_memo(self, store, sample_memo_data):
        """Test updating memo content."""
        added = add_memo(store, sample_memo_data)
        new_content = "Updated content"

        updated = store.edit(added["id"], new_content)
        assert updated is not None
        assert updated["content"] == new_content

        fetched = store.get_by_id(added["id"])
        assert fetched["content"] == new_content

    def test_edit_leaves_fts_sync_to_update_trigger(self, store, monkeypatch):
        """Edits do not pay for a redundant FTS update outside the trigger."""
        direct_fts_updates = capture_direct_fts_updates(monkeypatch)
        added = store.add("large body before edit")
        direct_fts_updates.clear()

        updated = store.edit(added["id"], "large body after edit")

        assert updated is not None
        assert updated["content"] == "large body after edit"
        assert [memo["id"] for memo in store.search("after edit")] == [added["id"]]
        assert direct_fts_updates == []

    def test_synced_update_leaves_fts_sync_to_update_trigger(self, store, monkeypatch):
        """Synchronized edits do not pay for a redundant FTS update either."""
        direct_fts_updates = capture_direct_fts_updates(monkeypatch)
        store._add_synced_memo("synced-large", "synced body before edit")
        direct_fts_updates.clear()

        updated = store._update_synced_memo("synced-large", "synced body after edit")

        assert updated is not None
        assert updated["content"] == "synced body after edit"
        assert [memo["id"] for memo in store.search("after edit")] == ["synced-large"]
        assert direct_fts_updates == []

    def test_edit_normalizes_tag_whitespace_like_add(self, store):
        """Tag edits use the same trimming and deduplication as memo creation."""
        added = store.add("memo with editable tags", tags=["original"])

        updated = store.edit(added["id"], "memo with editable tags", new_tags=[" work ", "work"])

        assert updated is not None
        assert updated["tags"] == ["work"]
        assert store.get_by_id(added["id"])["tags"] == ["work"]
        assert [memo["id"] for memo in store.search_by_tag("work")] == [added["id"]]
        assert not store.search_by_tag(" work ")

    def test_tag_filters_match_complete_tags(self, store):
        """List/search tag filters use stored tag boundaries like tag search does."""
        lower = store.add("tagfilterprobe lower xy", tags=["work"])
        upper = store.add("tagfilterprobe upper xy", tags=["Work"])
        extended = store.add("tagfilterprobe extended xy", tags=["workout"])
        spaced = store.add("tagfilterprobe spaced xy", tags=[" work "])
        expected = {lower["id"], spaced["id"]}

        def ids(results):
            return {memo["id"] for memo in results}

        assert ids(store.search_by_tag("work")) == expected
        for results in (
            store.list_all(limit=10, tags=["work"]),
            store.search("tagfilterprobe", tags=["work"]),
            store.search("xy", tags=["work"]),
        ):
            assert ids(results) == expected
            assert upper["id"] not in ids(results)
            assert extended["id"] not in ids(results)

    def test_delete_memo(self, store, sample_memo_data):
        """Test deleting a memo.

        MemoStore.delete() is a hard delete: the memo row is removed, so a
        subsequent lookup finds nothing. (There is no soft-delete /
        ``deleted_at`` mechanism in this API.)
        """
        added = add_memo(store, sample_memo_data)

        assert store.delete(added["id"]) is True
        assert store.get_by_id(added["id"]) is None
        # Deleting the same memo again reports that nothing was deleted
        assert store.delete(added["id"]) is False

    def test_get_statistics(self, store, multiple_memos):
        """Test retrieving system statistics."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        stats = generate_stats_report(store, days=30)

        assert isinstance(stats, dict)
        assert "total_memos" in stats
        assert stats["total_memos"] == len(multiple_memos)

    def test_category_filtering(self, store, multiple_memos):
        """Test filtering memos by category."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        work_memos = store.list_all(limit=10, category="work")

        assert len(work_memos) == 1
        assert all(m["category"] == "work" for m in work_memos)

    def test_tag_search(self, store, multiple_memos):
        """Test searching memos by tag."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        urgent_memos = store.search_by_tag("urgent")

        assert len(urgent_memos) == 1
        assert "urgent" in urgent_memos[0]["tags"]


class TestMemoValidation:
    """Test suite for input validation."""

    def test_validate_content_length(self, store):
        """Test that long content within the limit is accepted.

        The enforced maximum is SecurityValidator.MAX_TEXT_LENGTH
        (1,000,000 characters); 100,000 characters is well within it.
        """
        very_long_content = "x" * 100000
        memo = store.add(very_long_content)

        assert memo["id"]
        assert memo["content"] == very_long_content

    def test_new_memo_priority_is_zero(self, store):
        """Test the priority of a newly added memo.

        MemoStore.add() has no priority parameter: priorities are only
        carried through import/migration paths, and new memos always
        start with priority 0.
        """
        memo = store.add("Priority check")

        assert memo["priority"] == 0
        assert store.get_by_id(memo["id"])["priority"] == 0

    def test_validate_status_values(self, store):
        """Test that the valid status values are accepted and stored."""
        valid_statuses = ["active", "completed", "archived"]

        for status in valid_statuses:
            memo = store.add(f"Status {status}", status=status)
            assert memo["id"]
            assert store.get_by_id(memo["id"])["status"] == status


class TestMemoDatabase:
    """Test suite for database operations."""

    def test_database_creation(self, store, test_db_path):
        """Test that database is created properly."""
        assert test_db_path.exists()

        # Verify database schema
        conn = sqlite3.connect(test_db_path)
        cursor = conn.cursor()

        # Check if memos table exists
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='memos'"
        )
        result = cursor.fetchone()

        conn.close()

        assert result is not None

    def test_database_integrity(self, store, multiple_memos):
        """Test database integrity after multiple operations."""
        memo_ids = []
        for memo_data in multiple_memos:
            memo = add_memo(store, memo_data)
            memo_ids.append(memo["id"])

        # Update some memos
        store.edit(memo_ids[0], "Updated content")

        # Delete some memos
        store.delete(memo_ids[1])

        # Verify database integrity
        conn = sqlite3.connect(store.db_path)
        cursor = conn.cursor()
        cursor.execute("PRAGMA integrity_check")
        result = cursor.fetchone()
        conn.close()

        assert result[0] == "ok"


class TestMemoStoreCorruptionRecovery:
    def test_zero_length_database_is_quarantined_before_reinitialization(
        self, test_db_path, mock_home
    ):
        test_db_path.write_bytes(b"")

        store = MemoStore(data_file=test_db_path)

        quarantines = list(test_db_path.parent.glob(f"{test_db_path.name}.corrupt-*"))
        assert len(quarantines) == 1
        assert quarantines[0].read_bytes() == b""
        assert test_db_path.exists()
        assert test_db_path.stat().st_size > 0
        assert store.list_all(limit=0) == []

        added = store.add("memo after empty-store recovery")
        assert store.get_by_id(added["id"]) is not None

    def test_cli_warns_when_empty_store_is_quarantined(self, mock_home, monkeypatch, capsys):
        (mock_home / "memos.db").write_bytes(b"")
        monkeypatch.setattr(sys, "argv", ["memo", "list"])

        from memo import main

        assert main() == 0
        captured = capsys.readouterr()
        assert "empty memo store" in captured.err
        assert "quarantined" in captured.err


class TestStartupIntegrityCheck:
    """The startup integrity check must verify the real (SQLite) store.

    Regression coverage: ``MemoStore._run_startup_integrity_check`` used
    to call ``IntegrityChecker.check_integrity()`` / ``repair_file()``,
    which never existed (the memo_integrity checker validates the old
    JSONL data file), so every startup logged an ERROR and no check
    ever ran. The check now uses SQLite's own PRAGMA integrity_check.
    """

    @staticmethod
    def _capture_errors(store):
        """Attach a handler collecting ERROR records from the store logger."""
        import logging

        records = []

        class _Collector(logging.Handler):
            def emit(self, record):
                if record.levelno >= logging.ERROR:
                    records.append(record.getMessage())

        handler = _Collector()
        store.logger.addHandler(handler)
        return records, handler

    def test_healthy_database_logs_no_error(self, store):
        records, handler = self._capture_errors(store)
        try:
            store._run_startup_integrity_check()
        finally:
            store.logger.removeHandler(handler)

        assert records == []

    def test_corrupt_database_is_reported(self, store, tmp_path):
        corrupt = tmp_path / "corrupt.db"
        corrupt.write_bytes(b"this is not a sqlite database" * 64)

        original_path = store.db_path
        store.db_path = corrupt
        records, handler = self._capture_errors(store)
        try:
            store._run_startup_integrity_check()
        finally:
            store.logger.removeHandler(handler)
            store.db_path = original_path

        assert records, "a corrupt database must be reported at ERROR level"
        # The report must come from the real check, not from calling a
        # method that does not exist (the old dead code path).
        assert all("has no attribute" not in message for message in records)

    def test_check_disabled_by_config(self, store, monkeypatch):
        real_get = store.config.get

        def fake_get(key, default=None):
            if key == "integrity.check_on_startup":
                return False
            return real_get(key, default)

        monkeypatch.setattr(store.config, "get", fake_get)

        records, handler = self._capture_errors(store)
        try:
            store._run_startup_integrity_check()
        finally:
            store.logger.removeHandler(handler)

        assert records == []


class TestMemoExport:
    """Test suite for export functionality."""

    def test_export_json(self, store, multiple_memos):
        """Test exporting memos to JSON."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        exported = export_memos(store.list_all(limit=0), "json")
        parsed = json.loads(exported)

        assert len(parsed) == len(multiple_memos)
        assert all("content" in m for m in parsed)

    def test_export_csv(self, store, multiple_memos):
        """Test exporting memos to CSV."""
        for memo_data in multiple_memos:
            add_memo(store, memo_data)

        exported = export_memos(store.list_all(limit=0), "csv")
        lines = [line for line in exported.splitlines() if line.strip()]

        # Header row plus one row per memo
        assert lines[0].startswith("id,timestamp,text,tags,category,status")
        assert len(lines) == 1 + len(multiple_memos)


class TestBackupConsistency:
    """Backups must preserve committed data from the WAL-mode database."""

    def test_backup_includes_commit_visible_only_in_wal(self, store):
        reader = sqlite3.connect(str(store.db_path))
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM memos").fetchone()

        try:
            added = store.add("committed while a concurrent reader is open")
            backup_path = store.create_backup("concurrent_reader")

            backup_conn = sqlite3.connect(str(backup_path))
            try:
                rows = backup_conn.execute(
                    "SELECT id, content FROM memos WHERE id = ?", (added["id"],)
                ).fetchall()
            finally:
                backup_conn.close()
        finally:
            reader.close()

        assert rows == [(added["id"], "committed while a concurrent reader is open")]

    def test_restore_replaces_commit_visible_only_in_wal(self, store):
        empty_backup = store.create_backup("empty")

        reader = sqlite3.connect(str(store.db_path))
        reader.execute("BEGIN")
        reader.execute("SELECT count(*) FROM memos").fetchone()

        try:
            store.add("post-backup memo")
            assert store.restore_backup(empty_backup) is True

            verification_conn = sqlite3.connect(str(store.db_path))
            try:
                count = verification_conn.execute("SELECT count(*) FROM memos").fetchone()[0]
            finally:
                verification_conn.close()
        finally:
            reader.close()

        assert count == 0


class TestQuarantine:
    """Invalid lines are quarantined for manual inspection.

    Regression: ``MemoStore.corrupted_file`` was never assigned, so
    ``_quarantine_line`` raised AttributeError (not the OSError it
    catches) and crashed the caller instead of recording the line.
    """

    def test_quarantine_line_is_recorded(self, store):
        store._quarantine_line('{"broken": ')
        store._quarantine_line('{"also broken": ')

        content = store.corrupted_file.read_text(encoding="utf-8")
        assert content.splitlines() == ['{"broken": ', '{"also broken": ']


class TestWebAppStorageGuard:
    """The web UI must survive browsers that block localStorage.

    Regression: ``static/memo_app.js`` read the saved theme with a bare
    ``localStorage.getItem`` while the script was first evaluated, so in
    an environment where storage access throws (blocked storage,
    private mode, strict file:// policies) the whole app died before
    it started. Every access must go through the storageGet/storageSet
    helpers, which treat a denied store as "no remembered value".
    """

    @staticmethod
    def _app_js():
        path = Path(__file__).parent.parent / "static" / "memo_app.js"
        return path.read_text(encoding="utf-8")

    def test_no_bare_localstorage_access_outside_helpers(self):
        src = self._app_js()
        bare = []
        for lineno, line in enumerate(src.splitlines(), start=1):
            if "localStorage." not in line:
                continue
            stripped = line.strip()
            if stripped.startswith("//"):
                continue
            # The only permitted raw accesses live inside the helpers.
            if "try { return localStorage.getItem" in line:
                continue
            if "try { localStorage.setItem" in line:
                continue
            bare.append((lineno, stripped))
        assert bare == []

    def test_theme_paths_use_the_helpers(self):
        src = self._app_js()
        assert "storageGet('theme')" in src
        assert "storageSet('theme'" in src


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
