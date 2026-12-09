"""Regression tests for verify_backup issue wording.

verify_backup's issue strings are printed verbatim by the CLI, but
several of them interpolated archive- or metadata-derived values raw:
the file name in "Missing file in archive: ...", "File too large to
verify: ... declares ..." (from both the member sweep and the
metadata entry), "Corrupted file detected in archive: ..." (the
testzip member name), and both the name and the expected checksum in
"Checksum mismatch for ...: expected ..., got ...". A crafted name
carrying ESC + newline reached the terminal as a live escape sequence
plus a fake "  - FAKE ISSUE LINE" line, and a 100k-character name
produced a 100k-character issue.

Issues are diagnostics, though: unlike the describe/diff display
surfaces, which drop an implausible name to "-", the name identifies
which file failed, so verify now renders such values through
BackupManager._sanitize_issue_name — control characters shown as
\\xNN escapes, truncated at the display bounds — keeping the name
recognizable while making the issue a single safe line. Lookups keep
using the raw name; only the message text is sanitized. Legitimate
values pass through unchanged, so normal wording is byte-identical.

The generic "Failed to verify backup: {exc}" handler was probed and
left unchanged: the stdlib exception texts that embed an archive
member name (e.g. the encrypted-file RuntimeError) already render it
with repr(), so no raw control character reaches the issue through
that route.
"""

import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import backup as backup_module
from backup import BackupManager

BACKUP_PY = Path(__file__).parent.parent / "backup.py"
ESC = "\x1b"
EVIL_NAME = f"evil{ESC}[31m.json\n  - FAKE ISSUE LINE"


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_archive(manager: BackupManager, name: str, members: dict, metadata) -> Path:
    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member_name, data in members.items():
            zf.writestr(member_name, data)
        zf.writestr("backup_metadata.json", json.dumps(metadata))
    return archive


def assert_issue_is_single_safe_line(issue: str) -> None:
    """No raw control character may survive into a printed issue."""
    assert all(not (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F) for ch in issue), repr(issue)


# ---------------------------------------------------------------------------
# Missing file: the metadata name is the issue's payload
# ---------------------------------------------------------------------------


