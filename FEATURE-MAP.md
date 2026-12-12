# FEATURE-MAP — Memo

Measured map of this repository's features, entry points, and limits.
Every identifier below was verified against the current code (grep / run)
on 2026-12-12. Values that could not be verified are marked "unconfirmed".

Memo is a local memo manager. The shipped product per `README.md` is the
CLI in `memo.py` plus the library API in `memo_api.py`. The repository
also contains several standalone tools (`backup.py`, `memo_system.py`,
`memo_core.py`, sync modules, a TUI) that are **not** wired into the
`memo` CLI; they are listed separately in §1.4 so they are not mistaken
for CLI features.

## 1. Feature list

### 1.1 CLI — `memo.py` (installed as the `memo` command, `pyproject.toml` `[project.scripts]`)

Run in place: `python memo.py <command>` from the repository root.
Parser: `main()` in `memo.py` (argparse, `add_subparsers(dest="command")`).

| Command | What it does | Key arguments / identifiers | Notes |
|---|---|---|---|
| `add` | Add a memo | `text` (joined; stdin if omitted), `-c/--category` | `#tag` and links are extracted from the text by `parse_tags_and_links`; prints `Added: [<id first 8 chars>] ...` |
| `list` | List recent memos | `-n/--limit`, `--from`, `--to`, `-c/--category`, `-s/--status` (repeatable), `-t/--tag`, `--preset`, `-v/--verbose` | Default limit **20** (CLI layer; `MemoStore.list_all` default is 50) |
| `search` | Search memos | `query`, `--regex`, `--case-sensitive`, `--whole-word`, `--fuzzy`, `--from/--to`, `-s/--status`, `-t/--tag`, `--preset`, `-n/--limit` | Queries of 1–2 chars use literal body matching, newest first; ≥3 chars use FTS5/BM25 (`MemoStore.search`, branch on `len(query) < 3`) |
| `tag` | Search by tag | `tag`, `--status` | Backed by `MemoStore.search_by_tag` |
| `delete` | Delete a memo | `id` (partial ID allowed) | ID resolution via `MemoStore.resolve_id`; ambiguous prefixes are reported, not guessed |
| `edit` | Edit a memo | `id`, `-t/--text` (interactive prompt if omitted) | |
| `duplicate` | Duplicate a memo | `id` | `MemoStore.duplicate_memo` |
| `merge` | Merge multiple memos into one | `ids...` | `MemoStore.merge_memos`, default separator `"\n\n---\n\n"` |
| `split` | Split a memo into several | `id` | `MemoStore.split_memo`, default delimiter `"\n\n"` |
| `export` | Export memos | `format` ∈ `json, csv, md, markdown, html, txt`; `-o/--output`, `--from/--to`, `-c/--category`, `-s/--status`, `-t/--tag` | stdout when `-o` is omitted |
| `import` | Import memos from a file | `file`, `-f/--format` ∈ `json, csv` (default `json`), `--category`, `--status`, `-t/--tag` | File size cap: `MAX_IMPORT_FILE_SIZE` = 32 MiB (`memo.py`) |
| `stats` | Show statistics | `--days` (default **30**), `--category`, `--export` | `generate_stats_report` / `show_statistics` |
| `analyze` | Advanced analytics | `type` ∈ `trends, habits, network, productivity`; `--days` (default 30) | `analyze_trends` / `analyze_habits` / `analyze_network` / `analyze_productivity` |
| `categories` | List all categories with counts | — | `MemoStore.list_categories` |
| `interactive` | Interactive browsing mode | — | **Measured broken**: it imports `memo_interactive`, which does not exist in this tree, so the command fails with `ModuleNotFoundError` (verified by running it, 2026-12-12) |
| `status` | Update one memo's status | `id`, `status` ∈ `active, completed, archived` | `MemoStore.update_status` |
| `bulk status` | Bulk status update | `status`, `--category`, `-t/--tag`, … | `MemoStore.update_status_bulk` |
| `bulk tags` | Bulk add/remove tags | — | `MemoStore.update_tags_bulk` |
| `filter save/apply/delete/list/export/import/rename/duplicate` | Manage saved filter presets | preset name, filter options | Presets live in config key `filters.presets` and can be applied from `list`/`search` via `--preset` |
| `templates list/new/add/delete` | Manage memo templates | template key, variables | Stored in `~/.memo/templates.json`; `MemoStore.get_templates` / `create_from_template` / `add_template` / `delete_template` |
| `backup create` | Create a backup | `-l/--label` | `MemoStore.create_backup`; backups under `~/.memo/backups` |
| `backup list` | List backups | — | `MemoStore.list_backups` |
| `backup restore` | Restore from a backup | `backup` (file name or list number) | `MemoStore.restore_backup` |
| `link add/remove/show` | Manage links between memos | `source`, `target`, `memo_id`, `-b/--backlinks` | `MemoStore.add_link` / `remove_link` / `get_linked_memos` / `get_backlinks` |

