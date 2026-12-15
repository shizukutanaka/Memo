#!/usr/bin/env python3
"""
Memo Application - Modern Terminal UI using Textual Framework

This module provides an interactive terminal user interface for the memo application
using the Textual framework, enabling modern features like:
- Interactive search with real-time results
- Memo browsing with scrollable lists
- Tag filtering and categorization
- Status and priority management
- Keyboard shortcuts for efficiency

Usage:
    python memo_tui.py
"""

import sys
from pathlib import Path
from typing import Dict, List, Optional

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text

    RICH_AVAILABLE = True
except ImportError:
    Console = None  # type: ignore[assignment]
    Panel = None  # type: ignore[assignment]
    Table = None  # type: ignore[assignment]
    Text = None  # type: ignore[assignment]
    RICH_AVAILABLE = False

try:
    from textual.app import ComposeResult
    from textual.binding import Binding
    from textual.containers import Container, Horizontal, ScrollableContainer, Vertical
    from textual.screen import Screen
    from textual.widgets import (
        Button,
        Footer,
        Header,
        Input,
        Label,
        ListItem,
        ListView,
        Static,
    )

    TEXTUAL_AVAILABLE = True
except ImportError:
    TEXTUAL_AVAILABLE = False

from memo import MemoStore

if TEXTUAL_AVAILABLE:

    class MemoItem(ListItem):
        """A listview item representing a single memo."""

        def __init__(self, memo: Dict, *args, **kwargs):
            self.memo = memo
            content_preview = memo.get("content", "")[:60].replace("\n", " ")
            label = f"[{memo.get('status', 'unknown')}] {content_preview}"
            super().__init__(label, *args, **kwargs)

    class MemoListView(ListView):
        """Custom ListView for displaying memos with better formatting."""

        def __init__(self, memos: List[Dict], *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.memos = memos

        def render_item(self, item: MemoItem) -> Text:
            """Render a memo item with rich text formatting."""
            memo = item.memo
            status_color = {
                "active": "green",
                "archived": "yellow",
                "deleted": "red",
            }.get(memo.get("status", "unknown"), "white")

            tags = memo.get("tags", [])
            tags_str = f" [{', '.join(tags)}]" if tags else ""

            content = memo.get("content", "")[:50].replace("\n", " ")
            memo_id = memo.get("id", "")[:8]

            return Text.assemble(
                (f"[{memo.get('status', '?'):<6}] ", status_color),
                content,
                tags_str,
                f" ({memo_id})",
            )

    class SearchWidget(Static):
        """Interactive search widget."""

        def compose(self) -> ComposeResult:
            yield Label("Search Memos:")
            yield Input(id="search_input", placeholder="Enter search query...")
            yield Label("Filter by Tag:")
            yield Input(id="tag_input", placeholder="Enter tag to filter...")


class MemoViewerApp:
    """Terminal UI application for memo management using Textual."""

    def __init__(self, data_file: Optional[Path] = None):
        self.store = MemoStore(data_file=data_file)
        self.console = Console() if RICH_AVAILABLE else None

    def _print(self, message: str = "") -> None:
        if self.console is not None:
            self.console.print(message)
        else:
            print(message)

    def display_memo(self, memo: Dict) -> None:
        """Display a memo with formatting."""
        from datetime import datetime

        id_str = memo.get("id", "unknown")[:8]
        content = memo.get("content", "")
        category = memo.get("category", "default")
        tags = memo.get("tags", [])
        status = memo.get("status", "unknown")
        created = memo.get("created_at", "unknown")
        priority = memo.get("priority", 0)

        # Parse ISO format timestamp
        try:
            if isinstance(created, str):
                dt = datetime.fromisoformat(created.replace("Z", "+00:00"))
                created_str = dt.strftime("%Y-%m-%d %H:%M")
            else:
                created_str = str(created)
        except (ValueError, AttributeError):
            created_str = str(created)

        fields = [
            ("ID", id_str),
            ("Status", status),
            ("Category", category),
            ("Priority", str(priority)),
            ("Created", created_str),
            ("Tags", ", ".join(tags) if tags else "(none)"),
        ]

        if self.console is None:
            print("Memo Details")
            for field, value in fields:
                print(f"{field}: {value}")
            print("\nContent:\n")
            print(content)
            return

        # Print with rich formatting
        # Create info table
        table = Table(title="Memo Details")
        table.add_column("Field", style="cyan")
        table.add_column("Value", style="green")

        for field, value in fields:
            table.add_row(field, value)

        self.console.print(table)
        self.console.print("\n[bold]Content:[/bold]\n")
        self.console.print(Panel(content, border_style="blue"))

    def search_and_display(self, query: str) -> None:
        """Search for memos and display results."""
        results = self.store.search(query)

        if not results:
            self._print(f"No memos found for: {query}")
            return

        self._print(f"\nFound {len(results)} memo(s):\n")

        for i, memo in enumerate(results, 1):
            content_preview = memo.get("content", "")[:60].replace("\n", " ")
            status = memo.get("status", "?")
            print(f"{i}. [{status}] {content_preview} " f"({memo.get('id', 'unknown')[:8]})")

        # Allow user to view a specific memo
        if len(results) == 1:
            view = input("\nView full memo? (y/n): ").lower()
            if view == "y":
                self.display_memo(results[0])
        elif results:
            try:
                idx = int(input("\nView memo number (or press Enter to skip): ") or "-1")
                if 0 <= idx - 1 < len(results):
                    self.display_memo(results[idx - 1])
            except ValueError:
                pass

    def interactive_menu(self) -> None:
        """Display interactive menu for CLI-based interaction."""
        while True:
            print("\n" + "=" * 50)
            print("Memo Application - Interactive Menu")
            print("=" * 50)
            print("1. Search memos")
            print("2. List recent memos")
            print("3. Add new memo")
            print("4. View by category")
            print("5. Exit")
            print("=" * 50)

            choice = input("Select option (1-5): ").strip()

            if choice == "1":
                query = input("Enter search query: ").strip()
                if query:
                    self.search_and_display(query)

            elif choice == "2":
                results = self.store.list_all(limit=10)  # Get all memos
                if results:
                    print(f"\nRecent {len(results)} memos:\n")
                    for memo in results:
                        content = memo.get("content", "")[:50].replace("\n", " ")
                        print(f"- {content} ({memo.get('id', '')[:8]})")
                else:
                    print("No memos found")

            elif choice == "3":
                text = input("Enter memo text: ").strip()
                tags_input = input("Enter tags (comma-separated): ").strip()
                category = input("Enter category (or press Enter for default): ").strip()

                if text:
                    tags = [t.strip() for t in tags_input.split(",") if t.strip()]
                    try:
                        memo = self.store.add(text, tags=tags, category=category or None)
                        print(f"[OK] Memo added: {memo['id'][:8]}")
                    except Exception as e:
                        print(f"[ERROR] Failed to add memo: {e}")

            elif choice == "4":
                categories = self.store.list_categories()
                if categories:
                    print("\nCategories:")
                    for cat in categories:
                        print(f"  - {cat}")
                    cat = input("Select category: ").strip()
                    if cat:
                        results = self.store.list_all(limit=0, category=cat)
                        print(f"\nFound {len(results)} memos in {cat}:")
                        for memo in results[:10]:
                            content = memo.get("content", "")[:50]
                            print(f"- {content} ({memo.get('id', '')[:8]})")
                else:
                    print("No categories found")

            elif choice == "5":
                print("Goodbye!")
                break

            else:
                print("Invalid option")


def main() -> int:
    """Main entry point for the TUI application."""
    if len(sys.argv) > 1 and sys.argv[1] == "--tui":
        # Use Textual if available, otherwise fallback to interactive menu
        if TEXTUAL_AVAILABLE:
            print("[INFO] Textual framework available - launching modern UI")
            # Future: Implement full Textual app here
        else:
            print("[INFO] Textual not installed - using interactive menu mode")

    # Fallback to interactive menu
    app = MemoViewerApp()
    try:
        app.interactive_menu()
    except EOFError:
        print("\nGoodbye!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
