"""Regression tests: the CLI diff display surface, and verify's
wording for non-dict metadata.

compare_backups' result is printed verbatim by the CLI diff command
(text mode) and dumped as-is for --json, but it used to carry the raw
metadata values from get_backup_index:

- a crafted files[] "name" carried ESC sequences and an injected
  newline line straight into the text listing;
- a string "bytes" printed as "(not-a-number bytes)" and a
  100,000-character string "bytes" was carried in full;
- a NaN "bytes" made the --json output contain a bare NaN token,
  which is not valid JSON for strict parsers;
- a non-hex "checksum" and an ESC-carrying aggregate checksum were
  reported as if they were digests;
- a files[] "name" that was not a string crashed the diff outright:
  an unhashable list/dict raised TypeError in get_backup_index, and
  an int name mixed with string names raised TypeError in
  compare_backups' sorted().

compare_backups now normalizes its reported entries with the same
field validators describe_backup's display surface uses (the byte
count rule is shared via _normalize_display_size), while equality is
still judged on the index's raw values. get_backup_index skips
entries whose "name" is not a string. The CLI prints a None name
as "-".

verify_backup had a smaller wording defect of the same family: a
metadata JSON that parses to a non-dict, or a files[] entry that is
neither a string nor an object, fell into the generic exception
handler and surfaced an internal "'list' object has no attribute
'get'" as the verification issue. It now names the actual problem,
with the same "backup_metadata.json is not a JSON object" wording
list_backups uses.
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
VALID_CHECKSUM = "b" * 64  # sha256 hexdigest shape
VALID_AGGREGATE = "a" * 64

ESC_NAME = "evil\x1b[31m\nFAKE LINE.json"
ESC_AGGREGATE = "agg\x1b[31mPWNED"


def make_manager(temp_dir) -> BackupManager:
    data_dir = temp_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return BackupManager(data_dir)


def write_backup(manager: BackupManager, name: str, files_meta,
                 aggregate=VALID_AGGREGATE, members=("data.json",)) -> Path:
    archive = manager.backup_dir / f"{name}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for member in members:
            zf.writestr(member, b"{}")
        metadata = {
            "created": "2026-01-01T00:00:00+00:00",
            "files": files_meta,
            "aggregate_checksum": aggregate,
        }
        zf.writestr("backup_metadata.json", json.dumps(metadata))
    return archive


def strict_json_loads(text: str):
    def reject(value):
        raise ValueError(f"non-strict JSON token: {value}")

    return json.loads(text, parse_constant=reject)


def run_cli(manager: BackupManager, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(BACKUP_PY), "--data-dir", str(manager.data_dir), *args],
        capture_output=True,
    )


# ---------------------------------------------------------------------------
# compare_backups: the reported entries are normalized
# ---------------------------------------------------------------------------


def test_compare_added_entry_fields_are_normalized(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": ESC_NAME, "bytes": "not-a-number", "checksum": "ZZZ-not-hex"}])

    result = manager.compare_backups("old", "new")

    assert result["added"] == [{"name": None, "bytes": None, "checksum": None}]
    assert result["removed"] == [
        {"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}
    ]


def test_compare_valid_values_pass_through_unchanged(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [
        {"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM},
        {"name": "gone.json", "bytes": 3, "checksum": "c" * 64},
    ])
    write_backup(manager, "new", [
        {"name": "a.json", "bytes": 25, "checksum": "d" * 64},
        {"name": "fresh.json", "bytes": 7, "checksum": "e" * 64},
    ])

    result = manager.compare_backups("old", "new")

    assert result["added"] == [
        {"name": "fresh.json", "bytes": 7, "checksum": "e" * 64}
    ]
    assert result["removed"] == [
        {"name": "gone.json", "bytes": 3, "checksum": "c" * 64}
    ]
    assert result["changed"] == [
        {
            "name": "a.json",
            "old_bytes": 10,
            "new_bytes": 25,
            "old_checksum": VALID_CHECKSUM,
            "new_checksum": "d" * 64,
        }
    ]
    assert result["unchanged"] == 0
    assert result["older_checksum"] == VALID_AGGREGATE
    assert result["newer_checksum"] == VALID_AGGREGATE


@pytest.mark.parametrize(
    "bad_bytes",
    [float("nan"), float("inf"), "x" * 100000, -1, True, 1.5, [10], {"n": 10}],
)
def test_compare_bad_bytes_becomes_none(temp_dir, bad_bytes):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": "a.json", "bytes": bad_bytes, "checksum": "c" * 64}])

    result = manager.compare_backups("old", "new")

    assert result["changed"][0]["new_bytes"] is None
    assert result["changed"][0]["old_bytes"] == 10


def test_compare_result_is_strict_json_even_with_nan_bytes(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": "a.json", "bytes": float("nan"), "checksum": "c" * 64}])

    result = manager.compare_backups("old", "new")

    dumped = json.dumps(result, indent=2, ensure_ascii=False)
    assert "NaN" not in dumped
    assert strict_json_loads(dumped) == result


def test_compare_aggregate_checksum_is_normalized(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}],
                 aggregate=ESC_AGGREGATE)

    result = manager.compare_backups("old", "new")

    assert result["older_checksum"] == VALID_AGGREGATE
    assert result["newer_checksum"] is None


def test_compare_identity_is_judged_on_raw_values(temp_dir):
    """The same crafted name in both backups still counts as the same
    file: normalization is display-only, equality uses the index."""
    manager = make_manager(temp_dir)
    entry = {"name": ESC_NAME, "bytes": "weird", "checksum": VALID_CHECKSUM}
    write_backup(manager, "old", [entry])
    write_backup(manager, "new", [dict(entry)])

    result = manager.compare_backups("old", "new")

    assert result["unchanged"] == 1
    assert result["added"] == []
    assert result["removed"] == []
    assert result["changed"] == []


# ---------------------------------------------------------------------------
# get_backup_index: non-string names cannot crash the diff
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_name", [["x"], {"n": "x"}, 42, 1.5, True])
def test_compare_non_string_name_does_not_crash(temp_dir, bad_name):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 1, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [
        {"name": "a.json", "bytes": 1, "checksum": VALID_CHECKSUM},
        {"name": bad_name, "bytes": 2, "checksum": "c" * 64},
    ])

    result = manager.compare_backups("old", "new")

    assert result is not None
    assert result["unchanged"] == 1
    assert result["added"] == []


def test_get_backup_index_skips_non_string_names(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "mix", [
        {"name": "a.json", "bytes": 1, "checksum": VALID_CHECKSUM},
        {"name": ["x"], "bytes": 2, "checksum": "c" * 64},
        {"name": 42, "bytes": 3, "checksum": "d" * 64},
    ])

    index = manager.get_backup_index("mix")

    assert list(index["files"].keys()) == ["a.json"]


# ---------------------------------------------------------------------------
# CLI diff: text and --json surfaces
# ---------------------------------------------------------------------------


def test_cli_diff_text_prints_no_raw_values(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": ESC_NAME, "bytes": "not-a-number", "checksum": "ZZZ"}],
                 aggregate=ESC_AGGREGATE)

    proc = run_cli(manager, "diff", "old", "new")

    assert proc.returncode == 0
    assert b"\x1b" not in proc.stdout
    assert b"FAKE LINE" not in proc.stdout
    assert b"not-a-number" not in proc.stdout
    text = proc.stdout.decode("utf-8")
    assert "  + -" in text  # implausible name prints as "-"


def test_cli_diff_json_output_is_strict_json(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [{"name": "a.json", "bytes": 10, "checksum": VALID_CHECKSUM}])
    write_backup(manager, "new", [{"name": "a.json", "bytes": float("nan"), "checksum": "c" * 64}])

    proc = run_cli(manager, "diff", "--json", "old", "new")

    assert proc.returncode == 0
    parsed = strict_json_loads(proc.stdout.decode("utf-8"))
    assert parsed["changed"][0]["new_bytes"] is None


def test_cli_diff_non_string_name_does_not_crash(temp_dir):
    manager = make_manager(temp_dir)
    write_backup(manager, "old", [
        {"name": "a.json", "bytes": 1, "checksum": VALID_CHECKSUM},
        {"name": 42, "bytes": 1, "checksum": VALID_CHECKSUM},
    ])
    write_backup(manager, "new", [
        {"name": "a.json", "bytes": 1, "checksum": VALID_CHECKSUM},
        {"name": 42, "bytes": 2, "checksum": "c" * 64},
    ])

    proc = run_cli(manager, "diff", "old", "new")

    assert proc.returncode == 0
    assert b"TypeError" not in proc.stderr


def test_cli_diff_real_backups_unchanged(temp_dir):
    manager = make_manager(temp_dir)
    (manager.data_dir / "memo.json").write_text('{"a": 1}', encoding="utf-8")
    manager.create_backup("first")
    manager.create_backup("second")

    proc = run_cli(manager, "diff", "first", "second")

    assert proc.returncode == 0
    text = proc.stdout.decode("utf-8")
    assert "Added files: 0" in text
    assert "Changed files: 0" in text
    assert "Unchanged files: 1" in text


# ---------------------------------------------------------------------------
# verify_backup: non-dict metadata gets a real issue, not internal wording
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_metadata", [["not", "a", "dict"], "hello", 42, True])
def test_verify_non_dict_metadata_names_the_problem(temp_dir, bad_metadata):
    manager = make_manager(temp_dir)
    archive = manager.backup_dir / "crafted.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("data.json", b"{}")
        zf.writestr("backup_metadata.json", json.dumps(bad_metadata))

    ok, issues = manager.verify_backup("crafted")

    assert ok is False
    assert issues == ["backup_metadata.json is not a JSON object"]


@pytest.mark.parametrize("bad_entry", [12345, 1.5, True, None, ["x"]])
def test_verify_non_dict_files_entry_names_the_problem(temp_dir, bad_entry):
    manager = make_manager(temp_dir)
    write_backup(manager, "crafted", [bad_entry])

    ok, issues = manager.verify_backup("crafted")

    assert ok is False
    assert "Metadata entry missing file name" in issues
    assert not any("has no attribute" in issue for issue in issues)


def test_verify_real_backup_still_passes(temp_dir):
    manager = make_manager(temp_dir)
    (manager.data_dir / "memo.json").write_text('{"a": 1}', encoding="utf-8")
    manager.create_backup("good")

    ok, issues = manager.verify_backup("good")

    assert ok is True
    assert issues == []