Memo record fields (SQLite table `memos`, FTS mirror `memos_fts`):
`id`, `content`, `category`, `tags`, `status`, `priority`, `created_at`,
`updated_at`, `checksum`. Statuses are exactly
`VALID_STATUSES = {"active", "completed", "archived"}` (`memo.py`).

### 1.2 Library API — `memo_api.py` (the only supported import surface)

Compatibility policy: `docs/API.md`; pinned by `tests/test_public_api.py`.
Implementation lives in `memo.py` (`MemoStore`, module functions) and
`memo_errors.py` (error hierarchy). Standard library only.

| Surface | Identifiers |
|---|---|
| Storage | `MemoStore(data_file=None)` — default DB `~/.memo/memos.db`; `VALID_STATUSES` |
| CRUD | `add`, `get_by_id`, `resolve_id`, `edit`, `delete`, `add_batch` |
| Listing / search | `list_all(limit=50, ...)`, `search(...)`, `search_by_tag`, `list_categories` |
| Status / tags | `update_status`, `update_status_bulk`, `archive_memo`, `unarchive_memo`, `complete_memo`, `update_tags_bulk` |
| Combine | `duplicate_memo`, `merge_memos`, `split_memo` |
| Links | `get_linked_memos`, `get_backlinks`, `add_link`, `remove_link` |
| Templates | `get_templates`, `create_from_template`, `add_template`, `delete_template` |
| Reminders | `get_due_reminders`, `list_reminders`, `update_reminder` (no CLI command exposes reminders) |
| Backup | `create_backup`, `restore_backup`, `list_backups` |
| Module functions | `export_memos(memos, format_type)` (formats `json, csv, md/markdown, html, txt`; unknown format returns `""`), `import_memos(store, file_path, format_type, ...)` (`json`/`csv`), `generate_stats_report`, `analyze_trends`, `analyze_habits`, `analyze_network`, `analyze_productivity`, `parse_tags`, `parse_tags_and_links` |
| Errors | `MemoError`, `ValidationError`, `MemoValidationError`, `SecurityError`, `StorageError`, `NotFoundError`, `DuplicateError`, `RateLimitError` |
| Version | `memo_api.__version__` (distribution `memo-app`, 1.1.0 in `pyproject.toml`) |

### 1.3 Data layout (measured by running `add`/`list` with a scratch HOME)

`MemoStore.__init__` creates `~/.memo/` (mode `0o700`) containing:

| Path | Contents |
|---|---|
| `~/.memo/memos.db` | SQLite database (tables incl. `memos`, `memos_fts`) |
| `~/.memo/memos.lock` | Lock file for `FileLock` (lock timeout default 10.0 s, retry 0.1 s — config `limits.*`) |
| `~/.memo/templates.json` | Templates |
| `~/.memo/backups/` | Backups created by `MemoStore.create_backup` |
| `~/.memo/logs/` | Rotating logs (config `logging`: 5 MB × 5 files) |
| `~/.memo/corrupted.jsonl` | Quarantine target for corrupt records (`MemoStore.corrupted_file`); an empty DB file at startup is quarantined to `memos.db.corrupt-<timestamp>` |
| `~/.memo/config.json` | Configuration (`config.Config`, defaults in `Config._get_default_config`) |

