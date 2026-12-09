"""Regression tests: describe_backup must normalize metadata's "created".

list_backups learned to normalize a crafted or partial
backup_metadata.json "created" (missing / null / numeric / bool /
list / dict / non-ISO string -> None = unknown, parseable values
canonicalized), because the raw value crashed its sort and could
pose as a real date. describe_backup kept returning the raw value,
and its one in-tree consumer — the backup.py CLI "describe" command —
prints it verbatim:

- a non-ISO string, number, bool, list or dict was printed as the
  backup's creation date ("Created: not-a-date", "Created: True");
- a string carrying ESC sequences or a newline was written straight
  to the terminal (escape injection / injected fake lines);
- a 100,000-character string was printed in full;
- even a parseable non-canonical value ("2026-01-02 03:04:05+00:00")
  disagreed with list_backups' canonical form for the same backup.

describe_backup now goes through the same _normalize_created helper
as list_backups, so the two surfaces cannot drift apart. The nested
"metadata" entry in the result stays the faithful parsed copy of the
archive's metadata; the top-level "created" is the display surface
and is the normalized one.
"""

import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from backup import BackupManager

NORMAL_CREATED = "2026-01-02T03:04:05+00:00"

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
    "2026-01-02\x1b[31mRED\x1b[0m\nINJECTED LINE",  # escapes + newline
    "\x1b[2J\x1b[Hspoofed",  # pure terminal escapes
    "x" * 100000,  # overlong string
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


@pytest.mark.parametrize("bad_value", BAD_CREATED_VALUES)
def test_describe_bad_created_normalizes_to_none(temp_dir, bad_value):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [], "created": bad_value})

    details = manager.describe_backup("case")

    assert details is not None
    assert details["created"] is None


def test_describe_missing_created_key_is_none(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": []})

    assert manager.describe_backup("case")["created"] is None


def test_describe_valid_created_passes_through(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [], "created": NORMAL_CREATED})

    assert manager.describe_backup("case")["created"] == NORMAL_CREATED


def test_describe_noncanonical_created_is_canonicalized(temp_dir):
    manager = make_manager(temp_dir)
    # Space separator parses fine but is not the canonical form.
    write_backup(manager, "case", {"files": [], "created": "2026-01-02 03:04:05+00:00"})

    assert manager.describe_backup("case")["created"] == NORMAL_CREATED


@pytest.mark.parametrize("bad_value", BAD_CREATED_VALUES)
def test_describe_and_list_agree_on_created(temp_dir, bad_value):
    """The two surfaces must never disagree about the same backup."""
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [], "created": bad_value})

    listed = {b["name"]: b["created"] for b in manager.list_backups()}

    assert manager.describe_backup("case")["created"] == listed["case"]


def test_describe_agrees_with_list_on_valid_created(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [], "created": "2026-01-02 03:04:05+00:00"})

    listed = {b["name"]: b["created"] for b in manager.list_backups()}

    assert manager.describe_backup("case")["created"] == listed["case"] == NORMAL_CREATED


def test_describe_keeps_raw_metadata_copy(temp_dir):
    """The nested "metadata" stays the faithful parsed archive copy;
    only the top-level display field is normalized."""
    manager = make_manager(temp_dir)
    metadata = {"files": [], "created": "not-a-date"}
    write_backup(manager, "case", metadata)

    details = manager.describe_backup("case")

    assert details["created"] is None
    assert details["metadata"] == metadata


def test_describe_non_dict_metadata_does_not_crash(temp_dir):
    """A metadata JSON that parses to a non-dict used to crash the old
    metadata.get(...) expression in describe_backup."""
    manager = make_manager(temp_dir)
    write_backup(manager, "case", ["not", "a", "dict"])

    details = manager.describe_backup("case")

    assert details is not None
    assert details["created"] is None
