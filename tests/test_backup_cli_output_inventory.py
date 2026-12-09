"""Regression tests for the backup.py CLI output inventory.

describe / diff / verify had their display surfaces normalized in
earlier work; the remaining CLI commands were never inventoried.
This file pins what the inventory found:

* ``list`` and ``report`` printed the backup's name raw. That name
  is the archive file's own name (its stem in the backups
  directory), not a value the app generated: a backup file copied
  in from elsewhere can carry control characters in its file name,
  and the raw name reached the terminal — an ESC sequence plus an
  injected fake listing line (measured with the real CLI). The
  name is the identifier the user acts on, so — like verify's
  issue names — it is rendered through
  ``BackupManager._sanitize_issue_name``: recognizable, but a
  single safe line. (``created`` needed no treatment: list_backups
  already normalizes it to a canonical ISO string or None, and the
  size is a stat number.)

* ``sync status`` printed every value from sync_config.json raw:
  the type, each config key/value, last_sync and last_checksum.
  That file is externally suppliable — it is one of the *.json*
  data files a backup archives, so a crafted backup restores a
  crafted config, and sync-from copies it in from an external
  directory. ESC + newline injected fake status lines and a
  5000-character value printed in full (measured). All rendered
  values now go through the same sanitizer. The same file's shape
  was also assumed: a non-object top level or a non-object
  "config" member crashed the command with AttributeError
  (measured). get_sync_config now treats a non-object document
  like an unreadable file, and the status / directory-resolution
  paths only read a "config" section that is an object.

* ``cleanup`` prints only a count and ``restore`` prints only the
  command-line name, so no archive-derived value reaches their
  stdout; that is pinned below so it cannot change unnoticed.
  (Member names during restore go to the file-only logger, never
  the terminal.) ``backup``/``describe``/``diff`` headers and the
  ``schedule`` instructions print command-line arguments — the
  user's own input echoed back — and are out of scope.
"""

import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import backup as backup_module
from backup import BackupManager, SyncManager

BACKUP_PY = Path(__file__).parent.parent / "backup.py"
ESC = "\x1b"
EVIL_STEM = f"evil{ESC}[31m\nFAKE LIST LINE"
EVIL_STEM_2 = f"nasty{ESC}[0m\nFAKE REPORT LINE"


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_named_archive(manager: BackupManager, stem: str, created: str) -> Path:
    archive = manager.backup_dir / f"{stem}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("memo.json", b"{}")
        zf.writestr(
            "backup_metadata.json",
            json.dumps({"created": created, "files": [], "aggregate_checksum": "ab12"}),
        )
    return archive


def run_cli(manager: BackupManager, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(BACKUP_PY), "--data-dir", str(manager.data_dir), *args],
        capture_output=True,
    )


def assert_no_raw_escape(data: bytes) -> None:
    assert b"\x1b" not in data


def assert_no_injected_line(data: bytes, marker: bytes) -> None:
    """The marker may appear as inert literal text, never as its own line."""
    for line in data.split(b"\n"):
        assert not line.startswith(marker), data


# ---------------------------------------------------------------------------
# list: the backup file's own name is the payload
# ---------------------------------------------------------------------------


def test_cli_list_sanitizes_archive_file_name(temp_dir):
    manager = make_manager(temp_dir)
    write_named_archive(manager, EVIL_STEM, "2025-01-01T00:00:00+00:00")
    write_named_archive(manager, "normal", "2025-06-01T00:00:00+00:00")

    result = run_cli(manager, "list")
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    assert_no_injected_line(result.stdout, b"FAKE LIST LINE")
    # The name stays recognizable, rendered as literal escapes on one line.
    assert b"evil\\x1b[31m\\x0aFAKE LIST LINE" in result.stdout
    listing_lines = [ln for ln in result.stdout.split(b"\n") if b"evil" in ln]
    assert len(listing_lines) == 1


def test_cli_list_normal_name_unchanged(temp_dir):
    manager = make_manager(temp_dir)
    write_named_archive(manager, "normal", "2025-06-01T00:00:00+00:00")

    result = run_cli(manager, "list")
    assert result.returncode == 0
    assert b"  normal - 2025-06-01 00:00 (0.0 MB)" in result.stdout


# ---------------------------------------------------------------------------
# report: newest/oldest names come from the same file names
# ---------------------------------------------------------------------------


def test_cli_report_sanitizes_newest_and_oldest_names(temp_dir):
    manager = make_manager(temp_dir)
    write_named_archive(manager, EVIL_STEM_2, "2025-06-01T00:00:00+00:00")
    write_named_archive(manager, "normal", "2025-03-01T00:00:00+00:00")
    write_named_archive(manager, EVIL_STEM, "2025-01-01T00:00:00+00:00")

    result = run_cli(manager, "report", "7")
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    assert_no_injected_line(result.stdout, b"FAKE REPORT LINE")
    assert_no_injected_line(result.stdout, b"FAKE LIST LINE")
    assert b"Most recent: nasty\\x1b[0m\\x0aFAKE REPORT LINE" in result.stdout
    assert b"Oldest: evil\\x1b[31m\\x0aFAKE LIST LINE" in result.stdout


