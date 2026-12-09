"""Regression tests for backup restore size bounds.

Restore extracts archive members to disk, so a crafted archive can expand
to far more than its on-disk size. These tests pin the per-member and
total extraction limits, and the BackupManager helper methods restore
relies on (they were previously defined on the wrong class, which made
BackupManager impossible to instantiate at all).
"""

import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from backup import (
    MAX_RESTORE_MEMBER_SIZE,
    MAX_RESTORE_TOTAL_SIZE,
    BackupManager,
    SyncManager,
)


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_archive(manager: BackupManager, name: str, members: dict) -> Path:
    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member_name, data in members.items():
            zf.writestr(member_name, data)
    return archive


def test_backup_manager_and_sync_manager_instantiate(temp_dir):
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    manager = BackupManager(data_dir)
    assert manager.backup_dir.exists()
    # SyncManager builds a BackupManager internally; both were broken while
    # _setup_logger/_write_atomic_file/_is_within_directory sat on the
    # wrong class.
    assert SyncManager(data_dir).backup_manager is not None


def test_restore_refuses_member_over_size_limit(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager, "bomb", {"memos.json": b"\x00" * (MAX_RESTORE_MEMBER_SIZE + 1)}
    )

    assert manager.restore_backup("bomb") is False
    assert not (manager.data_dir / "memos.json").exists()


def test_restore_refuses_when_total_would_exceed_limit(temp_dir):
    manager = make_manager(temp_dir)
    member_size = MAX_RESTORE_TOTAL_SIZE // 4 + 1
    members = {f"part{i}.json": b"\x00" * member_size for i in range(4)}
    write_archive(manager, "multi", members)

    assert manager.restore_backup("multi") is False


def test_restore_accepts_member_at_size_limit(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager, "at-limit", {"memos.json": b"\x00" * MAX_RESTORE_MEMBER_SIZE}
    )

    assert manager.restore_backup("at-limit") is True
    extracted = manager.data_dir / "memos.json"
    assert extracted.exists()
    assert extracted.stat().st_size == MAX_RESTORE_MEMBER_SIZE


def test_create_and_restore_round_trip(temp_dir):
    manager = make_manager(temp_dir)
    data_file = manager.data_dir / "memos.json"
    data_file.write_text('[{"id": "1", "content": "hello"}]', encoding="utf-8")

    manager.create_backup("legit")
    data_file.write_text("[]", encoding="utf-8")

    assert manager.restore_backup("legit") is True
    assert "hello" in data_file.read_text(encoding="utf-8")
