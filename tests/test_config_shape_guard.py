"""Regression tests for non-object top-level JSON in config files."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from config import Config, validate_config_file


MEMO_ENV_VARS = [
    "MEMO_DB_PATH",
    "MEMO_BACKUP_DIR",
    "MEMO_LOG_DIR",
    "MEMO_MAX_MEMO_SIZE",
    "MEMO_LOCK_TIMEOUT",
    "MEMO_LOCK_RETRY_INTERVAL",
    "MEMO_AUTO_TAG",
    "MEMO_DATE_FORMAT",
    "MEMO_EDITOR",
]


@pytest.fixture(autouse=True)
def clear_memo_env(monkeypatch):
    for env_var in MEMO_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)


@pytest.mark.parametrize("bad_value", [[], "x", 42, None])
def test_non_dict_top_level_loads_defaults_without_raising(bad_value, tmp_path, mock_home):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(bad_value), encoding="utf-8")

    config = Config(config_file=config_path)

    assert isinstance(config.get_all(), dict)
    assert config.get_all() == config._get_default_config()


@pytest.mark.parametrize("bad_value", [[], "x", 42, None])
def test_validate_config_file_returns_false_for_non_dict_top_level(bad_value, tmp_path, capsys):
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(bad_value), encoding="utf-8")

    assert validate_config_file(config_path) is False
    assert "Configuration validation failed:" in capsys.readouterr().out


def test_valid_dict_config_still_loads(tmp_path, mock_home):
    seed = Config(config_file=tmp_path / "seed.json")
    valid_config = seed.get_all()
    config_path = tmp_path / "config.json"
    config_path.write_text(json.dumps(valid_config), encoding="utf-8")

    loaded = Config(config_file=config_path)

    assert loaded.get_all() == valid_config
    assert loaded.get("behavior.default_category") == "default"
    assert validate_config_file(config_path) is True
