"""Regression tests for the incremental backup restore decompression bound.

Restore expands a .gz backup into a temporary file before applying it.
A crafted archive can expand to far more than its on-disk size (a "gzip
bomb"), so expansion must be counted while streaming and aborted past
MAX_RESTORE_DECOMPRESSED_SIZE, and the temporary file must never be left
behind — including when expansion itself fails partway.
"""

import gzip
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import incremental_backup
from incremental_backup import IncrementalBackup


def make_db(db_path: Path, contents) -> None:
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            "CREATE TABLE memos (id INTEGER PRIMARY KEY, content TEXT)"
        )
        conn.executemany(
            "INSERT INTO memos (id, content) VALUES (?, ?)", contents
        )


def read_contents(db_path: Path):
    with sqlite3.connect(str(db_path)) as conn:
        return conn.execute(
            "SELECT id, content FROM memos ORDER BY id"
        ).fetchall()


def make_backup(temp_dir) -> IncrementalBackup:
    db_path = temp_dir / "memos.db"
    make_db(db_path, [(1, "original")])
    return IncrementalBackup(db_path, temp_dir / "backups")


def test_restore_round_trip_compressed_backup(temp_dir):
    backup = make_backup(temp_dir)
    success, backup_path = backup.create_backup(force_full=True)
    assert success
    assert backup_path.endswith(".gz")

    # Change the live database, then restore the backup over it.
    make_db_replace(backup.db_path, [(1, "changed"), (2, "extra")])
    assert backup.restore_backup(Path(backup_path)) is True
    assert read_contents(backup.db_path) == [(1, "original")]


def make_db_replace(db_path: Path, contents) -> None:
    db_path.unlink()
    make_db(db_path, contents)


def test_restore_refuses_oversize_expansion(temp_dir, monkeypatch):
    monkeypatch.setattr(
        incremental_backup, "MAX_RESTORE_DECOMPRESSED_SIZE", 1024 * 1024
    )
    scratch = temp_dir / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    backup = make_backup(temp_dir)
    bomb = temp_dir / "bomb.db.gz"
    with gzip.open(bomb, "wb") as f:
        f.write(b"\x00" * (2 * 1024 * 1024))

    assert backup.restore_backup(bomb) is False
    # The live database is untouched and no partial image is left behind.
    assert read_contents(backup.db_path) == [(1, "original")]
    assert list(scratch.iterdir()) == []


def test_restore_accepts_expansion_exactly_at_limit(temp_dir, monkeypatch):
    backup = make_backup(temp_dir)
    success, backup_path = backup.create_backup(force_full=True)
    assert success
    with gzip.open(backup_path, "rb") as f:
        exact_size = len(f.read())

    monkeypatch.setattr(
        incremental_backup, "MAX_RESTORE_DECOMPRESSED_SIZE", exact_size
    )
    make_db_replace(backup.db_path, [(1, "changed")])
    assert backup.restore_backup(Path(backup_path)) is True
    assert read_contents(backup.db_path) == [(1, "original")]


def test_restore_refuses_expansion_one_byte_over_limit(
    temp_dir, monkeypatch
):
    backup = make_backup(temp_dir)
    success, backup_path = backup.create_backup(force_full=True)
    assert success
    with gzip.open(backup_path, "rb") as f:
        exact_size = len(f.read())

    monkeypatch.setattr(
        incremental_backup, "MAX_RESTORE_DECOMPRESSED_SIZE", exact_size - 1
    )
    assert backup.restore_backup(Path(backup_path)) is False
    assert read_contents(backup.db_path) == [(1, "original")]


def test_restore_truncated_gzip_leaves_no_temp_file(temp_dir, monkeypatch):
    scratch = temp_dir / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))

    backup = make_backup(temp_dir)
    raw = gzip.compress(b"A" * (1024 * 1024))
    truncated = temp_dir / "truncated.db.gz"
    truncated.write_bytes(raw[: len(raw) // 2])

    assert backup.restore_backup(truncated) is False
    assert list(scratch.iterdir()) == []
