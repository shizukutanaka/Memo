"""Regression tests: list_backups must survive a crafted "created".

list_backups used to pass metadata's raw "created" value straight
into the returned entries and sort on it. One backup whose
backup_metadata.json carried a missing, null, numeric, boolean,
list/dict, or non-ISO-string "created" broke the whole listing:

- missing / null / empty-list values reached the sort key as
  None / [] and raised TypeError against the normal string keys;
- numeric / bool / list / dict values raised TypeError inside
  datetime.fromisoformat, which the per-file guard (ValueError only)
  did not catch, so the exception escaped list_backups entirely;
- a non-ISO string was used as its own sort key and could outrank
  real ISO timestamps.

Unparseable creation times now normalize to None (unknown). The
sort keys on "" for unknown entries — the slot legacy backups
without metadata already occupied — so undated backups land at the
end of the newest-first listing instead of crashing it or posing
as the newest backup.
"""

import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from backup import BackupManager

NORMAL_CREATED = "2026-01-02T03:04:05+00:00"
OLDER_CREATED = "2025-06-01T00:00:00+00:00"

BAD_CREATED_VALUES = [
    None,  # explicit null
    1767222245,  # numeric (epoch-style)
    1767222245.5,  # float
    True,  # boolean
    "not-a-date",  # non-ISO string
    "",  # empty string
    ["2026-01-01"],  # list
    [],  # empty list
    {"t": 1},  # dict
]


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_backup(manager: BackupManager, name: str, metadata) -> Path:
    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", b"{}")
        if metadata is not None:
            zf.writestr("backup_metadata.json", json.dumps(metadata))
    return archive


def metadata_with(created_marker, include_created=True) -> dict:
    metadata = {"files": []}
    if include_created:
        metadata["created"] = created_marker
    return metadata


@pytest.mark.parametrize("bad_value", BAD_CREATED_VALUES)
def test_bad_created_alone_does_not_crash(temp_dir, bad_value):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", metadata_with(bad_value))

    backups = manager.list_backups()

    assert [b["name"] for b in backups] == ["case"]
    assert backups[0]["created"] is None


def test_missing_created_key_does_not_crash(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", metadata_with(None, include_created=False))

    backups = manager.list_backups()

    assert [b["name"] for b in backups] == ["case"]
    assert backups[0]["created"] is None


@pytest.mark.parametrize("bad_value", BAD_CREATED_VALUES)
def test_bad_created_does_not_break_listing_or_order(temp_dir, bad_value):
    manager = make_manager(temp_dir)
    write_backup(manager, "newer", metadata_with(NORMAL_CREATED))
    write_backup(manager, "older", metadata_with(OLDER_CREATED))
    write_backup(manager, "case", metadata_with(bad_value))

    backups = manager.list_backups()

    # Newest first, the undated entry last — never first.
    assert [b["name"] for b in backups] == ["newer", "older", "case"]
    assert backups[0]["created"] == NORMAL_CREATED
    assert backups[1]["created"] == OLDER_CREATED
    assert backups[2]["created"] is None


def test_undated_and_legacy_entries_share_the_end_slot(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "dated", metadata_with(NORMAL_CREATED))
    write_backup(manager, "undated", metadata_with(None, include_created=False))
    # Legacy backup: no backup_metadata.json member at all.
    write_backup(manager, "legacy", None)

    backups = manager.list_backups()

    assert backups[0]["name"] == "dated"
    assert {b["name"] for b in backups[1:]} == {"undated", "legacy"}
    assert all(b.get("created") is None for b in backups[1:])


def test_valid_created_forms_still_parse(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "full", metadata_with(NORMAL_CREATED))
    write_backup(manager, "dateonly", metadata_with("2025-12-31"))

    backups = manager.list_backups()

    assert [b["name"] for b in backups] == ["full", "dateonly"]
    assert backups[0]["created"] == NORMAL_CREATED
    assert backups[1]["created"] == "2025-12-31T00:00:00"


def test_cleanup_removes_undated_before_dated(temp_dir):
    """The end slot means cleanup_old_backups retires undated entries
    first — the same treatment legacy no-metadata backups already get,
    and the safe direction: an unverifiable date is never kept as if
    it were the newest backup."""
    manager = make_manager(temp_dir)
    write_backup(manager, "newer", metadata_with(NORMAL_CREATED))
    write_backup(manager, "older", metadata_with(OLDER_CREATED))
    undated_path = write_backup(
        manager, "case", metadata_with(None, include_created=False)
    )

    removed = manager.cleanup_old_backups(keep_count=2)

    assert removed == 1
    assert not undated_path.exists()
    assert [b["name"] for b in manager.list_backups()] == ["newer", "older"]
