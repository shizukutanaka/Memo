"""Regression tests for the ``memo.py interactive`` command.

Measured on origin/main 94d48a5: the command imported the nonexistent
``memo_interactive`` module and exited before rendering any interface.
The repository's intended implementation is ``memo_tui.py``: its module
documentation and IMPROVEMENTS_2025.md describe interactive memo
browsing/search with a menu fallback when the optional Textual
dependency is not installed. These tests exercise the real CLI in an
isolated HOME so the fallback cannot die at import time and the menu's
browsing paths use the store API that actually exists.
"""

import os
import subprocess
import sys
from pathlib import Path

MEMO_PY = Path(__file__).parent.parent / "memo.py"
MEMO_TUI_PY = Path(__file__).parent.parent / "memo_tui.py"


def run_cli(
    script: Path, home: Path, *args: str, input_text: str = ""
) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(home))
    return subprocess.run(
        [sys.executable, str(script), *args],
        input=input_text.encode("utf-8"),
        capture_output=True,
        env=env,
        timeout=15,
    )


def make_home(temp_dir: Path) -> Path:
    home = temp_dir / "home"
    home.mkdir()
    return home


def output_text(result: subprocess.CompletedProcess) -> str:
    return result.stdout.decode("utf-8", "replace") + result.stderr.decode("utf-8", "replace")


def test_interactive_command_starts_and_exits_cleanly(temp_dir):
    home = make_home(temp_dir)

    result = run_cli(MEMO_PY, home, "interactive", input_text="5\n")

    text = output_text(result)
    assert result.returncode == 0, text
    assert "Interactive Menu" in text
    assert "Goodbye!" in text
    assert "ModuleNotFoundError" not in text


def test_interactive_command_exits_cleanly_on_eof(temp_dir):
    home = make_home(temp_dir)

    result = run_cli(MEMO_PY, home, "interactive", input_text="")

    text = output_text(result)
    assert result.returncode == 0, text
    assert "Interactive Menu" in text
    assert "Goodbye!" in text
    assert "Traceback" not in text


def test_interactive_recent_memos_lists_stored_memo(temp_dir):
    home = make_home(temp_dir)
    probe = "interactive recent browsing probe"
    add_result = run_cli(MEMO_PY, home, "add", probe, "-c", "work")
    assert add_result.returncode == 0, output_text(add_result)

    result = run_cli(MEMO_PY, home, "interactive", input_text="2\n5\n")

    text = output_text(result)
    assert result.returncode == 0, text
    assert probe in text


def test_interactive_category_view_lists_stored_memo(temp_dir):
    home = make_home(temp_dir)
    probe = "interactive category browsing probe"
    add_result = run_cli(MEMO_PY, home, "add", probe, "-c", "work")
    assert add_result.returncode == 0, output_text(add_result)

    result = run_cli(MEMO_PY, home, "interactive", input_text="4\nwork\n5\n")

    text = output_text(result)
    assert result.returncode == 0, text
    assert probe in text


def test_memo_tui_entry_point_also_starts(temp_dir):
    home = make_home(temp_dir)

    result = run_cli(MEMO_TUI_PY, home, input_text="5\n")

    text = output_text(result)
    assert result.returncode == 0, text
    assert "Interactive Menu" in text
    assert "Goodbye!" in text
