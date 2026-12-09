"""Regression tests: describe's display of nested metadata file fields,
and list_backups' tolerance of non-dict metadata.

describe_backup normalized the top-level "created" (see
test_backup_describe_created.py) but the CLI describe command built
its "Files:" listing from the raw nested metadata copy:

- a crafted files[] "modified" posed as a date and carried ESC
  sequences plus an injected newline line straight to the terminal;
- "name", "checksum" and a string "bytes" were printed verbatim
  (escapes included), and a 100,000-character "modified" was printed
  in full;
- a files[] entry that was not an object was printed raw;
- a metadata JSON that parses to a non-dict crashed the CLI on
  metadata.get(...) — and crashed list_backups outright, taking the
  whole listing down for every backup, because its .get() raised an
  AttributeError its per-file guard does not catch;
- even with no metadata at all, a crafted zip member name reached
  the terminal through the "entries" fallback listing.

describe_backup now returns a normalized "files" display surface
(each field validated on its own, implausible values become None and
print as "-"), member names in "entries" get the same treatment,
the CLI prints only those surfaces, and list_backups treats a
non-dict metadata like unparseable metadata: warn and skip that one
backup. The nested "metadata" entry stays the faithful parsed copy.
"""

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from backup import BackupManager

BACKUP_PY = Path(__file__).parent.parent / "backup.py"
NORMAL_MODIFIED = "2026-01-02T03:04:05+00:00"
VALID_CHECKSUM = "a" * 64  # sha256 hexdigest shape

ESC_NAME = "evil\x1b[2J\x1b[Hname.json"
ESC_MODIFIED = "2026-01-02T03:04:05+00:00\x1b[31m\nFAKE LINE"


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_backup(manager: BackupManager, name: str, metadata, members=("data.json",)) -> Path:
    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member in members:
            zf.writestr(member, b"{}")
        if metadata is not None:
            zf.writestr("backup_metadata.json", json.dumps(metadata))
    return archive


def run_cli_describe(manager: BackupManager, name: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(BACKUP_PY), "--data-dir", str(manager.data_dir),
         "describe", name],
        capture_output=True, text=True, timeout=60,
    )


def valid_entry(**overrides):
    entry = {
        "name": "data.json",
        "bytes": 123,
        "checksum": VALID_CHECKSUM,
        "modified": NORMAL_MODIFIED,
    }
    entry.update(overrides)
    return entry


# --- describe_backup: the "files" display surface ---


def test_describe_files_valid_entry_passes_through(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [valid_entry()]})

    assert manager.describe_backup("case")["files"] == [valid_entry()]


def test_describe_files_noncanonical_modified_is_canonicalized(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case",
                 {"files": [valid_entry(modified="2026-01-02 03:04:05+00:00")]})

    assert manager.describe_backup("case")["files"][0]["modified"] == NORMAL_MODIFIED


@pytest.mark.parametrize("bad_modified", [
    "not-a-date",
    ESC_MODIFIED,
    "\x1b[2Jspoofed",
    1767222245,  # numeric
    True,  # boolean
    ["2026-01-01"],  # list
    {"t": 1},  # dict
    "x" * 100000,  # overlong
    None,
])
def test_describe_files_bad_modified_becomes_none(temp_dir, bad_modified):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [valid_entry(modified=bad_modified)]})

    entry = manager.describe_backup("case")["files"][0]
    assert entry["modified"] is None
    # The other fields are validated independently and survive.
    assert entry["name"] == "data.json"
    assert entry["checksum"] == VALID_CHECKSUM


@pytest.mark.parametrize("bad_name", [
    ESC_NAME,
    "line1\nline2.json",  # newline injects a fake listing line
    "carriage\rreturn.json",
    "x" * 256,  # past the filename bound
    "",
    42,
    None,
    ["data.json"],
])
def test_describe_files_bad_name_becomes_none(temp_dir, bad_name):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [valid_entry(name=bad_name)]})

    entry = manager.describe_backup("case")["files"][0]
    assert entry["name"] is None
    assert entry["modified"] == NORMAL_MODIFIED


@pytest.mark.parametrize("bad_checksum", [
    "not-a-checksum",
    "\x1b[5mblink",
    "z" * 64,  # right length, not hex
    "a" * 129,  # hex but past the display bound
    "",
    999,
    None,
])
def test_describe_files_bad_checksum_becomes_none(temp_dir, bad_checksum):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [valid_entry(checksum=bad_checksum)]})

    assert manager.describe_backup("case")["files"][0]["checksum"] is None


@pytest.mark.parametrize("bad_bytes", [
    "123",  # string poses as a size (and could carry escapes)
    "12\x1b[31mRED",
    True,  # bool is an int subclass; still not a size
    12.5,
    -1,
    None,
    [123],
])
def test_describe_files_bad_bytes_becomes_none(temp_dir, bad_bytes):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [valid_entry(bytes=bad_bytes)]})

    assert manager.describe_backup("case")["files"][0]["bytes"] is None


