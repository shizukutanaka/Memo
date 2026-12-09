"""Regression tests for the two backup-verification leftovers.

(1) verify_backup used to call zf.testzip() before any size limit
applied. testzip() decompresses every member in full, so a crafted
archive made verification spend CPU/time proportional to the
declared member sizes with no bound at all (a single 256 MiB member
took ~2.2 s of decompression before the per-file limit was even
consulted, and members missing from the metadata file list were
never size-checked anywhere). Verification now sweeps the declared
member sizes first and only runs testzip() when they fit the
verification limits; declared sizes bound what reading a member can
yield, so the sweep also bounds testzip()'s work.

(2) backup_metadata.json used to be read with zf.read() — decompressed
whole into memory — by list_backups, get_backup_index,
describe_backup and verify_backup. A ~130 KiB archive whose metadata
member expands to 128 MiB peaked at ~270 MiB of Python memory.
Metadata reads now go through a bounded helper
(MAX_BACKUP_METADATA_SIZE) with a declared-size pre-check and an
actual-byte counted read.
"""

import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import backup as backup_module
from backup import (
    MAX_BACKUP_METADATA_SIZE,
    MAX_VERIFY_MEMBER_SIZE,
    BackupManager,
)


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_archive(manager: BackupManager, name: str, members: dict, metadata) -> Path:
    """Write members plus a raw metadata payload (dict or bytes)."""
    archive = manager.backup_dir / f"{name}.zip"
    if isinstance(metadata, dict):
        metadata = json.dumps(metadata)
    if isinstance(metadata, str):
        metadata = metadata.encode("utf-8")
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member_name, data in members.items():
            zf.writestr(member_name, data)
        if metadata is not None:
            zf.writestr("backup_metadata.json", metadata)
    return archive


def metadata_for(members: dict) -> dict:
    files_meta = []
    aggregate_hasher = hashlib.sha256()
    for member_name, data in members.items():
        checksum = hashlib.sha256(data).hexdigest()
        aggregate_hasher.update(checksum.encode("utf-8"))
        files_meta.append(
            {"name": member_name, "bytes": len(data), "checksum": checksum}
        )
    return {
        "created": "2026-01-01T00:00:00+00:00",
        "files": files_meta,
        "aggregate_checksum": aggregate_hasher.hexdigest(),
    }


def forbid_testzip(monkeypatch):
    """Replace testzip() with a recording stub; returns the call log."""
    calls = []

    def _stub(self):
        calls.append(True)
        return None

    monkeypatch.setattr(zipfile.ZipFile, "testzip", _stub)
    return calls


# --- (1) testzip ordering -------------------------------------------------


