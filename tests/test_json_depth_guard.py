"""Regression tests for the JSON container-depth guard."""

import json
import logging
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import memo_json
from cloud_sync import CloudSyncManager, LocalSyncTarget, _RemoteReadError
from config import validate_config_file
from delta_sync import DeltaCompression
from memo import MemoStore
from memo_api import import_memos
from memo_errors import ValidationError


def nested_arrays(depth: int) -> str:
    return "[" * depth + "0" + "]" * depth


def test_depth_guard_accepts_document_exactly_at_limit():
    assert memo_json.loads(nested_arrays(memo_json.MAX_JSON_DEPTH)) is not None


def test_depth_guard_rejects_one_level_past_limit_with_reason():
    with pytest.raises(json.JSONDecodeError) as caught:
        memo_json.loads(nested_arrays(memo_json.MAX_JSON_DEPTH + 1))

    assert caught.value.msg == (f"JSON nesting depth exceeds limit of {memo_json.MAX_JSON_DEPTH}")


def test_depth_guard_ignores_brackets_inside_strings_and_escapes():
    payload = {"text": '[[[not nested \\" either]]]', "tags": ["a"]}

    assert memo_json.loads(json.dumps(payload), max_depth=2) == payload


def test_depth_guard_scans_bytes_before_decoding():
    payload = {"text": "日本語 [not nesting]", "tags": ["a"]}
    encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    assert memo_json.loads(encoded, max_depth=2) == payload


@pytest.fixture
def api_store(test_db_path, mock_home):
    return MemoStore(data_file=test_db_path)


def deep_import_payload() -> str:
    # The import document's top-level array adds one level, so a nested
    # 64-deep array inside it reaches depth 65.
    return "[" + nested_arrays(memo_json.MAX_JSON_DEPTH) + "]"


def test_import_json_rejects_deep_nesting_with_reason(api_store, test_db_path):
    import_file = test_db_path.parent / "deep-import.json"
    import_file.write_text(deep_import_payload(), encoding="utf-8")

    with pytest.raises(ValidationError) as caught:
        import_memos(api_store, str(import_file), "json")

    assert f"JSON nesting depth exceeds limit of {memo_json.MAX_JSON_DEPTH}" in caught.value.details
    assert api_store.list_all(limit=0) == []


def test_delta_decompress_rejects_deep_nesting_with_reason(caplog):
    compressed = zlib.compress(deep_import_payload().encode("utf-8"), level=9)

    with caplog.at_level(logging.ERROR, logger="delta_sync"):
        assert DeltaCompression.decompress_deltas(compressed) == []

    assert f"JSON nesting depth exceeds limit of {memo_json.MAX_JSON_DEPTH}" in caplog.text


def test_remote_sync_json_rejects_deep_nesting_with_reason(test_db_path, mock_home, temp_dir):
    store = MemoStore(data_file=test_db_path)
    remote_dir = temp_dir / "remote"
    memo_id = "deep-remote"
    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.parent.mkdir(parents=True)
    tombstone_file.write_text(nested_arrays(memo_json.MAX_JSON_DEPTH + 1), encoding="utf-8")
    manager = CloudSyncManager(store, LocalSyncTarget(remote_dir), temp_dir / "sync-state")

    with pytest.raises(
        _RemoteReadError,
        match=f"JSON nesting depth exceeds limit of {memo_json.MAX_JSON_DEPTH}",
    ):
        manager._read_remote_tombstone(memo_id)


def test_config_validation_rejects_deep_nesting_with_reason(temp_dir, capsys):
    config_file = temp_dir / "config.json"
    config_file.write_text(nested_arrays(memo_json.MAX_JSON_DEPTH + 1), encoding="utf-8")

    assert validate_config_file(config_file) is False
    assert (
        f"JSON nesting depth exceeds limit of {memo_json.MAX_JSON_DEPTH}" in capsys.readouterr().out
    )