def test_cli_report_normal_names_unchanged(temp_dir):
    manager = make_manager(temp_dir)
    write_named_archive(manager, "newer", "2025-06-01T00:00:00+00:00")
    write_named_archive(manager, "older", "2025-01-01T00:00:00+00:00")

    result = run_cli(manager, "report", "7")
    assert result.returncode == 0
    assert b"Most recent: newer (2025-06-01T00:00:00+00:00)" in result.stdout
    assert b"Oldest: older (2025-01-01T00:00:00+00:00)" in result.stdout


# ---------------------------------------------------------------------------
# sync status: every rendered value comes from sync_config.json
# ---------------------------------------------------------------------------


def write_sync_config(manager: BackupManager, config) -> None:
    (manager.data_dir / "sync_config.json").write_text(
        json.dumps(config), encoding="utf-8"
    )


def test_cli_sync_status_sanitizes_config_values(temp_dir):
    manager = make_manager(temp_dir)
    write_sync_config(manager, {
        "type": f"directory{ESC}[31m\nFAKE TYPE LINE",
        "config": {
            f"path{ESC}[0m": f"/tmp/x{ESC}[0m\nFAKE CONFIG LINE",
            "note": "y" * 5000,
        },
        "last_sync": f"not-a-date{ESC}[31m",
        "last_checksum": f"zz{ESC}[31m\nFAKE CHECKSUM LINE",
    })

    result = run_cli(manager, "sync", "status")
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    assert_no_injected_line(result.stdout, b"FAKE TYPE LINE")
    assert_no_injected_line(result.stdout, b"FAKE CONFIG LINE")
    assert_no_injected_line(result.stdout, b"FAKE CHECKSUM LINE")
    # The overlong value is truncated, not printed in full.
    assert len(result.stdout) < 2000
    # Values stay recognizable as literal escapes.
    assert b"directory\\x1b[31m\\x0aFAKE TYPE LINE" in result.stdout


def test_cli_sync_status_legit_config_unchanged(temp_dir):
    manager = make_manager(temp_dir)
    write_sync_config(manager, {
        "type": "directory",
        "config": {"path": "/tmp/somewhere"},
        "last_sync": "2025-01-01T00:00:00+00:00",
        "last_checksum": "ab12cd",
    })

    result = run_cli(manager, "sync", "status")
    assert result.returncode == 0
    assert b"  Type: directory" in result.stdout
    assert b"  path: /tmp/somewhere" in result.stdout
    assert b"  Last sync: 2025-01-01T00:00:00+00:00" in result.stdout
    assert b"  Last checksum: ab12cd" in result.stdout


def test_cli_sync_status_non_dict_config_section_does_not_crash(temp_dir):
    manager = make_manager(temp_dir)
    for section in ("oops", [1, 2], 7):
        write_sync_config(manager, {
            "type": "directory",
            "config": section,
            "last_sync": None,
            "last_checksum": None,
        })
        result = run_cli(manager, "sync", "status")
        assert result.returncode == 0, result.stderr
        assert b"AttributeError" not in result.stderr
        assert b"  Type: directory" in result.stdout


def test_cli_sync_status_non_dict_document_is_no_config(temp_dir):
    manager = make_manager(temp_dir)
    write_sync_config(manager, [1, 2, 3])

    result = run_cli(manager, "sync", "status")
    assert result.returncode == 0, result.stderr
    assert b"No sync configuration found" in result.stdout


def test_get_sync_config_rejects_non_dict_document(temp_dir):
    manager = make_manager(temp_dir)
    sync = SyncManager(manager.data_dir)
    write_sync_config(manager, "just a string")
    assert sync.get_sync_config() is None
    write_sync_config(manager, {"type": "directory", "config": {}})
    assert sync.get_sync_config() == {"type": "directory", "config": {}}


def test_cli_sync_to_with_non_dict_config_section_reports_missing_path(temp_dir):
    manager = make_manager(temp_dir)
    write_sync_config(manager, {
        "type": "directory",
        "config": "oops",
        "last_sync": None,
        "last_checksum": None,
    })

    result = run_cli(manager, "sync", "to")
    assert result.returncode == 1
    assert b"AttributeError" not in result.stderr
    assert b"missing a directory path" in result.stderr


# ---------------------------------------------------------------------------
# cleanup / restore: no archive-derived value reaches stdout (pinned)
# ---------------------------------------------------------------------------


def test_cli_cleanup_prints_only_a_count(temp_dir):
    manager = make_manager(temp_dir)
    write_named_archive(manager, EVIL_STEM, "2025-01-01T00:00:00+00:00")
    write_named_archive(manager, "mid", "2025-03-01T00:00:00+00:00")
    write_named_archive(manager, "newest", "2025-06-01T00:00:00+00:00")

    result = run_cli(manager, "cleanup", "1")
    assert result.returncode == 0
    assert result.stdout == b"Removed 2 old backups\n"
    assert_no_raw_escape(result.stdout)


def test_cli_restore_prints_no_archive_derived_values(temp_dir):
    manager = make_manager(temp_dir)
    archive = manager.backup_dir / "crafted.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"ev{ESC}il.json", b"{}")
        zf.writestr(
            "backup_metadata.json",
            json.dumps({"files": [{"name": f"evil{ESC}[31m\nFAKE RESTORE LINE"}]}),
        )

    result = run_cli(manager, "restore", "crafted")
    assert result.returncode == 0, result.stderr
    assert result.stdout == b"Restored from backup: crafted\n"
    assert_no_raw_escape(result.stdout)
