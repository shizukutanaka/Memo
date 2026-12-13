"""Regression tests for bounded and validated delta decompression.

Compressed deltas arrive from a sync peer, so their expanded size and
per-entry shape cannot be trusted. Expansion must be counted while
streaming and rejected past MAX_DECOMPRESSED_SIZE, while malformed
entries must be skipped without discarding valid entries around them.
"""

import json
import logging
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import delta_sync
from delta_sync import DeltaCompression, DeltaEntry


def compress_payload(payload) -> bytes:
    return zlib.compress(json.dumps(payload).encode(), level=9)


def valid_entry(memo_id: str = "memo-1", timestamp: float = 123.5) -> dict:
    return {
        "memo_id": memo_id,
        "operation": "update",
        "data": {"content": f"content for {memo_id}"},
        "timestamp": timestamp,
    }


def test_compress_decompress_round_trip_is_unchanged():
    deltas = [
        DeltaEntry(
            "memo-one",
            DeltaEntry.OPERATION_CREATE,
            {"content": "first", "tags": ["a"]},
            100.25,
        ),
        DeltaEntry(
            "memo-two",
            DeltaEntry.OPERATION_DELETE,
            {},
            200.5,
        ),
    ]

    restored = DeltaCompression.decompress_deltas(
        DeltaCompression.compress_deltas(deltas)
    )

    assert [entry.to_dict() for entry in restored] == [
        entry.to_dict() for entry in deltas
    ]


def test_decompress_refuses_expansion_over_limit(monkeypatch, caplog):
    monkeypatch.setattr(delta_sync, "MAX_DECOMPRESSED_SIZE", 1024)
    entries = [valid_entry(f"memo-{index}") for index in range(100)]
    compressed = compress_payload(entries)
    assert len(compressed) < 1024
    assert len(json.dumps(entries).encode()) > 1024

    with caplog.at_level(logging.ERROR, logger="delta_sync"):
        assert DeltaCompression.decompress_deltas(compressed) == []

    assert "1024" in caplog.text


def test_decompress_accepts_expansion_exactly_at_limit(monkeypatch):
    entry = valid_entry("exact-limit", 3.25)
    exact_size = len(json.dumps([entry]).encode())
    monkeypatch.setattr(delta_sync, "MAX_DECOMPRESSED_SIZE", exact_size)

    restored = DeltaCompression.decompress_deltas(compress_payload([entry]))

    assert [item.to_dict() for item in restored] == [entry]


def test_malformed_elements_are_skipped_without_losing_valid_entries(caplog):
    first = valid_entry("valid-first", 1.0)
    second = valid_entry("valid-second", 2.0)
    bad_operation = valid_entry("bad-operation", 1.5)
    bad_operation["operation"] = 3
    bad_data = valid_entry("bad-data", 1.5)
    bad_data["data"] = ["not", "a", "dict"]
    bad_id_type = valid_entry("bad-id-type", 1.5)
    bad_id_type["memo_id"] = 7
    payload = [
        first,
        {"operation": "update", "data": {}, "timestamp": 1.5},
        "not-a-dict",
        bad_operation,
        bad_data,
        bad_id_type,
        second,
    ]

    with caplog.at_level(logging.WARNING, logger="delta_sync"):
        restored = DeltaCompression.decompress_deltas(compress_payload(payload))

    assert [entry.to_dict() for entry in restored] == [first, second]
    assert "Skipping invalid delta entry" in caplog.text


def test_invalid_timestamp_elements_are_skipped(caplog):
    valid = valid_entry("valid-timestamp", 10.0)
    payload = [valid]
    for bad_timestamp in ("abc", float("nan"), float("inf"), True):
        bad = valid_entry(f"bad-{len(payload)}", 20.0)
        bad["timestamp"] = bad_timestamp
        payload.append(bad)

    with caplog.at_level(logging.WARNING, logger="delta_sync"):
        restored = DeltaCompression.decompress_deltas(compress_payload(payload))

    assert [entry.to_dict() for entry in restored] == [valid]


def test_non_list_top_level_is_rejected(caplog):
    with caplog.at_level(logging.ERROR, logger="delta_sync"):
        assert DeltaCompression.decompress_deltas(
            compress_payload({"memo_id": "not-a-list"})
        ) == []

    assert "not a list" in caplog.text
