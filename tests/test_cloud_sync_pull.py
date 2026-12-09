"""Regression tests for pulling memos through cloud sync."""

import json
import logging
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from cloud_sync import (
    MAX_REMOTE_FILE_SIZE,
    CloudSyncManager,
    LocalSyncTarget,
    _RemoteReadError,
    create_local_sync,
)
from memo import MemoStore
from memo_performance import get_cache


@pytest.fixture
def store(test_db_path, mock_home):
    return MemoStore(data_file=test_db_path)


def write_remote_memo(
    sync_dir: Path,
    memo_id: str,
    content: str,
    updated_at: str = "2026-01-01T00:00:00+00:00",
) -> None:
    remote_dir = sync_dir / "memos"
    remote_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "id": memo_id,
        "content": content,
        "tags": ["sync"],
        "category": "remote",
        "status": "active",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": updated_at,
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


def test_restored_synced_memo_keeps_timestamp_tie_order_stable(store, temp_dir):
    sync_dir = temp_dir / "sync"
    memo_ids = ["order-tie-a", "order-tie-b", "order-tie-c", "order-tie-d"]
    for memo_id in memo_ids:
        write_remote_memo(sync_dir, memo_id, f"content {memo_id}")
    manager = create_local_sync(store, sync_dir)

    assert manager.pull() == (4, 4)
    before = [memo["id"] for memo in store.list_all(limit=0)]
    victim = before[1]

    (sync_dir / "memos" / f"{victim}.json").unlink()
    (sync_dir / "memos" / f"{victim}.tombstone").write_text(
        json.dumps({"id": victim, "deleted_at": "2026-01-02T00:00:00+00:00"}),
        encoding="utf-8",
    )
    manager.pull()

    write_remote_memo(
        sync_dir,
        victim,
        f"content {victim}",
        updated_at="2026-01-03T00:00:00+00:00",
    )
    manager.pull()

    after = [memo["id"] for memo in store.list_all(limit=0)]
    assert set(after) == set(before)
    assert after == before


def set_store_updated_at(store, memo_id: str, updated_at: str) -> None:
    conn = sqlite3.connect(str(store.db_path))
    conn.execute("UPDATE memos SET updated_at = ? WHERE id = ?", (updated_at, memo_id))
    conn.commit()
    conn.close()


class FailDownloadOnceTarget(LocalSyncTarget):
    def __init__(self, sync_dir: Path, failing_suffix: str):
        super().__init__(sync_dir)
        self.failing_suffix = failing_suffix
        self.failed = False

    def download_file(self, remote_path: str, local_path: Path) -> bool:
        if not self.failed and remote_path.endswith(self.failing_suffix):
            self.failed = True
            return False
        return super().download_file(remote_path, local_path)


def remote_memo_payload(memo_id: str, content: str, updated_at: str) -> dict:
    return {
        "id": memo_id,
        "content": content,
        "tags": ["sync"],
        "category": "remote",
        "status": "active",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": updated_at,
    }


def test_push_does_not_overwrite_remote_when_memo_read_is_interrupted(store, temp_dir):
    remote_dir = temp_dir / "remote"
    memo = store.add("local older edit")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_file.parent.mkdir(parents=True, exist_ok=True)
    remote_file.write_text(
        json.dumps(
            remote_memo_payload(
                memo_id, "remote newer edit", "2026-01-02T00:00:00+00:00"
            )
        ),
        encoding="utf-8",
    )

    manager = CloudSyncManager(
        store, FailDownloadOnceTarget(remote_dir, ".json"), temp_dir / "sync-state"
    )

    assert manager.push() == (0, 0)
    assert manager.push() == (0, 0)

    pushed_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    assert pushed_memo["content"] == "remote newer edit"
    assert pushed_memo["updated_at"] == "2026-01-02T00:00:00+00:00"


def test_push_does_not_resurrect_memo_when_tombstone_read_is_interrupted(store, temp_dir):
    remote_dir = temp_dir / "remote"
    memo = store.add("locally stale memo")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")

    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.parent.mkdir(parents=True, exist_ok=True)
    tombstone_file.write_text(
        json.dumps({"id": memo_id, "deleted_at": "2026-01-02T00:00:00+00:00"}),
        encoding="utf-8",
    )

    manager = CloudSyncManager(
        store, FailDownloadOnceTarget(remote_dir, ".tombstone"), temp_dir / "sync-state"
    )

    assert manager.push() == (0, 0)
    assert manager.push() == (0, 0)
    assert not (remote_dir / "memos" / f"{memo_id}.json").exists()
    assert tombstone_file.exists()