def test_describe_files_string_entry_is_name_only(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": ["data.json"]})

    assert manager.describe_backup("case")["files"] == [
        {"name": "data.json", "bytes": None, "checksum": None, "modified": None}
    ]


@pytest.mark.parametrize("bad_entry", [
    "evil\x1b[2Jentry",  # string entry whose name is not printable-safe
    4242,
    None,
    ["nested"],
])
def test_describe_files_unusable_entry_is_dropped(temp_dir, bad_entry):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": [bad_entry, valid_entry()]})

    files = manager.describe_backup("case")["files"]
    assert files == [valid_entry()]


@pytest.mark.parametrize("bad_files", [
    {"data.json": {}},  # dict, not a list
    "data.json",  # string, not a list
    42,
])
def test_describe_files_non_list_files_gives_empty_display(temp_dir, bad_files):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", {"files": bad_files})

    assert manager.describe_backup("case")["files"] == []


def test_describe_keeps_raw_metadata_copy_with_files_surface(temp_dir):
    """The nested "metadata" stays the faithful parsed copy; only the
    display surfaces ("created", "files") are normalized."""
    manager = make_manager(temp_dir)
    metadata = {"files": [valid_entry(modified="not-a-date")], "created": "not-a-date"}
    write_backup(manager, "case", metadata)

    details = manager.describe_backup("case")

    assert details["metadata"] == metadata
    assert details["files"][0]["modified"] is None


def test_describe_real_backup_files_match_metadata(temp_dir):
    """A backup the app itself wrote describes with its real values."""
    manager = make_manager(temp_dir)
    (manager.data_dir / "memos.json").write_text("[]")
    backup_file = manager.create_backup("real")

    details = manager.describe_backup(backup_file.stem)
    with zipfile.ZipFile(backup_file) as zf:
        metadata = json.loads(zf.read("backup_metadata.json"))

    assert details["files"] == [
        {
            "name": entry["name"],
            "bytes": entry["bytes"],
            "checksum": entry["checksum"],
            "modified": entry["modified"],
        }
        for entry in metadata["files"]
    ]


# --- describe_backup: zip member names in "entries" ---


def test_describe_entries_member_name_with_escapes_is_none(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", None, members=(ESC_NAME, "normal.json"))

    entries = {e["name"]: e for e in manager.describe_backup("case")["entries"]}
    assert None in entries  # the crafted member name did not survive
    assert "normal.json" in entries


# --- CLI describe: the actual terminal surface ---


def test_cli_describe_crafted_files_prints_no_raw_values(temp_dir):
    manager = make_manager(temp_dir)
    crafted = [
        valid_entry(name=ESC_NAME, bytes="12\x1b[31mRED",
                    checksum="\x1b[5mblink", modified=ESC_MODIFIED),
        valid_entry(name="huge.json", modified="x" * 100000),
        "rawstring\x1b[31mentry",
    ]
    write_backup(manager, "case", {"files": crafted,
                                   "created": "2026-01-02T03:04:05+00:00"})

    proc = run_cli_describe(manager, "case")

    assert proc.returncode == 0
    assert "\x1b" not in proc.stdout
    assert "FAKE LINE" not in proc.stdout
    assert "x" * 1000 not in proc.stdout


@pytest.mark.parametrize("bad_metadata", [
    ["not", "a", "dict"],
    "just a string",
    42,
    True,
])
def test_cli_describe_non_dict_metadata_does_not_crash(temp_dir, bad_metadata):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", bad_metadata)

    proc = run_cli_describe(manager, "case")

    assert proc.returncode == 0
    assert "Traceback" not in proc.stderr
    # Falls back to the archive-derived entries listing.
    assert "data.json" in proc.stdout


def test_cli_describe_legacy_member_name_prints_no_escapes(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "case", None, members=(ESC_NAME, "normal.json"))

    proc = run_cli_describe(manager, "case")

    assert proc.returncode == 0
    assert "\x1b" not in proc.stdout
    assert "normal.json" in proc.stdout


# --- list_backups: non-dict metadata must not take the listing down ---


@pytest.mark.parametrize("bad_metadata", [
    ["not", "a", "dict"],
    "just a string",
    42,
    True,
])
def test_list_backups_skips_non_dict_metadata(temp_dir, bad_metadata):
    manager = make_manager(temp_dir)
    write_backup(manager, "bad", bad_metadata)
    write_backup(manager, "good", {"files": [], "created": NORMAL_MODIFIED})

    listed = {b["name"] for b in manager.list_backups()}

    assert listed == {"good"}


def test_list_backups_only_non_dict_metadata_returns_empty(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "bad", ["not", "a", "dict"])

    assert manager.list_backups() == []