Configuration is read through `Config.get("section.key", default)` with
dot-separated keys (sections: `display`, `behavior`, `limits`, `storage`,
`logging`, `performance`, `export`, `filters`, `aliases`, `editor`,
`billing`). Optional enhancement modules are imported by `memo.py` under
the `IMPROVEMENTS_AVAILABLE` flag (`memo_security.SecurityValidator`,
`memo_integrity`, `memo_performance`, `memo_enhanced_utils`,
`memo_errors`); if they fail to import, the CLI falls back to the
built-in validation in `MemoStore`.

### 1.4 Standalone tools in the same repository (not part of the `memo` CLI)

| Entry point | What it is | Identifiers |
|---|---|---|
| `python backup.py [--data-dir PATH] <cmd>` | Standalone backup/sync CLI for a data directory. Commands: `backup, list, describe, verify, report, restore, cleanup, diff, schedule, sync` | `backup.BackupManager`, `backup.SyncManager` (dispatch in `backup.py` `__main__`) |
| `python memo_system.py` | A separate, larger standalone system (own argparse CLI, i18n via `i18n.py`, security levels, key management, billing). Subcommands include `add, list, search, get, delete, status, export, billing (checkout/show), rotate, verify, list-backups, restore, verify-backups, init-admin, login, logout, maintenance, health` (names are localized through `i18n`) | `memo_system.MemoSystemCLI`, `SecurityLevel`, `AccessLevel` |
| `memo_core.py` | Alternative core library (JSON-oriented storage) used by the root-level suites `test_memo_core_suite.py` and `tests/test_memo_core*.py` | `MemoCore`, `MemoStorage`, `MemoCollection`, `MemoTemplate`, `MemoValidator` |
| `python memo_tui.py` | Textual terminal UI (optional extra `tui`: textual/rich). Degrades gracefully when Textual is absent (`TEXTUAL_AVAILABLE`) | `memo_tui.main` |
| `cloud_sync.py` | Local-first sync library: local filesystem and WebDAV targets, last-write-wins | `CloudSyncManager`, `LocalSyncTarget`, `WebDAVSyncTarget`, `create_local_sync`, `create_webdav_sync` (optional extra `sync`: requests) |
| `delta_sync.py` | Delta tracking/compression helpers for sync | `DeltaTracker`, `DeltaCompression`, `DeltaSyncManager` |
| `incremental_backup.py` | Incremental backup library + `__main__` demo | `IncrementalBackup` |
| `python migrate_to_sqlite.py` | One-shot migration tool | `migrate_to_sqlite.main` |
| Web assets | `templates/index.html`, `static/memo_app.js`, `static/styles.css`, `static/design-tokens.css` exist, but **no HTTP server is implemented in this repository** (`docs/API.md`: `api_documentation.yaml` describes a planned HTTP API) | — |

## 2. Core flow — first success (measured)

The product's first success is: install nothing, add one memo, see it listed.

| Step | Operation | Identifier / expected result |
|---|---|---|
| 1 | Clone the repo and `cd` into it (no build, no required dependencies; Python ≥ 3.9) | `README.md` |
| 2 | `python memo.py add "Test memo about github" -c work` | Creates `~/.memo/memos.db` automatically; prints `Added: [<first 8 chars of ID>] ... - Test memo about github` |
| 3 | `python memo.py list` | The memo appears as `[<id8>] <date> ✎ [work] - Test memo about github` |
| 4 | `python memo.py search github` | The memo is found (FTS5; short 1–2 char queries fall back to literal matching) |

Steps 2–3 were run and confirmed in this environment on 2026-12-12
(scratch `HOME`, real CLI). Step count: **3 commands** after cloning
(add → list → search). This is a measured value for the CLI path, not a
design estimate. The `interactive` command is not part of the working
flow (see §1.1: it currently fails with `ModuleNotFoundError`).

## 3. Limits and constants

All values are from the code named in the right column.

