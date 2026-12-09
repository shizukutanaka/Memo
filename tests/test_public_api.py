"""Contract tests for the public library API (``memo_api``).

These tests pin the surface documented in ``docs/API.md``. If a change
removes or renames a public name, a public ``MemoStore`` method, or a
parameter of a key function, these tests fail on purpose: updating the
public API means updating this contract deliberately, in the same
change, together with ``docs/API.md``.
"""

import csv
import inspect
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import memo
import memo_api
import memo_errors

# The exact set of names memo_api promises to export.
EXPECTED_ALL = {
    "__version__",
    "MemoStore",
    "VALID_STATUSES",
    "export_memos",
    "import_memos",
    "generate_stats_report",
    "analyze_trends",
    "analyze_habits",
    "analyze_network",
    "analyze_productivity",
    "parse_tags",
    "parse_tags_and_links",
    "MemoError",
    "ValidationError",
    "MemoValidationError",
    "SecurityError",
    "StorageError",
    "NotFoundError",
    "DuplicateError",
    "RateLimitError",
}

# The exact set of public MemoStore methods covered by the API promise.
EXPECTED_STORE_METHODS = {
    "add",
    "add_batch",
    "add_link",
    "add_template",
    "archive_memo",
    "complete_memo",
    "create_backup",
    "create_from_template",
    "delete",
    "delete_template",
    "duplicate_memo",
    "edit",
    "get_backlinks",
    "get_by_id",
    "get_due_reminders",
    "get_linked_memos",
    "get_templates",
    "list_all",
    "list_backups",
    "list_categories",
    "list_reminders",
    "merge_memos",
    "remove_link",
    "resolve_id",
    "restore_backup",
    "search",
    "search_by_tag",
    "split_memo",
    "unarchive_memo",
    "update_reminder",
    "update_status",
    "update_status_bulk",
    "update_tags_bulk",
}

# Parameter names are part of the contract (callers may use keywords).
EXPECTED_SIGNATURES = {
    "MemoStore.add": ["self", "text", "tags", "category", "linked_memos", "status"],
    "MemoStore.list_all": [
        "self", "limit", "from_date", "to_date", "category", "statuses", "tags",
    ],
    "MemoStore.search": [
        "self", "query", "regex", "from_date", "to_date", "statuses",
        "tags", "case_sensitive", "whole_word", "fuzzy",
    ],
    "MemoStore.edit": [
        "self", "memo_id", "new_text", "new_tags", "new_category",
        "new_links", "new_status",
    ],
    "MemoStore.get_by_id": ["self", "memo_id"],
    "MemoStore.delete": ["self", "memo_id"],
    "export_memos": ["memos", "format_type"],
    "import_memos": [
        "store", "file_path", "format_type", "default_category",
        "default_status", "extra_tags",
    ],
    "generate_stats_report": ["store", "days"],
}

# Keys every memo record returned by the API must carry, whichever
# method produced it. (Read methods additionally include "checksum";
# add() does not, so it is not part of the guaranteed core.)
CORE_MEMO_KEYS = {
    "id",
    "content",
    "category",
    "tags",
    "status",
    "priority",
    "created_at",
    "updated_at",
}


def _params(func):
    return list(inspect.signature(func).parameters)


class TestSurface:
    def test_all_matches_contract(self):
        assert set(memo_api.__all__) == EXPECTED_ALL

    def test_every_export_exists(self):
        for name in EXPECTED_ALL:
            assert hasattr(memo_api, name), name

    def test_reexports_are_the_original_objects(self):
        assert memo_api.MemoStore is memo.MemoStore
        assert memo_api.export_memos is memo.export_memos
        assert memo_api.import_memos is memo.import_memos
        assert memo_api.generate_stats_report is memo.generate_stats_report
        assert memo_api.MemoValidationError is memo.MemoValidationError
        assert memo_api.VALID_STATUSES is memo.VALID_STATUSES
        for name in (
            "MemoError",
            "ValidationError",
            "SecurityError",
            "StorageError",
            "NotFoundError",
            "DuplicateError",
            "RateLimitError",
        ):
            assert getattr(memo_api, name) is getattr(memo_errors, name), name

    def test_version_is_semver_shaped(self):
        assert re.fullmatch(r"\d+\.\d+\.\d+", memo_api.__version__)

    def test_valid_statuses_values_kept(self):
        assert {"active", "completed", "archived"} <= set(memo_api.VALID_STATUSES)

    def test_error_hierarchy(self):
        assert issubclass(memo_api.MemoError, Exception)
        for cls in (
            memo_api.ValidationError,
            memo_api.SecurityError,
            memo_api.StorageError,
            memo_api.NotFoundError,
            memo_api.DuplicateError,
            memo_api.RateLimitError,
        ):
            assert issubclass(cls, memo_api.MemoError), cls
        assert issubclass(memo_api.MemoValidationError, ValueError)

    def test_store_public_methods_match_contract(self):
        actual = {
            name
            for name, member in inspect.getmembers(
                memo_api.MemoStore, inspect.isfunction
            )
            if not name.startswith("_")
        }
        assert actual == EXPECTED_STORE_METHODS

    @pytest.mark.parametrize("target", sorted(EXPECTED_SIGNATURES))
    def test_signatures(self, target):
        if target.startswith("MemoStore."):
            func = getattr(memo_api.MemoStore, target.split(".", 1)[1])
        else:
            func = getattr(memo_api, target)
        assert _params(func) == EXPECTED_SIGNATURES[target]


