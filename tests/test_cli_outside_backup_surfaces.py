"""Regression tests for the CLI surfaces outside backup.py.

backup.py's own CLI display surfaces were inventoried and sanitized
in earlier work; the same class of surface outside backup.py was
recorded as an unmeasured candidate. This file pins what the
inventory found:

* ``memo.py backup list`` printed each backup's name and label raw.
  Both come from the file names in the backups directory (the label
  is the part of the file name after the timestamp), not from values
  the app generated: a backup file copied in from elsewhere can
  carry control characters in its name, and the raw ESC sequence
  reached the terminal (measured with the real CLI: 4 raw ESC bytes
  in stdout). ``backup restore`` printed the restored file's name
  the same way. Both now render through
  ``_sanitize_backup_display_name`` — the name stays recognizable,
  control characters become literal \\xNN text. Restore-by-name
  matching and the stored data keep using the raw name.
  (``backup create`` prints the name of the file it just created
  from the command-line label — the user's own input echoed back —
  and is out of scope.)

* ``incremental_backup.py`` consumes a metadata JSON file that
  lives in the backups directory, so a backups directory copied in
  from elsewhere supplies its values. Measured with the real CLI:
  a non-object document, a non-list "backups" member, non-object
  entries, and a string "size_bytes" each crashed ``info`` with a
  traceback; a 100,000-character name printed in full (a
  100,499-byte dump — json.dumps escapes control characters, so no
  raw ESC, but the length was unbounded). ``cleanup`` was worse: a
  non-string timestamp raised TypeError past the per-entry
  ValueError guard and aborted the whole run (every later removal
  skipped), an invalid timestamp was logged raw (ESC plus an
  injected fake log line on stderr), and a "../" entry name made
  cleanup delete a file *outside* the backups directory. Loading
  now normalizes the shape, cleanup skips unusable entries instead
  of aborting and only ever unlinks plain file names inside the
  backups directory, values rendered to output or logs go through
  ``_sanitize_for_display``, and a non-numeric "size_bytes" counts
  as 0.

* ``delta_sync.py`` / ``memo_system.py`` / ``memo_integrity.py`` /
  ``memo_tui.py`` print the user's own memo data or self-generated
  demo data — no backup-derived value reaches their output — and
  the memo.py store logger writes to a rotating file, not the
  terminal, so those are out of scope (no test surface needed).
"""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import incremental_backup
from incremental_backup import BackupMetadata, IncrementalBackup

MEMO_PY = Path(__file__).parent.parent / "memo.py"
INCREMENTAL_PY = Path(__file__).parent.parent / "incremental_backup.py"
ESC = "\x1b"
EVIL_LABEL = f"{ESC}[31mFAKE-LINE{ESC}[0m"
EVIL_BACKUP_NAME = f"backup_20260102000000_{EVIL_LABEL}.db"


def run_cli(script: Path, home: Path, *args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(home))
    return subprocess.run(
        [sys.executable, str(script), *args],
        capture_output=True,
        env=env,
    )


def make_home(temp_dir) -> Path:
    home = temp_dir / "home"
    (home / ".memo" / "backups").mkdir(parents=True)
    return home


def write_sqlite_backup(path: Path) -> None:
    with sqlite3.connect(str(path)) as conn:
        conn.execute("CREATE TABLE memos (id TEXT)")


def assert_no_raw_escape(data: bytes) -> None:
    assert b"\x1b" not in data


# ---------------------------------------------------------------------------
# memo.py: backup list / restore print file-name-derived values
# ---------------------------------------------------------------------------


def test_memo_cli_backup_list_sanitizes_file_name(temp_dir):
    home = make_home(temp_dir)
    backups = home / ".memo" / "backups"
    write_sqlite_backup(backups / EVIL_BACKUP_NAME)
    write_sqlite_backup(backups / "backup_20260101000000_normal.db")

    result = run_cli(MEMO_PY, home, "backup", "list")
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    text = result.stdout.decode("utf-8", "replace")
    # The crafted name stays recognizable, rendered as literal escapes.
    assert "\\x1b[31mFAKE-LINE\\x1b[0m" in text
    # A plausible name prints byte-identically to before.
    assert "backup_20260101000000_normal.db (normal)" in text


def test_memo_cli_backup_restore_sanitizes_printed_name(temp_dir):
    home = make_home(temp_dir)
    write_sqlite_backup(home / ".memo" / "backups" / EVIL_BACKUP_NAME)

    result = run_cli(MEMO_PY, home, "backup", "restore", EVIL_BACKUP_NAME)
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    assert "\\x1b[31mFAKE-LINE\\x1b[0m" in result.stdout.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# incremental_backup.py: metadata shape, info surface, cleanup
# ---------------------------------------------------------------------------


def write_metadata(home: Path, document) -> None:
    metadata_file = home / ".memo" / "backups" / ".backup_metadata.json"
    metadata_file.write_text(json.dumps(document), encoding="utf-8")


def old_entry(name: str, **overrides):
    entry = {
        "name": name,
        "type": "full",
        "timestamp": "2020-01-01T00:00:00+00:00",
        "size_bytes": 1,
    }
    entry.update(overrides)
    return entry


def metadata_doc(backups):
    return {
        "backups": backups,
        "last_full_backup": None,
        "last_incremental_backup": None,
        "backup_count": len(backups),
    }


