"""Regression tests for pulling memos through cloud sync."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from cloud_sync import create_local_sync
from memo import MemoStore


@pytest.fixture
def store(test_db_path, mock_home):
    return MemoStore(data_file=test_db_path)


def write_remote_memo(sync_dir: Path, memo_id: str, content: str) -> None:
    remote_dir = sync_dir / "memos"
    remote_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": memo_id,
        "content": content,
        "tags": ["sync"],
        "category": "remote",
        "status": "active",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    (remote_dir / f"{memo_id}.json").write_text(
        json.dumps(payload), encoding="utf-8"
    )


def test_pulling_same_remote_memo_twice_does_not_duplicate_it(store, temp_dir):
    sync_dir = temp_dir / "sync"
    remote_id = "remote-memo-fixed-id"
    write_remote_memo(sync_dir, remote_id, "synced memo")
    manager = create_local_sync(store, sync_dir)

    assert manager.pull() == (1, 1)
    assert manager.pull() == (1, 0)

    memos = store.list_all(limit=0)
    assert len(memos) == 1
    assert memos[0]["id"] == remote_id
    assert memos[0]["content"] == "synced memo"


def test_same_content_under_different_remote_ids_stays_distinct(store, temp_dir):
    sync_dir = temp_dir / "sync"
    write_remote_memo(sync_dir, "remote-memo-one", "same body")
    write_remote_memo(sync_dir, "remote-memo-two", "same body")
    manager = create_local_sync(store, sync_dir)

    assert manager.pull() == (2, 2)

    memos = store.list_all(limit=0)
    assert len(memos) == 2
    assert {memo["id"] for memo in memos} == {"remote-memo-one", "remote-memo-two"}
    assert [memo["content"] for memo in memos] == ["same body", "same body"]