@pytest.fixture
def api_store(test_db_path, mock_home):
    return memo_api.MemoStore(data_file=test_db_path)


class TestBehaviour:
    def test_add_get_search_round_trip(self, api_store):
        memo = api_store.add(
            "Release notes for the public API", tags=["work"], category="work"
        )
        assert CORE_MEMO_KEYS <= set(memo)
        assert memo["content"] == "Release notes for the public API"
        assert memo["tags"] == ["work"]
        assert memo["status"] in memo_api.VALID_STATUSES

        fetched = api_store.get_by_id(memo["id"])
        assert fetched is not None
        assert CORE_MEMO_KEYS <= set(fetched)
        assert fetched["id"] == memo["id"]

        hits = api_store.search("public API")
        assert any(h["id"] == memo["id"] for h in hits)

        listed = api_store.list_all(limit=10)
        assert any(m["id"] == memo["id"] for m in listed)

    def test_add_empty_content_raises_validation_error(self, api_store):
        with pytest.raises(memo_api.ValidationError):
            api_store.add("")

    def test_export_import_round_trip(self, api_store, test_db_path):
        api_store.add("First exported memo", tags=["a"])
        api_store.add("Second exported memo", tags=["b"])

        text = memo_api.export_memos(api_store.list_all(limit=0), "json")
        payload = json.loads(text)
        assert len(payload) == 2

        export_file = test_db_path.parent / "export.json"
        export_file.write_text(text, encoding="utf-8")

        other = memo_api.MemoStore(data_file=test_db_path.parent / "other.db")
        count = memo_api.import_memos(other, str(export_file), "json")
        assert count == 2
        assert len(other.list_all(limit=0)) == 2

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_import_accepts_canonical_field_names_from_versioned_exports(
        self, api_store, test_db_path, fmt
    ):
        record = {
            "id": "canonical-export-record",
            "content": "canonical field names survive import",
            "category": "notes",
            "tags": ["versioned"],
            "status": "completed",
            "created_at": "2024-01-02T03:04:05+00:00",
            "updated_at": "2024-01-03T03:04:05+00:00",
        }
        import_file = test_db_path.parent / f"canonical-fields-import.{fmt}"
        if fmt == "json":
            import_file.write_text(json.dumps([record]), encoding="utf-8")
        else:
            with import_file.open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(
                    [
                        "id",
                        "content",
                        "category",
                        "tags",
                        "status",
                        "created_at",
                        "updated_at",
                    ]
                )
                writer.writerow(
                    [
                        record["id"],
                        record["content"],
                        record["category"],
                        ",".join(record["tags"]),
                        record["status"],
                        record["created_at"],
                        record["updated_at"],
                    ]
                )

        count = memo_api.import_memos(api_store, str(import_file), fmt)

        assert count == 1
        imported = api_store.get_by_id(record["id"])
        assert imported is not None
        assert imported["content"] == record["content"]
        assert imported["category"] == record["category"]
        assert imported["tags"] == record["tags"]
        assert imported["status"] == record["status"]
        assert imported["created_at"] == record["created_at"]
        assert imported["updated_at"] == record["updated_at"]

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_import_rejects_oversized_file_before_reading(
        self, api_store, test_db_path, fmt
    ):
        oversized = test_db_path.parent / f"oversized-import.{fmt}"
        with oversized.open("wb") as fh:
            fh.truncate(memo.MAX_IMPORT_FILE_SIZE + 1)

        with pytest.raises(memo_errors.ValidationError):
            memo_api.import_memos(api_store, str(oversized), fmt)
        assert api_store.list_all(limit=0) == []

    def test_import_accepts_file_at_size_limit(self, api_store, test_db_path):
        at_limit = test_db_path.parent / "at-limit-import.json"
        with at_limit.open("wb") as fh:
            fh.write(b"[]" + b" " * (memo.MAX_IMPORT_FILE_SIZE - 2))
        assert at_limit.stat().st_size == memo.MAX_IMPORT_FILE_SIZE

        assert memo_api.import_memos(api_store, str(at_limit), "json") == 0

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_reimporting_same_export_does_not_duplicate_memos(
        self, api_store, test_db_path, fmt
    ):
        first = api_store.add("first duplicate probe", tags=["dup"])
        second = api_store.add("second duplicate probe", tags=["dup"])
        export_file = test_db_path.parent / f"duplicate-export.{fmt}"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), fmt),
            encoding="utf-8",
        )

        source_count = memo_api.import_memos(api_store, str(export_file), fmt)
        other = memo_api.MemoStore(data_file=test_db_path.parent / f"duplicate-{fmt}.db")
        first_count = memo_api.import_memos(other, str(export_file), fmt)
        second_count = memo_api.import_memos(other, str(export_file), fmt)

        imported = other.list_all(limit=0)
        assert source_count == 0
        assert len(api_store.list_all(limit=0)) == 2
        assert first_count == 2
        assert second_count == 0
        assert len(imported) == 2
        assert {memo["id"] for memo in imported} == {first["id"], second["id"]}

    def test_import_same_text_with_distinct_ids_imports_both(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "distinct-ids.json"
        import_file.write_text(
            json.dumps([
                {
                    "id": "distinct-import-id-one",
                    "text": "same legitimate memo text",
                    "created_at": "2024-01-01T00:00:00+00:00",
                },
                {
                    "id": "distinct-import-id-two",
                    "text": "same legitimate memo text",
                    "created_at": "2024-01-01T00:00:00+00:00",
                },
            ]),
            encoding="utf-8",
        )

        count = memo_api.import_memos(api_store, str(import_file), "json")

        imported = api_store.list_all(limit=0)
        assert count == 2
        assert len(imported) == 2
        assert {memo["id"] for memo in imported} == {
            "distinct-import-id-one",
            "distinct-import-id-two",
        }

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_export_import_round_trip_preserves_timestamps(
        self, api_store, test_db_path, fmt
    ):
        added = api_store.add("timestamp probe", tags=["time"], category="notes")
        api_store.edit(added["id"], "timestamp probe edited")
        original = api_store.get_by_id(added["id"])
        assert original["updated_at"] != original["created_at"]

        export_file = test_db_path.parent / f"timestamps-export.{fmt}"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), fmt),
            encoding="utf-8",
        )

        other = memo_api.MemoStore(data_file=test_db_path.parent / f"timestamps-{fmt}.db")
        count = memo_api.import_memos(other, str(export_file), fmt)

        assert count == 1
        imported = other.list_all(limit=0)[0]
        assert imported["created_at"] == original["created_at"]
        assert imported["updated_at"] == original["updated_at"]
        assert imported["timestamp"] == original["timestamp"]
        assert imported["edited"] == original["edited"]

    @pytest.mark.parametrize("record_source", ["search", "core"])
    def test_csv_export_import_repeated_round_trips_preserve_metadata(
        self, api_store, test_db_path, record_source
    ):
        added = api_store.add(
            "repeated csv metadata probe", tags=["roundtrip"], category="notes"
        )
        api_store.edit(added["id"], "repeated csv metadata probe edited")
        original = api_store.get_by_id(added["id"])
        assert original["updated_at"] != original["created_at"]

        if record_source == "search":
            records = api_store.search("repeated csv metadata")
        else:
            records = [{key: original[key] for key in CORE_MEMO_KEYS}]

        compared_keys = [
            "id",
            "content",
            "tags",
            "category",
            "status",
            "created_at",
            "updated_at",
        ]
        expected = {key: original[key] for key in compared_keys}
        export_text = memo_api.export_memos(records, "csv")

        for generation in range(3):
            export_file = test_db_path.parent / f"repeated-{record_source}-{generation}.csv"
            export_file.write_text(export_text, encoding="utf-8")
            other = memo_api.MemoStore(
                data_file=test_db_path.parent / f"repeated-{record_source}-{generation}.db"
            )

            count = memo_api.import_memos(other, str(export_file), "csv")

            assert count == 1
            imported = other.get_by_id(original["id"])
            assert {key: imported[key] for key in compared_keys} == expected
            export_text = memo_api.export_memos(other.list_all(limit=0), "csv")

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_import_normalizes_offset_timestamps_for_chronological_order(
        self, api_store, test_db_path, fmt
    ):
        older_text = "tokyo midnight instant"
        newer_text = "utc half-hour instant"
        older_local = "2024-01-01T09:00:00+09:00"
        older_utc = "2024-01-01T00:00:00+00:00"
        newer_utc = "2024-01-01T00:30:00+00:00"

        import_file = test_db_path.parent / f"offset-import.{fmt}"
        if fmt == "json":
            payload = [
                {
                    "text": older_text,
                    "created_at": older_local,
                    "updated_at": older_local,
                },
                {
                    "text": newer_text,
                    "created_at": newer_utc,
                    "updated_at": newer_utc,
                },
            ]
            import_file.write_text(json.dumps(payload), encoding="utf-8")
        else:
            import_file.write_text(
                "timestamp,edited,text,tags,category,status\n"
                f"{older_local},{older_local},{older_text},,probe,active\n"
                f"{newer_utc},{newer_utc},{newer_text},,probe,active\n",
                encoding="utf-8",
            )

        count = memo_api.import_memos(api_store, str(import_file), fmt)

        assert count == 2
        imported = api_store.list_all(limit=0)
        assert [memo["content"] for memo in imported] == [newer_text, older_text]
        by_content = {memo["content"]: memo for memo in imported}
        assert by_content[older_text]["created_at"] == older_utc
        assert by_content[older_text]["updated_at"] == older_utc
        assert by_content[newer_text]["created_at"] == newer_utc
        assert by_content[newer_text]["updated_at"] == newer_utc

    @pytest.mark.parametrize("fmt", ["json", "csv"])
    def test_edited_memo_round_trip_preserves_stored_text(
        self, api_store, test_db_path, fmt
    ):
        added = api_store.add("seed memo")
        api_store.edit(added["id"], "  important memo\n")
        stored_text = api_store.get_by_id(added["id"])["content"]
        assert stored_text == "important memo"

        export_file = test_db_path.parent / f"edited-export.{fmt}"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), fmt),
            encoding="utf-8",
        )

        other = memo_api.MemoStore(data_file=test_db_path.parent / f"edited-{fmt}.db")
        count = memo_api.import_memos(other, str(export_file), fmt)

        assert count == 1
        assert [memo["content"] for memo in other.list_all(limit=0)] == [stored_text]

    @pytest.mark.parametrize("bad_text", ["   ", "bad\x01text"])
    def test_edit_rejects_text_that_import_would_drop(self, api_store, bad_text):
        added = api_store.add("seed memo")

        with pytest.raises(memo_api.ValidationError):
            api_store.edit(added["id"], bad_text)

        assert api_store.get_by_id(added["id"])["content"] == "seed memo"

    def test_add_batch_skips_entries_that_import_would_drop(
        self, api_store, test_db_path
    ):
        result = api_store.add_batch(
            [
                {"content": "valid batch memo"},
                {"content": "   "},
                {"content": "bad\x01text"},
            ]
        )

        assert result == {"added": 1, "failed": 2}
        assert [memo["content"] for memo in api_store.list_all(limit=0)] == [
            "valid batch memo"
        ]

        export_file = test_db_path.parent / "batch-export.json"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), "json"),
            encoding="utf-8",
        )
        other = memo_api.MemoStore(data_file=test_db_path.parent / "batch-roundtrip.db")

        assert memo_api.import_memos(other, str(export_file), "json") == 1
        assert [memo["content"] for memo in other.list_all(limit=0)] == [
            "valid batch memo"
        ]

    def test_export_import_csv_round_trip_preserves_boundary_content(
        self, api_store, test_db_path
    ):
        boundary_text = 'line one, with comma\r\nline two with "quote" and 日本語 😀'
        long_text = "x" * 100_000
        api_store.add(
            boundary_text,
            tags=["boundary", "日本語"],
            category="notes",
            status="completed",
        )
        api_store.add(long_text, tags=["long"], category="notes", status="active")

        export_file = test_db_path.parent / "boundary-export.csv"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), "csv"),
            encoding="utf-8",
        )

        other = memo_api.MemoStore(data_file=test_db_path.parent / "csv-roundtrip.db")
        count = memo_api.import_memos(other, str(export_file), "csv")

        def comparable(store):
            return sorted(
                (m["content"], tuple(m["tags"]), m["category"], m["status"])
                for m in store.list_all(limit=0)
            )

        assert count == 2
        assert comparable(other) == comparable(api_store)

    def test_import_csv_round_trip_accepts_text_at_storage_maximum(
        self, api_store, test_db_path
    ):
        max_length = memo.SecurityValidator.MAX_TEXT_LENGTH
        long_text = "x" * max_length
        api_store.add(long_text, tags=["long"], category="notes", status="active")

        export_file = test_db_path.parent / "maximum-length-export.csv"
        export_file.write_text(
            memo_api.export_memos(api_store.list_all(limit=0), "csv"),
            encoding="utf-8",
        )

        other = memo_api.MemoStore(data_file=test_db_path.parent / "maximum-roundtrip.db")
        count = memo_api.import_memos(other, str(export_file), "csv")

        assert count == 1
        imported = other.list_all(limit=0)[0]
        assert imported["content"] == long_text
        assert imported["tags"] == ["long"]
        assert imported["category"] == "notes"
        assert imported["status"] == "active"

    def test_import_csv_text_over_storage_maximum_raises_validation_error_with_reason(
        self, api_store, test_db_path
    ):
        max_length = memo.SecurityValidator.MAX_TEXT_LENGTH
        import_file = test_db_path.parent / "over-maximum-import.csv"
        import_file.write_text(
            "text,tags,category,status\n"
            + "x" * (max_length + 1)
            + ",,,\n",
            encoding="utf-8",
        )

        with pytest.raises(memo_api.ValidationError) as exc_info:
            memo_api.import_memos(api_store, str(import_file), "csv")

        assert exc_info.value.message == "Invalid CSV import file"
        assert "field larger than field limit" in exc_info.value.details
        assert str(max_length) in exc_info.value.details
        assert api_store.list_all(limit=0) == []

    def test_import_json_skips_malformed_entries_without_partial_import(
        self, api_store, test_db_path
    ):
        payload = [
            {"text": "valid entry before malformed entries"},
            "a top-level string is not an entry",
            42,
            None,
            {"text": 42},
            {"text": None},
            {"text": "valid entry after malformed entries"},
        ]
        import_file = test_db_path.parent / "mixed-import.json"
        import_file.write_text(json.dumps(payload), encoding="utf-8")

        count = memo_api.import_memos(api_store, str(import_file), "json")

        assert count == 2
        contents = {memo["content"] for memo in api_store.list_all(limit=0)}
        assert contents == {
            "valid entry before malformed entries",
            "valid entry after malformed entries",
        }

    def test_import_json_normalizes_scalar_tags_and_invalid_field_types(
        self, api_store, test_db_path
    ):
        payload = [
            {
                "text": "entry with scalar tags",
                "tags": "scalar-tag",
                "category": 42,
                "status": None,
                "links": "not-a-list",
            },
            {
                "text": "entry with mixed tags",
                "tags": ["keep", 42, None, "also-keep"],
                "links": ["keep-link", 42],
            },
        ]
        import_file = test_db_path.parent / "field-normalization-import.json"
        import_file.write_text(json.dumps(payload), encoding="utf-8")

        count = memo_api.import_memos(
            api_store,
            str(import_file),
            "json",
            default_category="imported",
        )

        assert count == 2
        imported = {memo["content"]: memo for memo in api_store.list_all(limit=0)}
        scalar = imported["entry with scalar tags"]
        assert scalar["tags"] == ["scalar-tag"]
        assert scalar["category"] == "imported"
        assert scalar["status"] == "active"
        assert imported["entry with mixed tags"]["tags"] == ["keep", "also-keep"]

    def test_import_json_skips_entries_rejected_by_storage_validation(
        self, api_store, test_db_path
    ):
        payload = [
            {"text": "valid entry before invalid entries"},
            {"text": "   "},
            {"text": "contains a control character\x01"},
            {"text": "valid entry after invalid entries"},
        ]
        import_file = test_db_path.parent / "invalid-values-import.json"
        import_file.write_text(json.dumps(payload), encoding="utf-8")

        count = memo_api.import_memos(api_store, str(import_file), "json")

        assert count == 2
        contents = {memo["content"] for memo in api_store.list_all(limit=0)}
        assert contents == {
            "valid entry before invalid entries",
            "valid entry after invalid entries",
        }

    def test_import_csv_skips_entries_rejected_by_storage_validation(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "invalid-values-import.csv"
        import_file.write_text(
            "text,tags,category,status\n"
            "valid entry before invalid entries,,,\n"
            "   ,,,\n"
            "valid entry after invalid entries,,,\n",
            encoding="utf-8",
        )

        count = memo_api.import_memos(api_store, str(import_file), "csv")

        assert count == 2
        contents = {memo["content"] for memo in api_store.list_all(limit=0)}
        assert contents == {
            "valid entry before invalid entries",
            "valid entry after invalid entries",
        }

    def test_import_json_syntax_error_raises_validation_error(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "truncated-import.json"
        import_file.write_text('[{"text": "valid entry"', encoding="utf-8")

        with pytest.raises(memo_api.ValidationError) as exc_info:
            memo_api.import_memos(api_store, str(import_file), "json")

        assert exc_info.value.message == "Invalid JSON import file"
        assert "line 1" in exc_info.value.details
        assert api_store.list_all(limit=0) == []

    @pytest.mark.parametrize("payload", [{"text": "object root"}, "string root", 42, None])
    def test_import_json_non_list_root_raises_validation_error(
        self, api_store, test_db_path, payload
    ):
        import_file = test_db_path.parent / "wrong-root-import.json"
        import_file.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(memo_api.ValidationError) as exc_info:
            memo_api.import_memos(api_store, str(import_file), "json")

        assert exc_info.value.message == "Invalid JSON import file"
        assert "top-level JSON value must be an array" in exc_info.value.details
        assert api_store.list_all(limit=0) == []

    def test_import_csv_unclosed_quote_raises_validation_error(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "unclosed-quote-import.csv"
        import_file.write_text(
            "text,tags,category,status\n"
            '"unterminated,,,\n'
            "after,,,\n",
            encoding="utf-8",
        )

        with pytest.raises(memo_api.ValidationError) as exc_info:
            memo_api.import_memos(api_store, str(import_file), "csv")

        assert exc_info.value.message == "Invalid CSV import file"
        assert "near line 3" in exc_info.value.details
        assert api_store.list_all(limit=0) == []

    def test_import_csv_missing_optional_fields_use_defaults(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "missing-optional-fields-import.csv"
        import_file.write_text(
            "text,tags,category,status\n"
            "entry with missing optional fields\n",
            encoding="utf-8",
        )

        count = memo_api.import_memos(api_store, str(import_file), "csv")

        assert count == 1
        imported = api_store.list_all(limit=0)[0]
        assert imported["content"] == "entry with missing optional fields"
        assert imported["tags"] == []
        assert imported["category"] == "default"
        assert imported["status"] == "active"

    def test_import_csv_skips_rows_with_extra_fields(
        self, api_store, test_db_path
    ):
        import_file = test_db_path.parent / "extra-fields-import.csv"
        import_file.write_text(
            "text,tags,category,status\n"
            "valid entry before malformed row,,,\n"
            "malformed row,,,,extra\n"
            "valid entry after malformed row,,,\n",
            encoding="utf-8",
        )

        count = memo_api.import_memos(api_store, str(import_file), "csv")

        assert count == 2
        contents = {memo["content"] for memo in api_store.list_all(limit=0)}
        assert contents == {
            "valid entry before malformed row",
            "valid entry after malformed row",
        }

    def test_export_formats_exist(self, api_store):
        api_store.add("Format probe memo")
        memos = api_store.list_all(limit=0)
        for fmt in ("json", "csv", "md", "markdown", "html", "txt"):
            assert memo_api.export_memos(memos, fmt), fmt

    def test_stats_report_shape(self, api_store):
        api_store.add("Stats probe memo")
        stats = memo_api.generate_stats_report(api_store, 7)
        for key in (
            "generated",
            "period_days",
            "total_memos",
            "recent_memos",
            "avg_per_day",
            "categories",
            "tags",
            "statuses",
            "activity_by_hour",
            "activity_by_day",
        ):
            assert key in stats, key
        assert stats["total_memos"] == 1
        assert stats["period_days"] == 7