def test_missing_file_issue_escapes_metadata_name(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager,
        "crafted",
        {"real.json": b"{}"},
        {"files": [{"name": EVIL_NAME, "checksum": "x"}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if i.startswith("Missing file in archive:")]
    assert_issue_is_single_safe_line(issue)
    # The name is kept, in escaped form: the file is still identifiable.
    assert "evil" in issue and ".json" in issue
    assert "\\x1b" in issue and "\\x0a" in issue
    assert "FAKE ISSUE LINE" in issue  # inert text on the same line now


def test_missing_file_issue_truncates_long_name(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager,
        "crafted",
        {},
        {"files": [{"name": "x" * 100000, "checksum": "y"}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = issues
    assert issue.startswith("Missing file in archive: " + "x" * 100)
    assert issue.endswith("...")
    assert len(issue) <= len("Missing file in archive: ") + 255 + len("...")


def test_missing_file_issue_keeps_legit_wording(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager,
        "crafted",
        {},
        {"files": [{"name": "plain.json", "checksum": "y"}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    assert issues == ["Missing file in archive: plain.json"]


def test_missing_file_issue_non_string_names(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager, "int-name", {}, {"files": [{"name": 12345, "checksum": "y"}]}
    )
    ok, issues = manager.verify_backup("int-name")
    assert not ok
    assert issues == ["Missing file in archive: 12345"]

    write_archive(
        manager, "list-name", {}, {"files": [{"name": ["a", "b"], "checksum": "y"}]}
    )
    ok, issues = manager.verify_backup("list-name")
    assert not ok
    assert issues == ["Missing file in archive: ['a', 'b']"]


# ---------------------------------------------------------------------------
# Checksum mismatch: name and expected checksum are both metadata-derived
# ---------------------------------------------------------------------------


def test_checksum_mismatch_escapes_expected_checksum(temp_dir):
    manager = make_manager(temp_dir)
    data = b"hello"
    write_archive(
        manager,
        "crafted",
        {"victim.json": data},
        {"files": [{"name": "victim.json", "checksum": f"dead{ESC}beef\nFORGED LINE"}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if i.startswith("Checksum mismatch for")]
    assert_issue_is_single_safe_line(issue)
    assert "dead" in issue and "\\x1b" in issue
    # The computed checksum is shown in full, unchanged.
    assert hashlib.sha256(data).hexdigest() in issue


def test_checksum_mismatch_escapes_member_name(temp_dir):
    manager = make_manager(temp_dir)
    member = f"vic{ESC}tim.json"
    write_archive(
        manager,
        "crafted",
        {member: b"hello"},
        {"files": [{"name": member, "checksum": "0" * 64}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if i.startswith("Checksum mismatch for")]
    assert_issue_is_single_safe_line(issue)
    assert "vic" in issue and "\\x1b" in issue


def test_checksum_mismatch_keeps_legit_wording(temp_dir):
    manager = make_manager(temp_dir)
    data = b"hello"
    expected = "ab" * 32
    write_archive(
        manager,
        "crafted",
        {"a.json": data},
        {"files": [{"name": "a.json", "checksum": expected}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    actual = hashlib.sha256(data).hexdigest()
    assert f"Checksum mismatch for a.json: expected {expected}, got {actual}" in issues


# ---------------------------------------------------------------------------
# Size-limit issues: names come from the archive sweep and from metadata
# ---------------------------------------------------------------------------


def test_sweep_oversize_issue_escapes_member_name(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    monkeypatch.setattr(backup_module, "MAX_VERIFY_MEMBER_SIZE", 1024)
    write_archive(manager, "crafted", {EVIL_NAME: b"\0" * 2048}, {"files": []})
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if i.startswith("File too large to verify:")]
    assert_issue_is_single_safe_line(issue)
    assert "evil" in issue and "\\x1b" in issue
    assert "declares 2048 bytes" in issue


def test_metadata_oversize_issue_escapes_name(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    monkeypatch.setattr(backup_module, "MAX_VERIFY_MEMBER_SIZE", 1024)
    member = f"pl{ESC}ain.bin"
    write_archive(
        manager,
        "crafted",
        {member: b"\0" * 2048},
        {"files": [{"name": member, "checksum": "x"}]},
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    per_file = [
        i for i in issues if i.startswith("File too large to verify:") and "declares" in i
    ]
    assert per_file, issues
    for issue in per_file:
        assert_issue_is_single_safe_line(issue)
        assert "\\x1b" in issue


def test_total_limit_issue_escapes_name(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    monkeypatch.setattr(backup_module, "MAX_VERIFY_TOTAL_SIZE", 3000)
    member = f"b{ESC}.bin"
    data_a = b"a" * 2000
    write_archive(
        manager,
        "crafted",
        {"a.bin": data_a, member: b"b" * 2000},
        {
            "files": [
                {"name": "a.bin", "checksum": hashlib.sha256(data_a).hexdigest()},
                {"name": member, "checksum": "z"},
            ]
        },
    )
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if "would bring the verified total over" in i]
    assert_issue_is_single_safe_line(issue)
    assert "\\x1b" in issue


def test_expands_issue_escapes_name(temp_dir, monkeypatch):
    manager = make_manager(temp_dir)
    member = f"ex{ESC}pands.bin"
    write_archive(
        manager,
        "crafted",
        {member: b"data"},
        {"files": [{"name": member, "checksum": "x"}]},
    )

    def boom(stream, max_bytes=None):
        raise ValueError("Stream data exceeds the byte limit")

    monkeypatch.setattr(manager, "_compute_stream_checksum_counted", boom)
    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if "expands past the verification size limit" in i]
    assert_issue_is_single_safe_line(issue)
    assert "\\x1b" in issue


# ---------------------------------------------------------------------------
# Corrupted member: the testzip name is archive-derived
# ---------------------------------------------------------------------------


def test_corrupted_member_issue_escapes_name(temp_dir):
    manager = make_manager(temp_dir)
    member = f"cor{ESC}rupt.json"
    archive = manager.backup_dir / "crafted.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(member, b"A" * 100)
        zf.writestr("backup_metadata.json", json.dumps({"files": []}))
    raw = bytearray(archive.read_bytes())
    idx = raw.find(b"A" * 50)
    raw[idx] = 0x42
    archive.write_bytes(bytes(raw))

    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = [i for i in issues if i.startswith("Corrupted file detected in archive:")]
    assert_issue_is_single_safe_line(issue)
    assert "cor" in issue and "\\x1b" in issue


# ---------------------------------------------------------------------------
# Generic handler: stdlib exception texts already repr() embedded names
# ---------------------------------------------------------------------------


def test_failed_to_verify_wording_for_encrypted_member(temp_dir):
    """An encrypted-flag member makes testzip raise RuntimeError; the
    generic handler's issue must not contain a raw ESC either (zipfile
    renders the name with repr(), measured here so a future stdlib
    wording change is caught)."""
    import struct

    manager = make_manager(temp_dir)
    member = f"sec{ESC}ret.json"
    archive = manager.backup_dir / "crafted.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr(member, b"{}")
        zf.writestr("backup_metadata.json", json.dumps({"files": []}))
    raw = bytearray(archive.read_bytes())
    flags = struct.unpack_from("<H", raw, 6)[0]
    struct.pack_into("<H", raw, 6, flags | 0x1)
    pos = 0
    while True:
        idx = raw.find(b"PK\x01\x02", pos)
        if idx < 0:
            break
        cflags = struct.unpack_from("<H", raw, idx + 8)[0]
        struct.pack_into("<H", raw, idx + 8, cflags | 0x1)
        pos = idx + 4
    archive.write_bytes(bytes(raw))

    ok, issues = manager.verify_backup("crafted")
    assert not ok
    (issue,) = issues
    assert issue.startswith("Failed to verify backup:")
    assert_issue_is_single_safe_line(issue)


# ---------------------------------------------------------------------------
# Real CLI: stdout must carry no raw ESC byte
# ---------------------------------------------------------------------------


def test_cli_verify_output_has_no_raw_escape(temp_dir):
    manager = make_manager(temp_dir)
    write_archive(
        manager,
        "crafted",
        {"real.json": b"{}"},
        {"files": [{"name": EVIL_NAME, "checksum": "x"}]},
    )
    result = subprocess.run(
        [sys.executable, str(BACKUP_PY), "--data-dir", str(manager.data_dir),
         "verify", "crafted"],
        capture_output=True,
    )
    assert b"\x1b" not in result.stdout
    assert b"Missing file in archive:" in result.stdout
    assert b"\\x1b" in result.stdout
