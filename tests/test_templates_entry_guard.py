"""Regression tests for template entry shape validation."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo import MemoStore


@pytest.fixture
def store(tmp_path, monkeypatch):
    """MemoStore with its templates file repointed to an isolated temp path."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    memo_store = MemoStore(data_file=tmp_path / "memos.db")
    memo_store.templates_file = tmp_path / "templates.json"
    return memo_store


def write_templates(store, templates):
    store.templates_file.write_text(json.dumps(templates), encoding="utf-8")


def test_non_dict_template_entries_are_dropped(store):
    write_templates(
        store,
        {
            "string_entry": "not a template",
            "null_entry": None,
            "list_entry": ["not", "a", "template"],
            "valid": {
                "name": "Valid",
                "template": "# Valid {title}",
                "category": "test",
                "tags": ["valid"],
            },
        },
    )

    templates = store.get_templates()

    assert set(templates) == {"valid"}
    assert templates["valid"]["template"] == "# Valid {title}"


def test_entries_with_missing_or_non_string_template_are_dropped(store):
    write_templates(
        store,
        {
            "missing_template": {"name": "Missing"},
            "numeric_template": {"name": "Numeric", "template": 123},
            "null_template": {"name": "Null", "template": None},
            "valid": {
                "name": "Valid",
                "template": "# Valid {title}",
                "category": "test",
                "tags": ["valid"],
            },
        },
    )

    templates = store.get_templates()

    assert set(templates) == {"valid"}


def test_create_from_template_succeeds_when_other_entries_are_broken(store):
    write_templates(
        store,
        {
            "broken_string": "not a template",
            "broken_missing_template": {"name": "Broken"},
            "broken_non_string_template": {"name": "Broken", "template": 123},
            "valid": {
                "name": "Valid",
                "template": "# Note: {title}",
                "category": "notes",
                "tags": ["note"],
            },
        },
    )

    memo = store.create_from_template("valid", {"title": "Hello"})

    assert memo is not None
    assert memo["content"] == "# Note: Hello"
    assert memo["category"] == "notes"
    assert memo["tags"] == ["note"]


def test_string_tags_are_normalized_to_empty_list(store):
    write_templates(
        store,
        {
            "entry": {
                "name": "Entry",
                "template": "# Entry",
                "category": "test",
                "tags": "not-a-list",
            }
        },
    )

    templates = store.get_templates()

    assert templates["entry"]["tags"] == []


def test_non_list_and_missing_tags_are_normalized_to_empty_list(store):
    write_templates(
        store,
        {
            "numeric_tags": {
                "name": "Numeric",
                "template": "# Numeric",
                "category": "test",
                "tags": 3,
            },
            "missing_tags": {
                "name": "Missing",
                "template": "# Missing",
                "category": "test",
            },
        },
    )

    templates = store.get_templates()

    assert templates["numeric_tags"]["tags"] == []
    assert templates["missing_tags"]["tags"] == []


def test_tag_lists_keep_only_string_entries(store):
    write_templates(
        store,
        {
            "entry": {
                "name": "Entry",
                "template": "# Entry",
                "category": "test",
                "tags": ["keep", 1, None, "also-keep", {"bad": "tag"}],
            }
        },
    )

    templates = store.get_templates()

    assert templates["entry"]["tags"] == ["keep", "also-keep"]


def test_invalid_name_and_category_are_normalized(store):
    write_templates(
        store,
        {
            "fallback-key": {
                "name": None,
                "template": "# Entry",
                "category": 3,
                "tags": ["entry"],
            }
        },
    )

    templates = store.get_templates()

    assert templates["fallback-key"]["name"] == "fallback-key"
    assert templates["fallback-key"]["category"] == "default"
