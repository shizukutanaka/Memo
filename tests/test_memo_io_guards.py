"""Regression tests for the import/export guard audit (P-13 residuals).

Three residuals were measured on main e0d0120 and fixed:

1. export_memos' md/html/txt branches read memo["timestamp"],
   memo["text"] and (in html, unconditionally) memo["edited"], so a
   record in the core/search shape -- the keys memo_api guarantees
   (content/created_at/updated_at, no timestamp/text/edited) -- killed
   the whole export with a bare KeyError, while the csv/json branches
   already accepted both shapes.
2. A CSV file saved with a UTF-8 BOM (spreadsheet apps do this)
   imported as zero memos with no error: the first header parsed as
   "\ufefftext", so every row looked text-less.
3. The JSON import branch skipped non-object entries and entries
   without text via bare ``continue`` -- no log record at all, unlike
   the CSV branch and the branch's own duplicate/validation skips,
   which go through log_skipped_import.

One observation is pinned instead of changed: an unparseable
timestamp *value* still raises ValueError from the display exports.
That matches format_memo, and every store/import write path
canonicalizes timestamps, so the shape cannot arise from product
data.
"""

import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import memo_api

CORE_KEYS = {
    "id",
    "content",
    "category",
    "tags",
    "status",
    "priority",
    "created_at",
    "updated_at",
}


@pytest.fixture
def api_store(test_db_path, mock_home):
    return memo_api.MemoStore(data_file=test_db_path)


def _core_record(store):
    added = store.add("core shape probe", tags=["shape"], category="notes")
    full = store.get_by_id(added["id"])
    return {key: full[key] for key in CORE_KEYS}


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


@pytest.mark.parametrize("fmt", ["md", "markdown", "html", "txt"])
def test_export_display_formats_accept_core_shaped_records(api_store, fmt):
    record = _core_record(api_store)

    output = memo_api.export_memos([record], fmt)

    assert "core shape probe" in output


@pytest.mark.parametrize("fmt", ["md", "html", "txt"])
def test_export_display_formats_accept_records_without_edited_key(api_store, fmt):
    added = api_store.add("no edited key probe")
    full = api_store.get_by_id(added["id"])
    record = {key: value for key, value in full.items() if key != "edited"}

    output = memo_api.export_memos([record], fmt)

    assert "no edited key probe" in output


def test_export_html_shows_edited_date_from_updated_at(api_store):
    record = _core_record(api_store)

    output = memo_api.export_memos([record], "html")

    assert "(edited " in output


@pytest.mark.parametrize("fmt", ["md", "html", "txt"])
def test_export_display_formats_raise_on_unparseable_timestamp_value(
    api_store, fmt
):
    # Pinned observation: consistent with format_memo. Store and import
    # write paths canonicalize timestamps, so this shape cannot arise
    # from product data.
    record = _core_record(api_store)
    record["timestamp"] = "not-a-date"
    record["created_at"] = "not-a-date"

    with pytest.raises(ValueError):
        memo_api.export_memos([record], fmt)


def test_import_csv_with_utf8_bom_imports_rows(api_store, test_db_path):
    import_file = test_db_path.parent / "bom-import.csv"
    import_file.write_bytes(
        b"\xef\xbb\xbf"
        + "text,tags,category,status\nhello from a spreadsheet,,,\n".encode("utf-8")
    )

    count = memo_api.import_memos(api_store, str(import_file), "csv")

    assert count == 1
    assert [m["content"] for m in api_store.list_all(limit=0)] == [
        "hello from a spreadsheet"
    ]


def test_import_json_with_utf8_bom_imports_entries(api_store, test_db_path):
    import_file = test_db_path.parent / "bom-import.json"
    import_file.write_bytes(
        b"\xef\xbb\xbf" + json.dumps([{"text": "hello from a bom json"}]).encode("utf-8")
    )

    count = memo_api.import_memos(api_store, str(import_file), "json")

    assert count == 1
    assert [m["content"] for m in api_store.list_all(limit=0)] == [
        "hello from a bom json"
    ]


def test_import_json_logs_skipped_malformed_entries(api_store, test_db_path):
    import_file = test_db_path.parent / "mixed-import.json"
    import_file.write_text(
        json.dumps(
            [
                {"text": "valid entry"},
                "a top-level string is not an entry",
                {"no_text": True},
                {"text": "another valid entry"},
            ]
        ),
        encoding="utf-8",
    )
    capture = _Capture()
    api_store.logger.addHandler(capture)
    try:
        count = memo_api.import_memos(api_store, str(import_file), "json")
    finally:
        api_store.logger.removeHandler(capture)

    assert count == 2
    assert any(
        "JSON entry 2" in message and "not a memo object" in message
        for message in capture.messages
    )
    assert any(
        "JSON entry 3" in message and "no text field" in message
        for message in capture.messages
    )
