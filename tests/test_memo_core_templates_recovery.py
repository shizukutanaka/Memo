"""Regression tests for MemoTemplate corruption recovery."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from memo_core import MemoTemplate


@pytest.fixture
def template_manager(tmp_path):
    storage = SimpleNamespace(data_dir=tmp_path)
    return MemoTemplate(storage)


def quarantines(template_manager):
    return list(template_manager.templates_file.parent.glob("templates.json.corrupt-*"))


def test_corrupt_templates_file_is_quarantined_before_save(template_manager):
    corrupt_content = b'{"custom": invalid json'
    template_manager.templates_file.write_bytes(corrupt_content)

    templates = template_manager.get_templates()

    assert "meeting" in templates
    assert "meeting" in json.loads(template_manager.templates_file.read_text(encoding="utf-8"))
    quarantine_files = quarantines(template_manager)
    assert len(quarantine_files) == 1
    assert quarantine_files[0].read_bytes() == corrupt_content

    assert template_manager.save_templates(
        {"replacement": {"name": "Replacement", "template": "# Replacement"}}
    )
    assert quarantine_files[0].read_bytes() == corrupt_content


def test_non_dict_templates_root_is_quarantined_and_defaults_restored(template_manager):
    template_manager.templates_file.write_text('["meeting"]', encoding="utf-8")

    templates = template_manager.get_templates()

    assert "meeting" in templates
    quarantine_files = quarantines(template_manager)
    assert len(quarantine_files) == 1
    assert quarantine_files[0].read_text(encoding="utf-8") == '["meeting"]'
    assert "meeting" in json.loads(template_manager.templates_file.read_text(encoding="utf-8"))


def test_invalid_utf8_templates_file_is_quarantined(template_manager):
    corrupt_content = b"\xff\xfe\x00"
    template_manager.templates_file.write_bytes(corrupt_content)

    templates = template_manager.get_templates()

    assert "meeting" in templates
    quarantine_files = quarantines(template_manager)
    assert len(quarantine_files) == 1
    assert quarantine_files[0].read_bytes() == corrupt_content


def test_empty_templates_file_recovers_defaults_without_quarantine(template_manager):
    template_manager.templates_file.write_bytes(b"")

    templates = template_manager.get_templates()

    assert "meeting" in templates
    assert quarantines(template_manager) == []
    assert "meeting" in json.loads(template_manager.templates_file.read_text(encoding="utf-8"))