def test_incremental_info_survives_non_object_document(temp_dir):
    home = make_home(temp_dir)
    write_metadata(home, [1, 2, 3])
    result = run_cli(INCREMENTAL_PY, home, "info")
    assert result.returncode == 0
    assert b"Traceback" not in result.stderr


def test_incremental_info_survives_non_list_backups(temp_dir):
    home = make_home(temp_dir)
    write_metadata(home, metadata_doc({"x": 1}))
    result = run_cli(INCREMENTAL_PY, home, "info")
    assert result.returncode == 0
    assert json.loads(result.stdout)["backup_count"] == 0


def test_incremental_info_counts_string_size_as_zero(temp_dir):
    home = make_home(temp_dir)
    write_metadata(home, metadata_doc([old_entry("a.db.gz", size_bytes="huge")]))
    result = run_cli(INCREMENTAL_PY, home, "info")
    assert result.returncode == 0
    info = json.loads(result.stdout)
    assert info["backup_count"] == 1
    assert info["total_size_mb"] == 0


def test_incremental_info_bounds_overlong_values(temp_dir):
    home = make_home(temp_dir)
    long_name = "big_" + "A" * 100_000 + ".db.gz"
    doc = metadata_doc([old_entry(long_name)])
    doc["last_full_backup"] = long_name
    write_metadata(home, doc)
    result = run_cli(INCREMENTAL_PY, home, "info")
    assert result.returncode == 0
    assert_no_raw_escape(result.stdout)
    assert len(result.stdout) < 5000


def test_incremental_cleanup_bad_timestamp_does_not_abort(temp_dir):
    home = make_home(temp_dir)
    backups = home / ".memo" / "backups"
    (backups / "good_old.db.gz").write_bytes(b"x")
    write_metadata(
        home,
        metadata_doc(
            [
                old_entry("bad_ts.db.gz", timestamp=12345),
                old_entry("good_old.db.gz"),
            ]
        ),
    )
    result = run_cli(INCREMENTAL_PY, home, "cleanup")
    assert result.returncode == 0
    assert result.stdout.decode().strip() == "Removed 1 old backups"
    assert not (backups / "good_old.db.gz").exists()


def test_incremental_cleanup_sanitizes_logged_timestamp(temp_dir):
    home = make_home(temp_dir)
    backups = home / ".memo" / "backups"
    (backups / "good_old.db.gz").write_bytes(b"x")
    evil_ts = f"not-a-date{ESC}[31mESC{ESC}[0m\nFAKE LOG LINE"
    write_metadata(
        home,
        metadata_doc(
            [old_entry("evil_ts.db.gz", timestamp=evil_ts), old_entry("good_old.db.gz")]
        ),
    )
    result = run_cli(INCREMENTAL_PY, home, "cleanup")
    assert result.returncode == 0
    assert_no_raw_escape(result.stderr)
    for line in result.stderr.split(b"\n"):
        assert not line.startswith(b"FAKE LOG LINE")
    assert result.stdout.decode().strip() == "Removed 1 old backups"


def test_incremental_cleanup_never_unlinks_outside_backup_dir(temp_dir):
    home = make_home(temp_dir)
    victim = home / "victim" / "important.txt"
    victim.parent.mkdir(parents=True)
    victim.write_text("IMPORTANT", encoding="utf-8")
    write_metadata(home, metadata_doc([old_entry("../../victim/important.txt")]))
    result = run_cli(INCREMENTAL_PY, home, "cleanup")
    assert result.returncode == 0
    assert result.stdout.decode().strip() == "Removed 0 old backups"
    assert victim.read_text(encoding="utf-8") == "IMPORTANT"


def test_backup_metadata_load_drops_non_object_entries(temp_dir):
    backup_dir = temp_dir / "backups"
    backup_dir.mkdir()
    (backup_dir / ".backup_metadata.json").write_text(
        json.dumps(metadata_doc([old_entry("a.db.gz"), "junk", 42, None])),
        encoding="utf-8",
    )
    metadata = BackupMetadata(backup_dir)
    assert [b["name"] for b in metadata.get_backups()] == ["a.db.gz"]


def test_incremental_cleanup_skips_naive_timestamp_and_continues(temp_dir):
    db_path = temp_dir / "memos.db"
    write_sqlite_backup(db_path)
    backup = IncrementalBackup(db_path, temp_dir / "backups")
    (backup.backup_dir / "good_old.db.gz").write_bytes(b"x")
    backup.metadata.metadata["backups"] = [
        old_entry("naive.db.gz", timestamp="2020-01-01T00:00:00"),
        old_entry("good_old.db.gz"),
    ]
    assert backup.cleanup_old_backups() == 1
    assert not (backup.backup_dir / "good_old.db.gz").exists()


def test_incremental_legit_info_is_unchanged(temp_dir):
    db_path = temp_dir / "memos.db"
    write_sqlite_backup(db_path)
    backup = IncrementalBackup(db_path, temp_dir / "backups")
    success, backup_path = backup.create_backup(force_full=True)
    assert success
    info = backup.get_backup_info()
    assert info["backup_count"] == 1
    # Legitimate values pass through the display sanitizer unchanged:
    # the info surface shows exactly what the metadata recorded.
    assert info["backups"][0]["name"] == backup.metadata.get_backups()[0]["name"]
    assert info["last_full_backup"] == backup.metadata.get_last_full_backup()
    assert info["total_size_mb"] > 0