def test_verify_skips_testzip_for_oversize_member(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    # The oversize member is not listed in the metadata file list, so
    # the checksum phase never size-checks it; only the pre-testzip
    # sweep can bound the work.
    members = {"memos.json": b"small"}
    write_archive(
        manager,
        "bomb",
        {**members, "big.json": b"\0" * (MAX_VERIFY_MEMBER_SIZE + 1)},
        metadata_for(members),
    )
    calls = forbid_testzip(monkeypatch)

    ok, issues = manager.verify_backup("bomb")
    assert calls == []
    assert ok is False
    assert any(
        "too large to verify" in issue and "big.json" in issue for issue in issues
    )


def test_verify_skips_testzip_when_declared_total_over_limit(temp_dir, monkeypatch):
    monkeypatch.setattr(backup_module, "MAX_VERIFY_TOTAL_SIZE", 1024)
    manager = make_manager(temp_dir)
    members = {f"part{i}.json": b"\0" * 600 for i in range(2)}
    write_archive(manager, "multi", members, metadata_for(members))
    calls = forbid_testzip(monkeypatch)

    ok, issues = manager.verify_backup("multi")
    assert calls == []
    assert ok is False
    assert any("total" in issue and "too large" in issue for issue in issues)


def test_verify_runs_testzip_when_declared_sizes_fit(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    members = {"memos.json": b'[{"id": "1", "content": "hello"}]'}
    write_archive(manager, "good", members, metadata_for(members))

    calls = []
    real_testzip = zipfile.ZipFile.testzip

    def spy(self):
        calls.append(True)
        return real_testzip(self)

    monkeypatch.setattr(zipfile.ZipFile, "testzip", spy)

    ok, issues = manager.verify_backup("good")
    assert ok is True
    assert issues == []
    assert calls == [True]


def test_verify_still_detects_corruption_via_testzip(temp_dir):
    manager = make_manager(temp_dir)
    members = {"memos.json": b'[{"id": "1", "content": "hello"}]'}
    archive = manager.backup_dir / "corrupt.zip"
    # Stored (uncompressed) so a content byte can be flipped in
    # place: the sha256 phase would flag it too, but only testzip()
    # produces the "Corrupted file detected" issue.
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
        for member_name, data in members.items():
            zf.writestr(member_name, data)
        zf.writestr("backup_metadata.json", json.dumps(metadata_for(members)))

    raw = bytearray(archive.read_bytes())
    pos = raw.find(b"hello")
    assert pos > 0
    raw[pos] = ord("H")
    archive.write_bytes(bytes(raw))

    ok, issues = manager.verify_backup("corrupt")
    assert ok is False
    assert any("Corrupted file detected" in issue for issue in issues)


# --- (2) metadata size bound ----------------------------------------------


def padded_metadata(pad_len: int) -> str:
    return json.dumps(
        {
            "created": "2026-01-01T00:00:00+00:00",
            "files": [],
            "aggregate_checksum": "x",
            "pad": "A" * pad_len,
        }
    )


def test_verify_rejects_oversize_metadata(temp_dir, monkeypatch):
    monkeypatch.setattr(backup_module, "MAX_BACKUP_METADATA_SIZE", 1024)
    manager = make_manager(temp_dir)
    write_archive(manager, "meta-bomb", {"memos.json": b"data"}, padded_metadata(4096))

    ok, issues = manager.verify_backup("meta-bomb")
    assert ok is False
    assert any("backup_metadata.json too large to verify" in i for i in issues)


def test_list_backups_skips_oversize_metadata(temp_dir, monkeypatch):
    monkeypatch.setattr(backup_module, "MAX_BACKUP_METADATA_SIZE", 1024)
    manager = make_manager(temp_dir)
    write_archive(manager, "meta-bomb", {"memos.json": b"data"}, padded_metadata(4096))
    good_members = {"memos.json": b"data"}
    write_archive(manager, "good", good_members, metadata_for(good_members))

    backups = manager.list_backups()
    assert [b["name"] for b in backups] == ["good"]


def test_describe_and_index_tolerate_oversize_metadata(temp_dir, monkeypatch):
    monkeypatch.setattr(backup_module, "MAX_BACKUP_METADATA_SIZE", 1024)
    manager = make_manager(temp_dir)
    members = {"memos.json": b"data"}
    write_archive(manager, "meta-bomb", members, padded_metadata(4096))

    description = manager.describe_backup("meta-bomb")
    assert description["metadata"] is None
    assert [e["name"] for e in description["entries"]] == ["memos.json"]

    # Without usable metadata the index falls back to hashing the
    # members themselves instead of failing.
    index = manager.get_backup_index("meta-bomb")
    assert index["files"]["memos.json"]["checksum"] == hashlib.sha256(b"data").hexdigest()


def test_metadata_at_exact_limit_is_accepted(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    payload = padded_metadata(500)
    monkeypatch.setattr(
        backup_module, "MAX_BACKUP_METADATA_SIZE", len(payload.encode("utf-8"))
    )
    write_archive(manager, "at-limit", {"memos.json": b"data"}, payload)

    backups = manager.list_backups()
    assert [b["name"] for b in backups] == ["at-limit"]


def test_metadata_read_counts_actual_bytes(temp_dir, monkeypatch):
    """A member whose declared size under-reports must still be stopped."""
    monkeypatch.setattr(backup_module, "MAX_BACKUP_METADATA_SIZE", 1024)
    manager = make_manager(temp_dir)

    class FakeInfo:
        filename = "backup_metadata.json"
        file_size = 10  # declared small; the stream yields far more

    class FakeZip:
        def getinfo(self, name):
            return FakeInfo()

        def open(self, info):
            return io.BytesIO(b"x" * 4096)

    with pytest.raises(ValueError):
        manager._read_backup_metadata(FakeZip())


def test_metadata_bound_is_generous_for_real_backups(temp_dir):
    # The bound must never refuse metadata the app itself can write:
    # an entry per file at ~200 bytes means the 32 MiB scale leaves
    # room for well over a hundred thousand backed-up files.
    assert MAX_BACKUP_METADATA_SIZE >= 32 * 1024 * 1024
    manager = make_manager(temp_dir)
    members = {f"file{i}.json": b"{}" for i in range(50)}
    write_archive(manager, "many", members, metadata_for(members))

    ok, issues = manager.verify_backup("many")
    assert ok is True
    assert issues == []
