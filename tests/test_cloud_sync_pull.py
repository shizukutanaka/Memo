"""Regression tests for pulling memos through cloud sync."""

import json
import logging
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from cloud_sync import CloudSyncManager, LocalSyncTarget, create_local_sync
from memo import MemoStore
from memo_performance import get_cache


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


def set_store_updated_at(store, memo_id: str, updated_at: str) -> None:
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE memos SET updated_at = ? WHERE id = ?", (updated_at, memo_id))
    conn.commit()
    conn.close()


def test_push_does_not_overwrite_newer_remote_edit(store, temp_dir, caplog):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo = store.add("base")
    memo_id = memo["id"]
    assert manager.push() == (1, 0)

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    remote_memo["content"] = "remote newer edit"
    remote_memo["updated_at"] = "2026-01-02T00:00:00+00:00"
    remote_file.write_text(json.dumps(remote_memo), encoding="utf-8")

    store.edit(memo_id, "local older edit")
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")

    with caplog.at_level(logging.WARNING, logger="cloud_sync"):
        assert manager.push() == (0, 0)

    assert "remote version is newer" in caplog.text
    pushed_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    assert pushed_memo["content"] == "remote newer edit"
    assert pushed_memo["updated_at"] == "2026-01-02T00:00:00+00:00"


def test_push_uploads_local_edit_when_it_is_newer_than_remote(store, temp_dir):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo = store.add("base")
    memo_id = memo["id"]
    assert manager.push() == (1, 0)

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    remote_memo["content"] = "remote older edit"
    remote_memo["updated_at"] = "2026-01-01T00:00:00+00:00"
    remote_file.write_text(json.dumps(remote_memo), encoding="utf-8")

    store.edit(memo_id, "local newer edit")
    set_store_updated_at(store, memo_id, "2026-01-02T00:00:00+00:00")

    assert manager.push() == (1, 0)

    pushed_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    assert pushed_memo["content"] == "local newer edit"
    assert pushed_memo["updated_at"] == "2026-01-02T00:00:00+00:00"


def test_push_propagates_local_delete_and_pull_does_not_resurrect(store, temp_dir):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo = store.add("memo deleted locally")
    memo_id = memo["id"]
    assert manager.push() == (1, 0)

    assert store.delete(memo_id) is True
    assert manager.push() == (0, 1)

    remote_memo_file = remote_dir / "memos" / f"{memo_id}.json"
    assert not remote_memo_file.exists()
    assert (remote_dir / "memos" / f"{memo_id}.tombstone").exists()

    assert manager.pull() == (0, 0)
    assert store.get_by_id(memo_id) is None


def test_delete_propagates_to_second_client_without_resurrection(store, temp_dir, mock_home):
    remote_dir = temp_dir / "remote"
    manager_a = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-a"
    )
    memo = store.add("shared memo")
    memo_id = memo["id"]
    assert manager_a.push() == (1, 0)

    other_store = MemoStore(data_file=temp_dir / "other.db")
    get_cache().invalidate()
    manager_b = CloudSyncManager(
        other_store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-b"
    )
    assert manager_b.pull() == (1, 1)
    assert other_store.get_by_id(memo_id) is not None

    assert store.delete(memo_id) is True
    assert manager_a.push() == (0, 1)

    assert manager_b.push() == (0, 0)
    assert manager_b.pull() == (0, 1)
    assert other_store.get_by_id(memo_id) is None
    assert not (remote_dir / "memos" / f"{memo_id}.json").exists()


def test_newer_local_edit_survives_remote_deletion(store, temp_dir, mock_home):
    remote_dir = temp_dir / "remote"
    manager_a = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-a"
    )
    memo = store.add("shared memo")
    memo_id = memo["id"]
    assert manager_a.push() == (1, 0)

    other_store = MemoStore(data_file=temp_dir / "other.db")
    get_cache().invalidate()
    manager_b = CloudSyncManager(
        other_store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-b"
    )
    assert manager_b.pull() == (1, 1)

    assert store.delete(memo_id) is True
    assert manager_a.push() == (0, 1)

    get_cache().invalidate()
    other_store.edit(memo_id, "edited after remote delete")
    set_store_updated_at(other_store, memo_id, "2027-01-01T00:00:00+00:00")
    get_cache().invalidate()
    assert manager_b.push() == (1, 0)

    remote_memo_file = remote_dir / "memos" / f"{memo_id}.json"
    assert remote_memo_file.exists()
    assert not (remote_dir / "memos" / f"{memo_id}.tombstone").exists()
    pushed_memo = json.loads(remote_memo_file.read_text(encoding="utf-8"))
    assert pushed_memo["content"] == "edited after remote delete"

    assert manager_b.pull() == (1, 0)
    assert other_store.get_by_id(memo_id)["content"] == "edited after remote delete"


def test_initial_push_syncs_more_than_one_thousand_local_memos(store, temp_dir):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo_count = 1001
    result = store.add_batch(
        [{"content": f"bulk memo {index}"} for index in range(memo_count)],
        optimize_after=False,
    )
    assert result == {"added": memo_count, "failed": 0}

    assert manager.push() == (memo_count, 0)

    remote_files = list((remote_dir / "memos").glob("*.json"))
    assert len(remote_files) == memo_count