def test_interrupted_memo_read_does_not_complete_delete_early(store, temp_dir):
    remote_dir = temp_dir / "remote"
    state_dir = temp_dir / "sync-state"
    manager = CloudSyncManager(store, LocalSyncTarget(remote_dir), state_dir)
    memo = store.add("memo deleted locally")
    memo_id = memo["id"]
    assert manager.push() == (1, 0)
    assert store.delete(memo_id) is True

    interrupted_manager = CloudSyncManager(
        store, FailDownloadOnceTarget(remote_dir, ".json"), state_dir
    )

    assert interrupted_manager.push() == (0, 0)
    assert memo_id in store._get_memo_deletions()
    assert (remote_dir / "memos" / f"{memo_id}.json").exists()
    assert not (remote_dir / "memos" / f"{memo_id}.tombstone").exists()

    assert manager.push() == (0, 1)
    assert memo_id not in store._get_memo_deletions()
    assert not (remote_dir / "memos" / f"{memo_id}.json").exists()
    assert (remote_dir / "memos" / f"{memo_id}.tombstone").exists()


def test_pull_does_not_ignore_tombstone_when_read_is_interrupted(store, temp_dir):
    remote_dir = temp_dir / "remote"
    memo = store.add("memo deleted remotely")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")
    get_cache().invalidate()

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_file.parent.mkdir(parents=True, exist_ok=True)
    remote_file.write_text(
        json.dumps(
            remote_memo_payload(
                memo_id, "stale remote memo", "2026-01-01T00:00:00+00:00"
            )
        ),
        encoding="utf-8",
    )
    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.write_text(
        json.dumps({"id": memo_id, "deleted_at": "2026-01-02T00:00:00+00:00"}),
        encoding="utf-8",
    )

    interrupted_manager = CloudSyncManager(
        store, FailDownloadOnceTarget(remote_dir, ".tombstone"), temp_dir / "sync-state"
    )

    assert interrupted_manager.pull() == (0, 0)
    assert store.get_by_id(memo_id) is not None

    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    assert manager.pull() == (1, 1)
    assert store.get_by_id(memo_id) is None


def test_push_does_not_overwrite_partial_remote_memo_from_interrupted_write(store, temp_dir):
    remote_dir = temp_dir / "remote"
    memo = store.add("local older edit")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_file.parent.mkdir(parents=True, exist_ok=True)
    complete_payload = json.dumps(
        remote_memo_payload(
            memo_id, "remote newer edit", "2026-01-02T00:00:00+00:00"
        )
    )
    partial_payload = complete_payload[: len(complete_payload) // 2]
    remote_file.write_text(partial_payload, encoding="utf-8")

    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )

    assert manager.push() == (0, 0)
    assert remote_file.read_text(encoding="utf-8") == partial_payload


def test_push_does_not_resurrect_memo_with_partial_tombstone_from_interrupted_write(
    store, temp_dir
):
    remote_dir = temp_dir / "remote"
    memo = store.add("locally stale memo")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")

    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.parent.mkdir(parents=True, exist_ok=True)
    complete_payload = json.dumps(
        {"id": memo_id, "deleted_at": "2026-01-02T00:00:00+00:00"}
    )
    partial_payload = complete_payload[: len(complete_payload) // 2]
    tombstone_file.write_text(partial_payload, encoding="utf-8")

    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )

    assert manager.push() == (0, 0)
    assert not (remote_dir / "memos" / f"{memo_id}.json").exists()
    assert tombstone_file.read_text(encoding="utf-8") == partial_payload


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


def test_pull_applies_newer_remote_edit_to_existing_memo(store, temp_dir):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo = store.add("base")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")
    get_cache().invalidate()
    assert manager.push() == (1, 0)

    remote_file = remote_dir / "memos" / f"{memo_id}.json"
    remote_memo = json.loads(remote_file.read_text(encoding="utf-8"))
    remote_memo.update(
        {
            "content": "remote edit",
            "tags": ["remote", "winner"],
            "category": "synced",
            "status": "completed",
            "updated_at": "2026-01-02T00:00:00+00:00",
        }
    )
    remote_file.write_text(json.dumps(remote_memo), encoding="utf-8")

    get_cache().invalidate()
    assert manager.pull() == (1, 1)

    local_memo = store.get_by_id(memo_id)
    assert local_memo["content"] == "remote edit"
    assert local_memo["tags"] == ["remote", "winner"]
    assert local_memo["category"] == "synced"
    assert local_memo["status"] == "completed"
    assert local_memo["updated_at"] == "2026-01-02T00:00:00+00:00"
    assert manager.push() == (0, 0)


