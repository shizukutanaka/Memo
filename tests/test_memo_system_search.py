"""Regression tests for literal handling of MemoService search input."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_system import (
    AccessLevel,
    DatabaseManager,
    MaintenanceService,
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


def test_embedded_nul_is_search_input_not_an_fts_error(service):
    memo_service, user_id = service
    create_memo(memo_service, user_id, "alpha omega")

    assert memo_service.search_memos(user_id, "alpha\x00omega") == []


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


def spaced_long_content(length):
    prefix = "aastartmarkeraa "
    end = " zzendmarkerzz"
    filler_length = length - len(prefix) - len(end)
    filler_unit = "xx "
    filler = (filler_unit * (filler_length // len(filler_unit) + 1))[:filler_length]
    content = prefix + filler + end
    assert len(content) == length
    return content


def test_memo_at_maximum_length_is_stored_indexed_and_retrieved_completely(service):
    memo_service, user_id = service
    content = spaced_long_content(memo_service.config.max_memo_size)

    memo_id = create_memo(memo_service, user_id, content)
    memo = memo_service.get_memo(memo_id, user_id)

    assert memo.content == content
    assert len(memo.content) == memo_service.config.max_memo_size
    assert [hit.id for hit in memo_service.search_memos(user_id, "aastartmarkeraa")] == [memo_id]
    assert [hit.id for hit in memo_service.search_memos(user_id, "zzendmarkerzz")] == [memo_id]


def test_create_memo_over_maximum_length_is_rejected_without_truncation(service):
    memo_service, user_id = service
    content = spaced_long_content(memo_service.config.max_memo_size + 1)

    with pytest.raises(ValueError, match="maximum length"):
        create_memo(memo_service, user_id, content)

    row = memo_service.db.conn.execute("SELECT COUNT(*) FROM memos").fetchone()
    assert row[0] == 0


def test_update_memo_over_maximum_length_is_rejected_without_replacing_content(service):
    memo_service, user_id = service
    original_content = "original zzstartmarkerzz"
    memo_id = create_memo(memo_service, user_id, original_content)
    over_limit_content = spaced_long_content(memo_service.config.max_memo_size + 1)

    with pytest.raises(ValueError, match="maximum length"):
        memo_service.update_memo(memo_id, user_id, over_limit_content)

    memo = memo_service.get_memo(memo_id, user_id)
    assert memo.content == original_content
    assert memo.version == 1
    assert [hit.id for hit in memo_service.search_memos(user_id, "zzstartmarkerzz")] == [memo_id]
    assert memo_service.search_memos(user_id, "zzendmarkerzz") == []


def test_soft_delete_keeps_fts_health_consistent_until_prune(service):
    memo_service, user_id = service
    memo_id = create_memo(memo_service, user_id, "soft delete fts health marker")
    maintenance = MaintenanceService(memo_service.db, memo_service.config)

    assert maintenance._check_fts_consistency()
    assert memo_service.delete_memo(memo_id, user_id)
    assert maintenance._check_fts_consistency()

    memo_service.db.conn.execute(
        "UPDATE memos SET deleted_at = '2000-01-01 00:00:00' WHERE id = ?",
        (memo_id,),
    )
    memo_service.db.conn.commit()
    assert maintenance._prune_deleted_memos() == 1
    assert maintenance._check_fts_consistency()


def test_fts_health_detects_memo_rows_missing_from_index(service):
    memo_service, user_id = service
    memo_service.db.conn.execute(
        "INSERT INTO memos (id, user_id, content) VALUES (?, ?, ?)",
        ("missing-fts-row", user_id, "content missing from fts"),
    )
    memo_service.db.conn.commit()
    maintenance = MaintenanceService(memo_service.db, memo_service.config)

    assert not maintenance._check_fts_consistency()
