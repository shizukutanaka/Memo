"""Regression tests for literal handling of MemoService search input."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_system import (
    AccessLevel,
    DatabaseManager,
    MemoService,
    SecurityLevel,
    SecurityManager,
    SystemConfig,
)


@pytest.fixture
def service(tmp_path):
    config = SystemConfig(
        db_path=tmp_path / "test.db",
        backup_dir=tmp_path / "backups",
        log_dir=tmp_path / "logs",
        session_file=tmp_path / "session.json",
        session_secret_path=tmp_path / ".session_secret",
        key_backup_dir=tmp_path / "key_backups",
        enable_encryption=False,
    )
    security = SecurityManager(config)
    db = DatabaseManager(config, security)
    memo_service = MemoService(db, security, config)
    user_id = "search-user"
    db.conn.execute(
        """
        INSERT INTO users (id, username, email, password_hash, access_level)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, "searchuser", "search@example.com", "hash", AccessLevel.USER),
    )
    db.conn.commit()

    yield memo_service, user_id

    db.close()


def create_memo(service, user_id, content):
    return service.create_memo(
        user_id,
        content,
        security_level=SecurityLevel.INTERNAL,
    )


def test_embedded_double_quote_is_search_input_not_fts_syntax(service):
    memo_service, user_id = service
    create_memo(memo_service, user_id, 'alpha aaa"bbb omega')
    create_memo(memo_service, user_id, "alpha aaabbb omega")

    results = memo_service.search_memos(user_id, 'aaa"bbb')

    assert [memo.content for memo in results] == ['alpha aaa"bbb omega']


@pytest.mark.parametrize("query", ["10%", "%", "(Python"])
def test_punctuation_does_not_break_search(service, query):
    memo_service, user_id = service
    create_memo(memo_service, user_id, "alpha 10% complete")

    results = memo_service.search_memos(user_id, query)

    assert isinstance(results, list)


def test_fts_operators_are_not_activated_by_user_input(service):
    memo_service, user_id = service
    create_memo(memo_service, user_id, "Python programming guide")
    create_memo(memo_service, user_id, "JavaScript tutorial")
    create_memo(memo_service, user_id, "literal Python OR JavaScript words")
    create_memo(memo_service, user_id, "abc exact")
    create_memo(memo_service, user_id, "abcdef decoy")

    assert [
        memo.content for memo in memo_service.search_memos(user_id, "Python OR JavaScript")
    ] == ["literal Python OR JavaScript words"]
    assert [
        memo.content for memo in memo_service.search_memos(user_id, "abc*")
    ] == ["abc exact"]


def test_blank_search_returns_no_results(service):
    memo_service, user_id = service
    create_memo(memo_service, user_id, "Python programming guide")

    assert memo_service.search_memos(user_id, "") == []
    assert memo_service.search_memos(user_id, "   ") == []