def test_simultaneous_edits_converge_to_newer_remote_version(store, temp_dir, mock_home):
    remote_dir = temp_dir / "remote"
    manager_a = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-a"
    )
    memo = store.add("base")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")
    get_cache().invalidate()
    assert manager_a.push() == (1, 0)

    other_store = MemoStore(data_file=temp_dir / "other.db")
    get_cache().invalidate()
    manager_b = CloudSyncManager(
        other_store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-b"
    )
    assert manager_b.pull() == (1, 1)

    get_cache().invalidate()
    store.edit(memo_id, "edit-A")
    set_store_updated_at(store, memo_id, "2026-01-02T00:00:00+00:00")
    get_cache().invalidate()
    other_store.edit(memo_id, "edit-B")
    set_store_updated_at(other_store, memo_id, "2026-01-03T00:00:00+00:00")

    get_cache().invalidate()
    assert manager_a.push() == (1, 0)
    get_cache().invalidate()
    assert manager_b.push() == (1, 0)
    get_cache().invalidate()
    assert manager_a.pull() == (1, 1)

    assert store.get_by_id(memo_id)["content"] == "edit-B"
    get_cache().invalidate()
    assert other_store.get_by_id(memo_id)["content"] == "edit-B"
    pushed_memo = json.loads(
        (remote_dir / "memos" / f"{memo_id}.json").read_text(encoding="utf-8")
    )
    assert pushed_memo["content"] == "edit-B"
    assert pushed_memo["updated_at"] == "2026-01-03T00:00:00+00:00"


@pytest.mark.parametrize("first_pusher", ["a", "b"])
def test_simultaneous_edits_with_same_timestamp_converge_deterministically(
    store, temp_dir, mock_home, first_pusher
):
    remote_dir = temp_dir / "remote"
    manager_a = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-a"
    )
    memo = store.add("base")
    memo_id = memo["id"]
    set_store_updated_at(store, memo_id, "2026-01-01T00:00:00+00:00")
    get_cache().invalidate()
    assert manager_a.push() == (1, 0)

    other_store = MemoStore(data_file=temp_dir / "other.db")
    get_cache().invalidate()
    manager_b = CloudSyncManager(
        other_store, LocalSyncTarget(remote_dir), temp_dir / "sync-state-b"
    )
    assert manager_b.pull() == (1, 1)

    same_edit_time = "2026-01-02T00:00:00+00:00"
    get_cache().invalidate()
    store.edit(memo_id, "edit-A")
    set_store_updated_at(store, memo_id, same_edit_time)
    get_cache().invalidate()
    other_store.edit(memo_id, "edit-B")
    set_store_updated_at(other_store, memo_id, same_edit_time)

    managers = {"a": manager_a, "b": manager_b}
    second_pusher = "b" if first_pusher == "a" else "a"
    get_cache().invalidate()
    managers[first_pusher].push()
    get_cache().invalidate()
    managers[second_pusher].push()
    get_cache().invalidate()
    manager_a.pull()
    get_cache().invalidate()
    manager_b.pull()

    get_cache().invalidate()
    assert store.get_by_id(memo_id)["content"] == "edit-B"
    get_cache().invalidate()
    assert other_store.get_by_id(memo_id)["content"] == "edit-B"
    pushed_memo = json.loads(
        (remote_dir / "memos" / f"{memo_id}.json").read_text(encoding="utf-8")
    )
    assert pushed_memo["content"] == "edit-B"
    assert pushed_memo["updated_at"] == same_edit_time


def write_padded_remote_memo(sync_dir: Path, memo_id: str, total_size: int) -> None:
    """Write a valid remote memo JSON whose file size is exactly total_size."""
    remote_dir = sync_dir / "memos"
    remote_dir.mkdir(parents=True, exist_ok=True)
    payload = remote_memo_payload(memo_id, "small content", "2026-01-01T00:00:00+00:00")
    payload["padding"] = ""
    base_size = len(json.dumps(payload).encode("utf-8"))
    payload["padding"] = "x" * (total_size - base_size)
    text = json.dumps(payload)
    assert len(text.encode("utf-8")) == total_size
    (remote_dir / f"{memo_id}.json").write_text(text, encoding="utf-8")


