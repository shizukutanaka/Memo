"""Regression tests for the memo-system export command."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_system import AccessLevel, MemoSystemCLI, SecurityLevel


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.setenv("MEMO_DB_PATH", str(tmp_path / "system.db"))
    monkeypatch.setenv("MEMO_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("MEMO_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("MEMO_SESSION_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("MEMO_SESSION_SECRET", str(tmp_path / ".session_secret"))
    monkeypatch.setenv("MEMO_KEY_BACKUP_DIR", str(tmp_path / "key_backups"))
    monkeypatch.setenv("MEMO_ENABLE_ENCRYPTION", "false")
    monkeypatch.setenv("MEMO_ENABLE_AUDIT", "false")
    monkeypatch.setenv("MEMO_ENABLE_ALERTING", "false")
    monkeypatch.setenv("MEMO_ENABLE_PERF_MON", "false")

    instance = MemoSystemCLI()
    user_id = "export-user"
    instance.db.conn.execute(
        """
        INSERT INTO users (id, username, email, password_hash, access_level)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, "exportuser", "export@example.com", "hash", int(AccessLevel.USER)),
    )
    instance.db.conn.commit()
    instance.current_user = user_id
    instance.session_data = {
        "token": "test-session",
        "user": "exportuser",
        "access_level": int(AccessLevel.USER),
        "expires_at": "2999-01-01T00:00:00+00:00",
    }

    yield instance

    instance.cleanup()


def export_args(output: Path, fmt: str) -> SimpleNamespace:
    return SimpleNamespace(
        format=fmt,
        output=str(output),
        redact_level=None,
        include_checksum=False,
        compress=False,
        sign=False,
    )


@pytest.mark.parametrize("fmt", ["json", "csv", "md"])
def test_export_command_completes_with_near_empty_memos(cli, tmp_path, capsys, fmt):
    contents = ["   ", "#", "!!!", "# 会議タイトル", "本文だけのメモ"]
    memo_ids = [
        cli.service.create_memo(
            cli.current_user,
            content,
            security_level=SecurityLevel.INTERNAL,
        )
        for content in contents
    ]
    output = tmp_path / f"export.{fmt}"

    cli._handle_export(export_args(output, fmt))
    capsys.readouterr()

    assert output.exists()
    exported = output.read_text(encoding="utf-8")
    assert exported
    for memo_id in memo_ids:
        assert memo_id in exported

    if fmt == "json":
        payload = json.loads(exported)
        assert payload["metadata"]["memo_count"] == len(contents)
        assert sorted(memo["content"] for memo in payload["memos"]) == sorted(contents)