| Item | Value | Source |
|---|---|---|
| Memo text size limit (config) | `limits.max_memo_bytes` = **16384** bytes | `config.Config._get_default_config` |
| Tags per memo (config) | `limits.max_tags_per_memo` = **32** | `config.Config._get_default_config` |
| Statuses | `active`, `completed`, `archived` only | `memo.VALID_STATUSES` |
| CLI `list` default limit | **20** | `memo.main` (`effective_limit` fallback) |
| `MemoStore.list_all` default limit | **50** | `memo.MemoStore.list_all` |
| `stats` / `analyze` default period | **30** days | argparse defaults in `memo.main` |
| Import file size cap | **32 MiB** | `memo.MAX_IMPORT_FILE_SIZE` |
| Short-query threshold | queries with `len(query) < 3` use literal fallback search instead of FTS5 | `memo.MemoStore.search` |
| Lock timeout / retry interval | **10.0 s** / **0.1 s** (config `limits.lock_timeout_seconds` / `limits.lock_retry_interval_seconds`) | `config` defaults, read in `MemoStore.__init__` |
| Auto-backup retention (MemoStore) | `backup.keep_count` default **10** | `config` defaults → `MemoStore.backup_count`, enforced by `_clean_old_backups` |
| Text preview length (display) | `display.max_text_preview` = **100** chars | `config` defaults |
| Log rotation | **5 MB** × **5** files (`logging.max_log_size_mb`, `logging.backup_count`) | `config` defaults |
| Cache (config) | TTL **300 s**, max **1000** items (`performance.*`) | `config` defaults |
| `backup.py` restore/verify caps | member **32 MiB**, total **32 MiB** (`MAX_RESTORE_MEMBER_SIZE`, `MAX_RESTORE_TOTAL_SIZE`; verify mirrors them); metadata cap **32 MiB** (`MAX_BACKUP_METADATA_SIZE`); display name ≤ **255**, checksum ≤ **128** chars | `backup.py` module constants |
| `incremental_backup.py` caps | restore decompressed cap **256 MiB** (`MAX_RESTORE_DECOMPRESSED_SIZE`); default retention **30** days | `incremental_backup.py` |
| `cloud_sync.py` remote file cap | **32 MiB** (`MAX_REMOTE_FILE_SIZE`) | `cloud_sync.py` |
| `memo_core.py` validation caps | text ≤ **100000** chars (`MAX_TEXT_LENGTH`), tags ≤ **50** (`MAX_TAGS`), tag ≤ **50** chars, category ≤ **100** chars | `memo_core.MemoValidator` |

Unconfirmed: none of the numbers above — each was read from the cited
definition. GUI/TUI click counts are not applicable (no GUI; the TUI is
an optional extra and its flows were not measured).

## 4. How to re-verify this map

- **Test suite** (the suite `pytest.ini` collects, `testpaths = tests`):
  ```bash
  /home/hatch/tmp-swe21/memo-venv/bin/python -m pytest tests/
  ```
  Baseline measured 2026-12-12: **429 passed** (run with `--no-cov -q`;
  `pytest.ini` also configures a coverage gate of ≥20% for `memo.py`
  when coverage is enabled). Root-level suites `test_memo_core_suite.py`,
  `test_memo_system.py`, `test_search_fts.py` sit outside `testpaths`
  and are run explicitly when needed.
- **CLI smoke test** (first-success flow, §2):
  ```bash
  HOME=$(mktemp -d) python memo.py add "probe" -c work
  HOME=<same dir> python memo.py list
  HOME=<same dir> python memo.py search probe
  ```
- **Command inventory**: `python memo.py --help` and
  `python memo.py <command> --help`; compare with §1.1. Subcommand
  parsers are all in `memo.main` (`grep -n "add_parser" memo.py`).
- **Public API inventory**: `python -c "import memo_api; print(memo_api.__all__)"`,
  cross-checked by `tests/test_public_api.py`.
- **Limits**: re-grep the constants named in §3, e.g.
  `grep -n "MAX_IMPORT_FILE_SIZE" memo.py`,
  `grep -n "MAX_RESTORE_MEMBER_SIZE\|MAX_BACKUP_METADATA_SIZE" backup.py`,
  and the defaults dict in `config.Config._get_default_config`.