def test_pull_skips_oversized_remote_memo_file(store, temp_dir):
    sync_dir = temp_dir / "sync"
    write_padded_remote_memo(sync_dir, "oversized-memo", MAX_REMOTE_FILE_SIZE + 1)
    manager = create_local_sync(store, sync_dir)

    assert manager.pull() == (0, 0)
    assert store.get_by_id("oversized-memo") is None
    assert not (sync_dir / "oversized-memo.json").exists()


def test_pull_accepts_remote_memo_at_size_limit(store, temp_dir):
    sync_dir = temp_dir / "sync"
    write_padded_remote_memo(sync_dir, "at-limit-memo", MAX_REMOTE_FILE_SIZE)
    manager = create_local_sync(store, sync_dir)

    assert manager.pull() == (1, 1)
    assert store.get_by_id("at-limit-memo")["content"] == "small content"


def test_pull_does_not_apply_oversized_tombstone(store, temp_dir):
    remote_dir = temp_dir / "remote"
    manager = CloudSyncManager(
        store, LocalSyncTarget(remote_dir), temp_dir / "sync-state"
    )
    memo = store.add("memo deleted remotely")
    memo_id = memo["id"]

    tombstone = {"id": memo_id, "deleted_at": "2027-01-01T00:00:00+00:00", "padding": ""}
    base_size = len(json.dumps(tombstone).encode("utf-8"))
    tombstone["padding"] = "y" * (MAX_REMOTE_FILE_SIZE + 1 - base_size)
    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.parent.mkdir(parents=True, exist_ok=True)
    tombstone_file.write_text(json.dumps(tombstone), encoding="utf-8")

    assert manager.pull() == (0, 0)
    assert store.get_by_id(memo_id) is not None


class UnboundedDownloadTarget(LocalSyncTarget):
    """A target that copies fetched files without any size bound."""

    def download_file(self, remote_path: str, local_path: Path) -> bool:
        remote_full_path = self.sync_dir / remote_path.lstrip("/")
        if not remote_full_path.exists():
            return False
        local_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(remote_full_path, local_path)
        return True


def test_pull_enforces_limit_when_target_download_is_unbounded(store, temp_dir, caplog):
    remote_dir = temp_dir / "remote"
    write_padded_remote_memo(remote_dir, "oversized-memo", MAX_REMOTE_FILE_SIZE + 1)
    manager = CloudSyncManager(
        store, UnboundedDownloadTarget(remote_dir), temp_dir / "sync-state"
    )

    with caplog.at_level(logging.ERROR, logger="cloud_sync"):
        assert manager.pull() == (0, 0)

    assert store.get_by_id("oversized-memo") is None
    assert "Skipping oversized remote memo file" in caplog.text
    assert not (temp_dir / "sync-state" / "oversized-memo.json").exists()


class UnderreportingMetadataTarget(UnboundedDownloadTarget):
    """A target whose metadata reports a size of 0 for every file."""

    def get_file_metadata(self, remote_path: str):
        metadata = super().get_file_metadata(remote_path)
        if metadata is not None:
            metadata = dict(metadata, size=0)
        return metadata


def test_remote_json_read_rejects_download_larger_than_reported_size(store, temp_dir):
    remote_dir = temp_dir / "remote"
    memo_id = "oversized-tombstone"
    tombstone = {"id": memo_id, "deleted_at": "2027-01-01T00:00:00+00:00", "padding": ""}
    base_size = len(json.dumps(tombstone).encode("utf-8"))
    tombstone["padding"] = "y" * (MAX_REMOTE_FILE_SIZE + 1 - base_size)
    tombstone_file = remote_dir / "memos" / f"{memo_id}.tombstone"
    tombstone_file.parent.mkdir(parents=True, exist_ok=True)
    tombstone_file.write_text(json.dumps(tombstone), encoding="utf-8")

    manager = CloudSyncManager(
        store, UnderreportingMetadataTarget(remote_dir), temp_dir / "sync-state"
    )

    with pytest.raises(_RemoteReadError, match="too large"):
        manager._read_remote_tombstone(memo_id)
