"""Regression tests for backup verification size bounds.

verify_backup hashes decompressed member data, so a crafted archive
(a small zip whose members expand enormously) used to be read into
memory whole by the checksum helper: a 261 KiB archive holding one
256 MiB member peaked at ~558 MiB. These tests pin the chunked,
counted checksum read and the per-member / total verification limits,
which use the same 32 MiB scale as restore: an archive restore would
refuse can never verify as usable.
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
    MAX_VERIFY_MEMBER_SIZE,
    MAX_VERIFY_TOTAL_SIZE,
    BackupManager,
)


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_backup(manager: BackupManager, name: str, members: dict) -> Path:
    """Write an archive plus a metadata file with correct checksums."""
    files_meta = []
    aggregate_hasher = hashlib.sha256()
    for member_name, data in members.items():
        checksum = hashlib.sha256(data).hexdigest()
        aggregate_hasher.update(checksum.encode("utf-8"))
        files_meta.append(
            {"name": member_name, "bytes": len(data), "checksum": checksum}
        )
    metadata = {"files": files_meta, "aggregate_checksum": aggregate_hasher.hexdigest()}

    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member_name, data in members.items():
            zf.writestr(member_name, data)
        zf.writestr("backup_metadata.json", json.dumps(metadata))
    return archive


def test_verify_accepts_legit_backup(temp_dir):
    manager = make_manager(temp_dir)
    data_file = manager.data_dir / "memos.json"
    data_file.write_text('[{"id": "1", "content": "hello"}]', encoding="utf-8")

    manager.create_backup("legit")

    ok, issues = manager.verify_backup("legit")
    assert ok is True
    assert issues == []


def test_verify_still_detects_checksum_mismatch(temp_dir):
    manager = make_manager(temp_dir)
    archive = write_backup(manager, "tampered", {"memos.json": b"original"})
    # Rewrite the member with different bytes; metadata checksums stay
    # as computed for the original content.
    metadata = json.loads(
        zipfile.ZipFile(archive).read("backup_metadata.json")
    )
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("memos.json", b"tampered")
        zf.writestr("backup_metadata.json", json.dumps(metadata))

    ok, issues = manager.verify_backup("tampered")
    assert ok is False
    assert any("Checksum mismatch" in issue for issue in issues)


def test_verify_refuses_member_over_size_limit(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(
        manager, "bomb", {"memos.json": b"\x00" * (MAX_VERIFY_MEMBER_SIZE + 1)}
    )

    ok, issues = manager.verify_backup("bomb")
    assert ok is False
    assert any("too large to verify" in issue for issue in issues)


def test_verify_accepts_member_at_size_limit(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "at-limit", {"memos.json": b"\x00" * MAX_VERIFY_MEMBER_SIZE})

    ok, issues = manager.verify_backup("at-limit")
    assert ok is True
    assert issues == []


def test_verify_refuses_when_total_would_exceed_limit(temp_dir, monkeypatch):
    monkeypatch.setattr(backup_module, "MAX_VERIFY_TOTAL_SIZE", 1024)
    manager = make_manager(temp_dir)
    members = {f"part{i}.json": b"\x00" * 600 for i in range(2)}
    write_backup(manager, "multi", members)

    ok, issues = manager.verify_backup("multi")
    assert ok is False
    assert any("total" in issue and "too large" in issue for issue in issues)


def test_stream_checksum_counts_actual_bytes_and_stops_at_limit(temp_dir):
    manager = make_manager(temp_dir)
    payload = b"\x00" * (1024 * 1024)

    checksum, bytes_read = manager._compute_stream_checksum_counted(io.BytesIO(payload))
    assert checksum == hashlib.sha256(payload).hexdigest()
    assert bytes_read == len(payload)
    # The plain helper keeps returning just the digest, with the same
    # value the old whole-read implementation produced.
    assert manager._compute_stream_checksum(io.BytesIO(payload)) == checksum

    pulled = []

    class RecordingStream(io.BytesIO):
        def read(self, size=-1):
            chunk = super().read(size)
            pulled.append(len(chunk))
            return chunk

    with pytest.raises(ValueError):
        manager._compute_stream_checksum_counted(
            RecordingStream(payload), max_bytes=4096
        )
    # The read stopped shortly after crossing the limit instead of
    # consuming the whole stream.
    assert sum(pulled) <= 4096 + 65536
