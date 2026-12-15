#!/usr/bin/env python3
"""Backup and sync functionality for memo application."""

import json
import memo_json
import os
import shutil
import logging
from logging.handlers import RotatingFileHandler
from contextlib import suppress
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import tempfile
import zipfile
import hashlib


# Restore writes archive members to disk; a crafted archive can expand to
# far more than its on-disk size (a "zip bomb"), so extraction is bounded
# per member and in total, and oversize archives are refused outright
# instead of being silently truncated or partially trusted. The bounds use
# the same 32 MiB whole-dataset materialization scale as imports
# (memo.MAX_IMPORT_FILE_SIZE): a backup holds the user's JSON data files,
# whose realistic total is far below this.
MAX_RESTORE_MEMBER_SIZE = 32 * 1024 * 1024
MAX_RESTORE_TOTAL_SIZE = 32 * 1024 * 1024

# Verification hashes decompressed member data without writing it to
# disk, so it cannot be disk-filled, but an unbounded member would still
# be materialized in memory and hashed without limit. Verification is
# therefore bounded by the same per-member and total limits as restore:
# an archive restore would refuse can never verify as usable, and the
# hashing itself stops as soon as a limit is crossed instead of reading
# the rest.
MAX_VERIFY_MEMBER_SIZE = MAX_RESTORE_MEMBER_SIZE
MAX_VERIFY_TOTAL_SIZE = MAX_RESTORE_TOTAL_SIZE

# backup_metadata.json is a small index the app writes itself (one
# short entry per backed-up file), but readers used to decompress it
# whole with zf.read(): a crafted archive can hide a metadata member
# that expands to hundreds of MiB. Metadata reads are therefore
# bounded too, at the same 32 MiB scale: that still leaves room for
# on the order of a hundred thousand file entries, far beyond any
# realistic backup.
MAX_BACKUP_METADATA_SIZE = 32 * 1024 * 1024

# Display bounds for values that reach the terminal through the CLI
# describe listing. The app writes file names that are basenames of
# its own data files, so no legitimate name approaches the
# filesystem's 255-byte component limit, and it writes checksums that
# are sha256 hex digests (64 chars). A metadata value outside those
# shapes is not something the app produced and must not be printed
# as if it were.
MAX_DISPLAY_NAME_LENGTH = 255
MAX_DISPLAY_CHECKSUM_LENGTH = 128


class BackupManager:
    """Handle backup and restore operations for memo data."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = data_dir or (Path.home() / ".memo")
        self.backup_dir = self.data_dir / "backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir = self.data_dir / "logs"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.logger = self._setup_logger()

    def create_backup(self, name: Optional[str] = None) -> Path:
        """Create a backup of all memo data."""
        timestamp = datetime.now(timezone.utc)
        if name is None:
            name = f"backup_{timestamp.strftime('%Y%m%d_%H%M%S')}"

        backup_file = self.backup_dir / f"{name}.zip"

        data_files = []
        aggregate_hasher = hashlib.sha256()

        for file_path in sorted(self.data_dir.glob("*.json*")):
            if file_path.is_file() and file_path.parent == self.data_dir:
                checksum = self._compute_file_checksum(file_path)
                aggregate_hasher.update(checksum.encode("utf-8"))
                stat = file_path.stat()
                data_files.append(
                    {
                        "name": file_path.name,
                        "bytes": stat.st_size,
                        "checksum": checksum,
                        "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                    }
                )

        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile("w+b", delete=False, dir=self.backup_dir, suffix=".zip") as tmp:
                tmp_path = Path(tmp.name)
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for file_info in data_files:
                    source_path = self.data_dir / file_info["name"]
                    if not source_path.exists():
                        self.logger.warning("Skipping missing file %s during backup", source_path)
                        continue
                    zf.write(source_path, file_info["name"])

                metadata = {
                    "created": timestamp.isoformat(),
                    "files": data_files,
                    "aggregate_checksum": aggregate_hasher.hexdigest(),
                }
                zf.writestr("backup_metadata.json", json.dumps(metadata, indent=2))

            tmp_path.replace(backup_file)
            self.logger.info("Created backup %s with %d files", backup_file.name, len(data_files))
            return backup_file
        except Exception as exc:
            self.logger.error("Failed to create backup %s: %s", backup_file.name, exc)
            if tmp_path:
                with suppress(OSError):
                    tmp_path.unlink()
            raise

    def _read_backup_metadata(self, zf: zipfile.ZipFile):
        """Read and parse backup_metadata.json with a size bound.

        The declared size is checked up front and the read itself
        counts actual bytes against MAX_BACKUP_METADATA_SIZE, the
        same belt-and-suspenders shape as the restore and
        verification bounds (declared sizes can under-report).
        Raises ValueError when the member expands past the limit;
        KeyError and json.JSONDecodeError propagate as before.
        """
        info = zf.getinfo("backup_metadata.json")
        if info.file_size > MAX_BACKUP_METADATA_SIZE:
            raise ValueError(
                f"backup_metadata.json declares {info.file_size} bytes, "
                f"over the {MAX_BACKUP_METADATA_SIZE} byte metadata limit"
            )
        chunks: List[bytes] = []
        total = 0
        with zf.open(info) as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                total += len(chunk)
                if total > MAX_BACKUP_METADATA_SIZE:
                    raise ValueError(
                        "backup_metadata.json expands past the "
                        f"{MAX_BACKUP_METADATA_SIZE} byte metadata limit"
                    )
                chunks.append(chunk)
        return memo_json.loads(b"".join(chunks))

    @staticmethod
    def _normalize_iso_datetime(value) -> Optional[str]:
        """Return a datetime string's canonical ISO form, or None.

        Anything that is not a non-empty ISO-format string (crafted
        or partial metadata) normalizes to None = unknown, so a raw
        value can never pose as a real date or carry terminal escape
        sequences into printed output.
        """
        if isinstance(value, str) and value:
            try:
                return datetime.fromisoformat(value).isoformat()
            except ValueError:
                return None
        return None

    @staticmethod
    def _normalize_created(metadata) -> Optional[str]:
        """Return metadata's "created" as a canonical ISO string, or None.

        A "created" that is missing, not a string, or not ISO format
        (crafted or partial metadata) normalizes to None = unknown.
        The raw value must never reach callers: list_backups sorts on
        it (raw None/list values crashed the sort, and a non-ISO
        string posed as a real date), and describe_backup's result is
        printed verbatim, so a raw string could carry terminal escape
        sequences or a fake date into the terminal. Both surfaces use
        this one helper so they can never drift apart again.
        """
        if not isinstance(metadata, dict):
            return None
        return BackupManager._normalize_iso_datetime(metadata.get("created"))

    @staticmethod
    def _normalize_display_name(value) -> Optional[str]:
        """Return a file name that is safe to print, or None.

        Names reach the terminal through the CLI describe listing, so
        a crafted metadata (or archive member) name must not carry
        control characters: ESC sequences rewrite the screen and a
        newline injects fake listing lines. Anything that is not a
        plausible file name normalizes to None and prints as "-".
        """
        if not isinstance(value, str) or not value:
            return None
        if len(value) > MAX_DISPLAY_NAME_LENGTH:
            return None
        if any(ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F for ch in value):
            return None
        return value

    @staticmethod
    def _sanitize_issue_name(value, limit: int = MAX_DISPLAY_NAME_LENGTH) -> str:
        """Render an archive/metadata-derived value safe for an issue string.

        Issue strings are printed verbatim by the CLI, so a crafted
        name (or expected checksum) must not carry control characters
        into them: ESC sequences rewrite the screen and a newline
        injects a fake issue line. Unlike the display surfaces, which
        drop an implausible name to "-", an issue is a diagnostic and
        the value identifies which file failed, so it is kept in a
        safe form instead of dropped: control characters are shown as
        \\xNN escapes and the result is truncated at the given bound
        with an ellipsis marker. A plausible value passes through
        unchanged, so legitimate issue wording is byte-identical to
        before. A non-string value (a crafted metadata "name" of the
        wrong type) is rendered with repr(), which already escapes
        the strings it contains, and passes through the same
        truncation.
        """
        text = value if isinstance(value, str) else repr(value)
        escaped = "".join(
            ch if not (ord(ch) < 0x20 or 0x7F <= ord(ch) <= 0x9F) else f"\\x{ord(ch):02x}"
            for ch in text
        )
        if len(escaped) > limit:
            escaped = escaped[:limit] + "..."
        return escaped

    @staticmethod
    def _normalize_display_checksum(value) -> Optional[str]:
        """Return a checksum that is safe to print, or None.

        The app only ever writes hex digests; anything else found in
        metadata is not a checksum and must not pose as one in
        printed output.
        """
        if not isinstance(value, str) or not value:
            return None
        if len(value) > MAX_DISPLAY_CHECKSUM_LENGTH:
            return None
        if any(ch not in "0123456789abcdefABCDEF" for ch in value):
            return None
        return value

    @staticmethod
    def _normalize_display_size(value) -> Optional[int]:
        """Return a file size that is safe to print, or None.

        The app writes byte counts as non-negative ints; anything
        else found in metadata (a string, a bool, a negative, a
        float such as NaN) is not a size the app produced and must
        not reach printed output or a JSON dump as if it were one.
        Shared by every display surface built from metadata file
        entries (describe's "files", compare_backups' result) so the
        surfaces can never drift apart.
        """
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return None
        return value

    def _normalize_file_entry(self, entry) -> Optional[Dict]:
        """Return one metadata "files" entry made safe to display.

        describe_backup's result is printed verbatim by the CLI, so
        the nested metadata entries need the same treatment "created"
        got: each field is validated on its own and an implausible
        value becomes None (printed as "-") instead of reaching the
        terminal raw. A bare string entry is tolerated as a name-only
        entry (the same tolerance get_backup_index applies); anything
        else that is not an object carries no displayable fields and
        normalizes to None.
        """
        if isinstance(entry, str):
            name = self._normalize_display_name(entry)
            if name is None:
                return None
            return {"name": name, "bytes": None, "checksum": None, "modified": None}
        if not isinstance(entry, dict):
            return None
        return {
            "name": self._normalize_display_name(entry.get("name")),
            "bytes": self._normalize_display_size(entry.get("bytes")),
            "checksum": self._normalize_display_checksum(entry.get("checksum")),
            "modified": self._normalize_iso_datetime(entry.get("modified")),
        }

    def list_backups(self) -> List[Dict]:
        """List all available backups."""
        backups = []

        for backup_file in self.backup_dir.glob("*.zip"):
            try:
                with zipfile.ZipFile(backup_file, 'r') as zf:
                    if "backup_metadata.json" in zf.namelist():
                        metadata = self._read_backup_metadata(zf)
                        if not isinstance(metadata, dict):
                            # A metadata JSON that parses to a
                            # non-object has no "files"/"created" to
                            # read; the .get() calls below used to
                            # raise AttributeError and take down the
                            # whole listing for every backup. Treat it
                            # like unparseable metadata (the ValueError
                            # is caught below: warn and skip this one
                            # backup). describe_backup can still
                            # describe such an archive from its
                            # members, so nothing is lost.
                            raise ValueError(
                                "backup_metadata.json is not a JSON object"
                            )
                        files_meta = metadata.get("files", [])
                        total_files = len(files_meta) if isinstance(files_meta, list) else 0
                        checksum = metadata.get("aggregate_checksum") or metadata.get("checksum")
                        backups.append({
                            "name": backup_file.stem,
                            "path": backup_file,
                            # Normalized via _normalize_created: an
                            # unparseable "created" becomes None
                            # (unknown) instead of crashing the sort
                            # below or posing as a real date.
                            "created": self._normalize_created(metadata),
                            "size": backup_file.stat().st_size,
                            "files": files_meta,
                            "file_count": total_files,
                            "checksum": checksum,
                        })
                    else:
                        # Legacy backup without metadata
                        stat = backup_file.stat()
                        backups.append({
                            "name": backup_file.stem,
                            "path": backup_file,
                            "size": stat.st_size,
                            "files": [],
                            "checksum": None,
                        })
            except (zipfile.BadZipFile, json.JSONDecodeError, ValueError) as exc:
                self.logger.warning("Failed to read backup %s: %s", backup_file, exc)
                continue

        # Newest first. Unknown creation times (None) key as "", the
        # same slot legacy entries without metadata already occupy, so
        # they land at the end of the listing: an undated backup must
        # not pose as the newest, and the key is always a string so the
        # comparison itself can never raise.
        return sorted(backups, key=lambda x: x.get("created") or "", reverse=True)

    def get_backup_index(self, backup_name: str) -> Optional[Dict[str, Any]]:
        """Return normalized file metadata for a backup."""
        backup_file = self.backup_dir / f"{backup_name}.zip"
        if not backup_file.exists():
            return None

        index: Dict[str, Dict[str, Optional[Any]]] = {}
        aggregate_checksum: Optional[str] = None

        with zipfile.ZipFile(backup_file, "r") as zf:
            metadata = None
            if "backup_metadata.json" in zf.namelist():
                try:
                    metadata = self._read_backup_metadata(zf)
                except (json.JSONDecodeError, ValueError):
                    metadata = None

            files_meta = metadata.get("files") if isinstance(metadata, dict) else None
            if isinstance(files_meta, list) and files_meta:
                for entry in files_meta:
                    if isinstance(entry, dict):
                        name = entry.get("name")
                        if not isinstance(name, str) or not name:
                            # The app only writes string file names.
                            # A non-string "name" cannot identify a
                            # file, and using it as an index key is
                            # worse than skipping it: an unhashable
                            # value (list/dict) raised TypeError here,
                            # and a hashable non-string (int) crashed
                            # compare_backups' sorted() when mixed
                            # with string names.
                            continue
                        index[name] = {
                            "checksum": entry.get("checksum"),
                            "bytes": entry.get("bytes"),
                            "modified": entry.get("modified"),
                        }
                    elif isinstance(entry, str):
                        index[entry] = {
                            "checksum": None,
                            "bytes": None,
                            "modified": None,
                        }

                aggregate_checksum = metadata.get("aggregate_checksum") if isinstance(metadata, dict) else None
                if not aggregate_checksum and isinstance(metadata, dict):
                    aggregate_checksum = metadata.get("checksum")
            else:
                aggregate_hasher = hashlib.sha256()
                for info in zf.infolist():
                    if info.filename == "backup_metadata.json":
                        continue
                    checksum = self._compute_stream_checksum(
                        zf.open(info.filename), max_bytes=MAX_VERIFY_MEMBER_SIZE
                    )
                    aggregate_hasher.update(checksum.encode("utf-8"))
                    index[info.filename] = {
                        "checksum": checksum,
                        "bytes": info.file_size,
                        "modified": datetime(*info.date_time, tzinfo=timezone.utc).isoformat(),
                    }
                aggregate_checksum = aggregate_hasher.hexdigest() if index else None

        return {
            "files": index,
            "aggregate_checksum": aggregate_checksum,
        }

    def describe_backup(self, backup_name: str) -> Optional[Dict]:
        """Return detailed metadata for a backup."""
        backup_file = self.backup_dir / f"{backup_name}.zip"
        if not backup_file.exists():
            return None

        with zipfile.ZipFile(backup_file, "r") as zf:
            metadata = None
            if "backup_metadata.json" in zf.namelist():
                try:
                    metadata = self._read_backup_metadata(zf)
                except (json.JSONDecodeError, ValueError):
                    metadata = None

            file_entries = []
            for info in zf.infolist():
                if info.filename == "backup_metadata.json":
                    continue
                file_entries.append(
                    {
                        # Member names come from the archive itself,
                        # so they get the same display treatment as
                        # metadata names (see _normalize_display_name):
                        # a crafted member name could otherwise carry
                        # terminal escapes into the CLI listing.
                        "name": self._normalize_display_name(info.filename),
                        "compressed": info.compress_size,
                        "uncompressed": info.file_size,
                        "modified": datetime(*info.date_time, tzinfo=timezone.utc).isoformat(),
                    }
                )

            # Display-ready form of the metadata's file list. The CLI
            # prints describe results verbatim, so the raw nested
            # entries must not be its source: a crafted "modified"
            # posed as a date and carried escapes/newlines into the
            # terminal, a string "bytes" printed as-is, and a non-dict
            # entry printed raw. The nested "metadata" entry in the
            # result stays the faithful parsed copy; "files" is the
            # normalized display surface, like "created".
            display_files = []
            raw_files = metadata.get("files") if isinstance(metadata, dict) else None
            if isinstance(raw_files, list):
                for entry in raw_files:
                    normalized = self._normalize_file_entry(entry)
                    if normalized is not None:
                        display_files.append(normalized)

        return {
            "name": backup_name,
            "path": str(backup_file),
            "size": backup_file.stat().st_size,
            # Same normalization as list_backups (see _normalize_created):
            # the raw metadata value used to be returned as-is here and
            # the CLI prints it verbatim, so a crafted "created" could
            # pose as a date or smuggle terminal escapes into the output.
            # The nested "metadata" entry below stays the faithful parsed
            # copy of the archive's metadata; "created" and "files" are
            # the display surfaces and are the normalized ones.
            "created": self._normalize_created(metadata),
            "files": display_files,
            "metadata": metadata,
            "entries": file_entries,
        }

    def compare_backups(self, older_name: str, newer_name: str) -> Optional[Dict[str, Any]]:
        """Compare two backups and report file-level differences.

        The result is a display surface: the CLI diff command prints
        it verbatim (text mode) or dumps it as JSON (--json mode), so
        every value taken from archive metadata is normalized with
        the same field validators describe_backup uses (see
        _normalize_file_entry). Raw metadata values used to reach
        both outputs: a crafted "name" carried terminal escapes and
        an injected newline into the text listing, a string "bytes"
        printed as if it were a size, and a NaN "bytes" made the
        --json output carry a bare NaN token, which is not valid
        JSON. Equality is still judged on the index's raw values
        (see _entries_equal); only the reported entries are
        normalized, so what counts as changed does not move.
        """
        older = self.get_backup_index(older_name)
        newer = self.get_backup_index(newer_name)

        if older is None or newer is None:
            return None

        older_files = older["files"]
        newer_files = newer["files"]

        added = []
        removed = []
        changed = []
        unchanged_count = 0

        for name, new_entry in sorted(newer_files.items()):
            old_entry = older_files.get(name)
            if old_entry is None:
                added.append(
                    {
                        "name": self._normalize_display_name(name),
                        "bytes": self._normalize_display_size(new_entry.get("bytes")),
                        "checksum": self._normalize_display_checksum(new_entry.get("checksum")),
                    }
                )
                continue

            if self._entries_equal(old_entry, new_entry):
                unchanged_count += 1
                continue

            changed.append(
                {
                    "name": self._normalize_display_name(name),
                    "old_bytes": self._normalize_display_size(old_entry.get("bytes")),
                    "new_bytes": self._normalize_display_size(new_entry.get("bytes")),
                    "old_checksum": self._normalize_display_checksum(old_entry.get("checksum")),
                    "new_checksum": self._normalize_display_checksum(new_entry.get("checksum")),
                }
            )

        for name, old_entry in sorted(older_files.items()):
            if name not in newer_files:
                removed.append(
                    {
                        "name": self._normalize_display_name(name),
                        "bytes": self._normalize_display_size(old_entry.get("bytes")),
                        "checksum": self._normalize_display_checksum(old_entry.get("checksum")),
                    }
                )

        return {
            "older": older_name,
            "newer": newer_name,
            "added": added,
            "removed": removed,
            "changed": changed,
            "unchanged": unchanged_count,
            "older_checksum": self._normalize_display_checksum(older.get("aggregate_checksum")),
            "newer_checksum": self._normalize_display_checksum(newer.get("aggregate_checksum")),
        }

    @staticmethod
    def _entries_equal(old_entry: Dict[str, Optional[Any]], new_entry: Dict[str, Optional[Any]]) -> bool:
        """Determine whether two metadata entries describe identical content."""
        old_checksum = old_entry.get("checksum")
        new_checksum = new_entry.get("checksum")
        if old_checksum and new_checksum:
            return old_checksum == new_checksum

        old_bytes = old_entry.get("bytes")
        new_bytes = new_entry.get("bytes")
        if old_bytes is not None and new_bytes is not None:
            try:
                return int(old_bytes) == int(new_bytes)
            except (TypeError, ValueError):
                pass
        if old_entry is not None:
            return False

        return False

    def verify_backup(self, backup_name: str) -> Tuple[bool, List[str]]:
        """Verify integrity of a backup archive."""
        backup_file = self.backup_dir / f"{backup_name}.zip"
        issues: List[str] = []

        if not backup_file.exists():
            return False, ["Backup not found"]

        try:
            with zipfile.ZipFile(backup_file, "r") as zf:
                # testzip() decompresses every member in full, so its
                # work has to be bounded before it runs, not after:
                # sweep the declared member sizes first. Declared
                # sizes are a hard bound on what reading a member can
                # yield (the zip reader stops at the declared size,
                # after which the CRC check fails), so an archive
                # whose declared sizes fit the verification limits
                # cannot make testzip expand more than
                # MAX_VERIFY_TOTAL_SIZE of data in total. The
                # metadata member is excluded here; it carries its
                # own bound (MAX_BACKUP_METADATA_SIZE) below.
                declared_total = 0
                oversize_info = None
                for info in zf.infolist():
                    if info.filename == "backup_metadata.json":
                        continue
                    if info.file_size > MAX_VERIFY_MEMBER_SIZE:
                        oversize_info = info
                        break
                    declared_total += info.file_size
                if oversize_info is not None:
                    issues.append(
                        "File too large to verify: "
                        f"{self._sanitize_issue_name(oversize_info.filename)} "
                        f"declares {oversize_info.file_size} bytes, over the "
                        f"{MAX_VERIFY_MEMBER_SIZE} byte per-file "
                        "verification limit"
                    )
                elif declared_total > MAX_VERIFY_TOTAL_SIZE:
                    issues.append(
                        "Archive too large to verify: members declare "
                        f"{declared_total} bytes in total, over the "
                        f"{MAX_VERIFY_TOTAL_SIZE} byte verification limit"
                    )
                else:
                    corrupted_file = zf.testzip()
                    if corrupted_file:
                        issues.append(
                            "Corrupted file detected in archive: "
                            f"{self._sanitize_issue_name(corrupted_file)}"
                        )

                if "backup_metadata.json" not in zf.namelist():
                    issues.append("Missing backup_metadata.json")
                    return False, issues

                try:
                    metadata = self._read_backup_metadata(zf)
                except ValueError:
                    issues.append(
                        "backup_metadata.json too large to verify: expands "
                        f"past the {MAX_BACKUP_METADATA_SIZE} byte "
                        "metadata limit"
                    )
                    return False, issues
                if not isinstance(metadata, dict):
                    # A metadata JSON that parses to a non-object has
                    # no "files"/"aggregate_checksum" to verify
                    # against. Name it as what it is (the wording
                    # list_backups uses) instead of letting the .get()
                    # below fail into the generic handler, which
                    # reported an internal "'list' object has no
                    # attribute 'get'" as the verification issue.
                    issues.append("backup_metadata.json is not a JSON object")
                    return False, issues
                files_meta = metadata.get("files", [])
                aggregate_hasher = hashlib.sha256()

                if isinstance(files_meta, list):
                    total_verified = 0
                    size_refused = False
                    for entry in files_meta:
                        if isinstance(entry, str):
                            filename = entry
                            expected_checksum = None
                        elif isinstance(entry, dict):
                            filename = entry.get("name")
                            expected_checksum = entry.get("checksum")
                        else:
                            # Neither a name nor an object: it names
                            # no file, so it takes the missing-name
                            # issue below instead of crashing .get()
                            # into the generic handler's internal
                            # wording.
                            filename = None
                            expected_checksum = None

                        if not filename:
                            issues.append("Metadata entry missing file name")
                            continue

                        # The name is metadata-derived and the issue
                        # strings are printed verbatim, so every
                        # message in this iteration uses the sanitized
                        # form (see _sanitize_issue_name); the archive
                        # lookups keep using the raw name.
                        issue_name = self._sanitize_issue_name(filename)

                        if filename not in zf.namelist():
                            issues.append(f"Missing file in archive: {issue_name}")
                            continue

                        # An archive restore would refuse can never
                        # verify as usable, so oversize members fail
                        # verification here instead of being hashed.
                        # Declared sizes are only a pre-check; the
                        # checksum read below counts actual bytes
                        # against the remaining total as well.
                        info = zf.getinfo(filename)
                        if info.file_size > MAX_VERIFY_MEMBER_SIZE:
                            issues.append(
                                f"File too large to verify: {issue_name} declares "
                                f"{info.file_size} bytes, over the "
                                f"{MAX_VERIFY_MEMBER_SIZE} byte per-file "
                                "verification limit"
                            )
                            size_refused = True
                            continue
                        if total_verified + info.file_size > MAX_VERIFY_TOTAL_SIZE:
                            issues.append(
                                f"File too large to verify: {issue_name} would "
                                f"bring the verified total over the "
                                f"{MAX_VERIFY_TOTAL_SIZE} byte verification limit"
                            )
                            size_refused = True
                            continue

                        try:
                            actual_checksum, bytes_read = (
                                self._compute_stream_checksum_counted(
                                    zf.open(filename),
                                    max_bytes=min(
                                        MAX_VERIFY_MEMBER_SIZE,
                                        MAX_VERIFY_TOTAL_SIZE - total_verified,
                                    ),
                                )
                            )
                        except ValueError:
                            issues.append(
                                f"File too large to verify: {issue_name} expands "
                                "past the verification size limit"
                            )
                            size_refused = True
                            continue
                        total_verified += bytes_read
                        aggregate_hasher.update(actual_checksum.encode("utf-8"))
                        if expected_checksum and actual_checksum != expected_checksum:
                            # The expected checksum is metadata-derived
                            # too, so it takes the same sanitized form
                            # (at the checksum display bound) instead of
                            # reaching the printed issue raw.
                            issue_expected = self._sanitize_issue_name(
                                expected_checksum, MAX_DISPLAY_CHECKSUM_LENGTH
                            )
                            issues.append(
                                f"Checksum mismatch for {issue_name}: "
                                f"expected {issue_expected}, got {actual_checksum}"
                            )

                    expected_aggregate = metadata.get("aggregate_checksum") or metadata.get("checksum")
                    if expected_aggregate and not size_refused:
                        if aggregate_hasher.hexdigest() != expected_aggregate:
                            issues.append("Aggregate checksum mismatch")
                else:
                    issues.append("Invalid files metadata format")

        except zipfile.BadZipFile:
            issues.append("Archive is not a valid ZIP file")
        except Exception as exc:
            issues.append(f"Failed to verify backup: {exc}")

        return len(issues) == 0, issues

    def generate_report(self, recent_days: int = 7) -> Dict:
        """Generate a summary report for backups."""
        backups = self.list_backups()
        total = len(backups)
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(days=recent_days)

        recent_backups = []
        for backup in backups:
            created_str = backup.get("created")
            if created_str:
                try:
                    created_dt = datetime.fromisoformat(created_str)
                except ValueError:
                    continue
                if created_dt >= cutoff:
                    recent_backups.append(backup)

        oldest = backups[-1] if backups else None
        newest = backups[0] if backups else None

        return {
            "total": total,
            "recent_days": recent_days,
            "recent_count": len(recent_backups),
            "newest": newest,
            "oldest": oldest,
            "gap_hours": self._compute_gap_hours(backups),
        }

    def _compute_gap_hours(self, backups: List[Dict]) -> Optional[float]:
        if len(backups) < 2:
            return None

        newest = backups[0]
        oldest = backups[-1]

        try:
            newest_dt = datetime.fromisoformat(newest.get("created")) if newest.get("created") else None
            oldest_dt = datetime.fromisoformat(oldest.get("created")) if oldest.get("created") else None
        except ValueError:
            return None

        if newest_dt and oldest_dt:
            delta = newest_dt - oldest_dt
            return delta.total_seconds() / 3600
        return None

    def _compute_file_checksum(self, file_path: Path) -> str:
        hasher = hashlib.sha256()
        with file_path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                hasher.update(chunk)
        return hasher.hexdigest()

    def _compute_stream_checksum(self, stream, max_bytes: Optional[int] = None) -> str:
        checksum, _ = self._compute_stream_checksum_counted(stream, max_bytes)
        return checksum

    def _compute_stream_checksum_counted(
        self, stream, max_bytes: Optional[int] = None
    ) -> Tuple[str, int]:
        """Hash a stream in bounded chunks; return (hexdigest, bytes read).

        The stream is never read into memory whole. When max_bytes is
        given and the stream yields more than that, ValueError is raised
        as soon as the limit is crossed instead of reading the rest:
        declared archive sizes can under-report, so the read itself has
        to count actual bytes (the same reasoning as restore's copy).
        The stream is closed before returning or raising.
        """
        hasher = hashlib.sha256()
        total = 0
        try:
            for chunk in iter(lambda: stream.read(65536), b""):
                total += len(chunk)
                if max_bytes is not None and total > max_bytes:
                    raise ValueError(
                        f"Stream data exceeds the {max_bytes} byte limit"
                    )
                hasher.update(chunk)
        finally:
            stream.close()
        return hasher.hexdigest(), total

    def restore_backup(self, backup_name: str) -> bool:
        """Restore from a backup."""
        backup_file = self.backup_dir / f"{backup_name}.zip"

        if not backup_file.exists():
            self.logger.error("Backup %s not found for restore", backup_name)
            return False

        try:
            safety_backup = self.create_backup(f"pre_restore_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
            self.logger.info("Created safety backup %s before restoring %s", safety_backup.name, backup_name)

            with zipfile.ZipFile(backup_file, 'r') as zf:
                total_extracted = 0
                for member in zf.infolist():
                    if member.filename == "backup_metadata.json":
                        continue
                    if not self._is_within_directory(member.filename, self.data_dir):
                        self.logger.warning("Skipping unsafe path %s during restore", member.filename)
                        continue
                    if member.file_size > MAX_RESTORE_MEMBER_SIZE:
                        self.logger.error(
                            "Refusing to restore %s: member %s declares %d bytes, "
                            "over the %d byte per-member restore limit",
                            backup_name,
                            member.filename,
                            member.file_size,
                            MAX_RESTORE_MEMBER_SIZE,
                        )
                        return False
                    if total_extracted + member.file_size > MAX_RESTORE_TOTAL_SIZE:
                        self.logger.error(
                            "Refusing to restore %s: extracted data would exceed "
                            "the %d byte restore limit",
                            backup_name,
                            MAX_RESTORE_TOTAL_SIZE,
                        )
                        return False

                    target_path = self.data_dir / member.filename
                    target_path.parent.mkdir(parents=True, exist_ok=True)

                    # Declared sizes can under-report, so the copy itself
                    # also counts actual bytes against the remaining total.
                    with zf.open(member) as source:
                        total_extracted += self._write_atomic_file(
                            target_path,
                            source,
                            max_bytes=MAX_RESTORE_TOTAL_SIZE - total_extracted,
                        )

            return True
        except Exception as exc:
            self.logger.error("Failed to restore backup %s: %s", backup_name, exc)
            return False

    def cleanup_old_backups(self, keep_count: int = 10) -> int:
        """Remove old backups, keeping only the most recent ones."""
        backups = self.list_backups()

        if len(backups) <= keep_count:
            return 0

        removed_count = 0
        for backup in backups[keep_count:]:
            try:
                Path(backup["path"]).unlink()
                removed_count += 1
                self.logger.info("Removed old backup %s", backup["name"])
            except OSError as exc:
                self.logger.warning("Failed to remove backup %s: %s", backup.get("name"), exc)
                continue

        return removed_count

    def get_checksum(self) -> str:
        """Get checksum of current memo data for sync detection."""
        hasher = hashlib.sha256()

        data_files = sorted(self.data_dir.glob("*.json*"))
        for file_path in data_files:
            if file_path.is_file() and file_path.parent == self.data_dir:
                with file_path.open('rb') as stream:
                    for chunk in iter(lambda: stream.read(65536), b""):
                        hasher.update(chunk)

        return hasher.hexdigest()

    def _setup_logger(self) -> logging.Logger:
        logger_name = f"memo.backup.{self.data_dir.name}"
        logger = logging.getLogger(logger_name)
        if logger.handlers:
            return logger

        log_file = self.log_dir / "backup.log"
        handler = RotatingFileHandler(log_file, maxBytes=512 * 1024, backupCount=3, encoding="utf-8")
        formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        return logger

    def _write_atomic_file(
        self, target_path: Path, source_stream, max_bytes: Optional[int] = None
    ) -> int:
        """Write source_stream to target_path atomically; return bytes written.

        When max_bytes is given, the copy aborts with IOError as soon as the
        stream grows past it, so restored data cannot expand without bound
        even if an archive member under-reports its size.
        """
        tmp_path: Optional[Path] = None
        written = 0
        try:
            with tempfile.NamedTemporaryFile("wb", delete=False, dir=target_path.parent, suffix=target_path.suffix or ".tmp") as tmp:
                tmp_path = Path(tmp.name)
                while True:
                    chunk = source_stream.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    if max_bytes is not None and written > max_bytes:
                        raise IOError(
                            f"Data for {target_path} exceeds the {max_bytes} byte restore limit"
                        )
                    tmp.write(chunk)
            if tmp_path:
                tmp_path.replace(target_path)
            return written
        except Exception as exc:
            if tmp_path:
                with suppress(OSError):
                    tmp_path.unlink()
            raise IOError(f"Failed to write {target_path}: {exc}")

    def _is_within_directory(self, member_name: str, base_dir: Path) -> bool:
        target = Path(member_name)
        if target.is_absolute():
            return False
        normalized = (base_dir / target).resolve()
        return str(normalized).startswith(str(base_dir.resolve()))


def generate_schedule_instructions(
    target: str,
    frequency: str = "daily",
    time_str: str = "02:00",
    report_days: int = 7,
    log_path: Optional[str] = None,
) -> str:
    """Generate platform-specific instructions for scheduling backups."""
    target = (target or "cron").lower()
    frequency = (frequency or "daily").lower()
    script_path = Path(__file__).resolve()

    try:
        parsed_time = datetime.strptime(time_str, "%H:%M")
        hour = parsed_time.hour
        minute = parsed_time.minute
    except ValueError:
        hour, minute = 2, 0
        time_str = "02:00"

    if frequency not in {"hourly", "daily", "weekly", "monthly"}:
        frequency = "daily"

    if target == "cron":
        if frequency == "hourly":
            cron_expr = f"{minute} * * * *"
        elif frequency == "weekly":
            cron_expr = f"{minute} {hour} * * 1"
        elif frequency == "monthly":
            cron_expr = f"{minute} {hour} 1 * *"
        else:
            cron_expr = f"{minute} {hour} * * *"

        log_suffix = ""
        if log_path:
            log_suffix = f" >> '{log_path}' 2>&1"

        return (
            "# Cron configuration\n"
            "# Run `crontab -e` and add the following line:\n"
            f"{cron_expr} cd '{script_path.parent}' && /usr/bin/env python3 '{script_path}' backup && /usr/bin/env python3 '{script_path}' report {report_days}{log_suffix}\n"
            "# Adjust timezone/paths as needed.\n"
        )

    if target == "systemd":
        timer_name = "memo-backup"
        if frequency == "hourly":
            on_calendar = f"*-*-* *:{minute:02d}"
        elif frequency == "weekly":
            on_calendar = f"Mon {time_str}"
        elif frequency == "monthly":
            on_calendar = f"*-*-01 {time_str}"
        else:
            on_calendar = f"*-*-* {time_str}"

        service_unit = (
            f"# {timer_name}.service\n"
            "[Unit]\n"
            "Description=Memo backup job\n\n"
            "[Service]\n"
            "Type=oneshot\n"
            f"WorkingDirectory={script_path.parent}\n"
            f"ExecStart=/usr/bin/env python3 {script_path} backup\n"
            f"ExecStart=/usr/bin/env python3 {script_path} report {report_days}\n"
        )

        if log_path:
            service_unit += (
                f"StandardOutput=append:{log_path}\n"
                f"StandardError=append:{log_path}\n"
            )

        timer_unit = (
            f"# {timer_name}.timer\n"
            "[Unit]\n"
            "Description=Memo backup schedule\n\n"
            "[Timer]\n"
            f"OnCalendar={on_calendar}\n"
            "Persistent=true\n\n"
            "[Install]\n"
            "WantedBy=timers.target\n"
        )

        instructions = (
            service_unit
            + "\n"
            + timer_unit
            + "\n# Save both files under ~/.config/systemd/user/ and run:\n"
            f"systemctl --user enable --now {timer_name}.timer\n"
        )
        return instructions

    if target == "powershell":
        script_str = str(script_path)
        workdir_str = str(script_path.parent)
        repetition_interval = {
            "hourly": "PT1H",
            "weekly": "P7D",
            "monthly": "P1M",
        }.get(frequency, "P1D")

        log_block = ""
        if log_path:
            log_block = (
                f"$LogPath = '{log_path}'\n"
                "$LogDirectory = Split-Path $LogPath\n"
                "if (-not (Test-Path $LogDirectory)) { New-Item -ItemType Directory -Path $LogDirectory | Out-Null }\n"
            )
            capture = "Tee-Object -FilePath $LogPath -Append"
        else:
            capture = "Out-Null"

        return (
            "# Windows Task Scheduler (PowerShell)\n"
            f"{log_block}"
            f"$Action1 = New-ScheduledTaskAction -Execute 'python.exe' -Argument \"'{script_str}' backup\" -WorkingDirectory '{workdir_str}'\n"
            f"$Action2 = New-ScheduledTaskAction -Execute 'python.exe' -Argument \"'{script_str}' report {report_days}\" -WorkingDirectory '{workdir_str}'\n"
            f"$Trigger = New-ScheduledTaskTrigger -Once -At '{time_str}' -RepetitionInterval {repetition_interval} -RepetitionDuration ([TimeSpan]::MaxValue)\n"
            "$Principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive\n"
            f"Register-ScheduledTask -TaskName 'MemoBackup' -Action $Action1,$Action2 -Trigger $Trigger -Principal $Principal -Description 'Memo backup automation' | {capture}\n"
            "# Adjust RunLevel or credentials through Task Scheduler if needed.\n"
        )

    return (
        "# Unsupported platform. Specify one of: cron, systemd, powershell.\n"
        "# Example: python backup.py schedule cron daily 02:00\n"
    )


class SyncManager:
    """Handle synchronization with external sources."""

    def __init__(self, data_dir: Optional[Path] = None):
        self.data_dir = data_dir or (Path.home() / ".memo")
        self.sync_config_file = self.data_dir / "sync_config.json"
        self.backup_manager = BackupManager(data_dir)

    def setup_sync(self, sync_type: str, config: Dict) -> bool:
        """Setup synchronization configuration."""
        sync_config = {
            "type": sync_type,
            "config": config,
            "last_sync": None,
            "last_checksum": None
        }

        try:
            with self.sync_config_file.open("w", encoding="utf-8") as f:
                json.dump(sync_config, f, indent=2)
            return True
        except IOError:
            return False

    def get_sync_config(self) -> Optional[Dict]:
        """Get current sync configuration."""
        if not self.sync_config_file.exists():
            return None

        try:
            with self.sync_config_file.open("r", encoding="utf-8") as f:
                parsed = memo_json.load(f)
        except (IOError, json.JSONDecodeError):
            return None

        # A JSON value that is not an object is not a configuration
        # this app wrote; treat it like an unreadable file (None)
        # instead of letting the .get() calls in the CLI status and
        # directory-resolution paths raise AttributeError on it. The
        # file is externally suppliable (see the CLI sync status
        # comment), so its shape cannot be assumed.
        if not isinstance(parsed, dict):
            return None
        return parsed

    def sync_to_directory(self, target_dir: Path) -> bool:
        """Sync to a directory (simple file copy)."""
        target_dir = Path(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        try:
            # Copy all data files
            for file_path in self.data_dir.glob("*.json*"):
                if file_path.is_file() and file_path.parent == self.data_dir:
                    self._atomic_copy(file_path, target_dir / file_path.name)

            # Update sync metadata
            self._update_sync_metadata()
            return True
        except (IOError, OSError):
            return False

    def sync_from_directory(self, source_dir: Path) -> bool:
        """Sync from a directory (simple file copy)."""
        source_dir = Path(source_dir)

        if not source_dir.exists():
            return False

        try:
            # Create backup before sync
            self.backup_manager.create_backup(f"pre_sync_{datetime.now().strftime('%Y%m%d_%H%M%S')}")

            # Copy files from source
            for file_path in source_dir.glob("*.json*"):
                if file_path.is_file():
                    self._atomic_copy(file_path, self.data_dir / file_path.name)

            self._update_sync_metadata()
            return True
        except (IOError, OSError):
            return False

    def _update_sync_metadata(self):
        """Update sync metadata after successful sync."""
        config = self.get_sync_config()
        if config:
            config["last_sync"] = datetime.now(timezone.utc).isoformat()
            config["last_checksum"] = self.backup_manager.get_checksum()

            with self.sync_config_file.open("w", encoding="utf-8") as f:
                json.dump(config, f, indent=2)

    def has_changes_since_sync(self) -> bool:
        """Check if data has changed since last sync."""
        config = self.get_sync_config()
        if not config or not config.get("last_checksum"):
            return True

        current_checksum = self.backup_manager.get_checksum()
        return current_checksum != config["last_checksum"]

    def _atomic_copy(self, source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile("wb", delete=False, dir=destination.parent, suffix=destination.suffix or ".tmp") as tmp:
                tmp_path = Path(tmp.name)
                with source.open("rb") as src:
                    shutil.copyfileobj(src, tmp)
            if tmp_path:
                tmp_path.replace(destination)
        except Exception as exc:
            if tmp_path:
                with suppress(OSError):
                    tmp_path.unlink()
            raise IOError(f"Failed to copy {source} to {destination}: {exc}")


def _extract_data_dir(argv: List[str]) -> Tuple[Optional[Path], List[str]]:
    """Extract optional data directory argument from argv."""
    data_dir_env = os.environ.get("MEMO_DATA_DIR")
    data_dir: Optional[Path] = Path(data_dir_env).expanduser() if data_dir_env else None

    filtered = [argv[0]]
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in {"--data-dir", "-d"}:
            if i + 1 >= len(argv):
                print("--data-dir requires a path", file=sys.stderr)
                sys.exit(1)
            data_dir = Path(argv[i + 1]).expanduser()
            i += 2
            continue
        filtered.append(arg)
        i += 1

    return data_dir, filtered


if __name__ == "__main__":
    import sys

    data_dir_override, filtered_argv = _extract_data_dir(sys.argv)
    sys.argv = filtered_argv

    if len(sys.argv) < 2:
        print(
            "Usage: backup.py [--data-dir PATH] "
            "[backup|list|describe|verify|report|restore|cleanup|diff|schedule|sync] [args...]"
        )
        sys.exit(1)

    backup_manager = BackupManager(data_dir_override)
    sync_manager = SyncManager(data_dir_override)
    command = sys.argv[1]

    if command == "backup":
        name = sys.argv[2] if len(sys.argv) > 2 else None
        backup_file = backup_manager.create_backup(name)
        print(f"Created backup: {backup_file}")

    elif command == "list":
        backups = backup_manager.list_backups()
        if backups:
            print("Available backups:")
            for backup in backups:
                created_str = backup.get("created")
                try:
                    created_fmt = datetime.fromisoformat(created_str).strftime("%Y-%m-%d %H:%M") if created_str else "-"
                except ValueError:
                    created_fmt = created_str or "-"
                size_mb = backup["size"] / (1024 * 1024)
                # The name is the archive file's own name (its stem),
                # not a value the app generated: a backup file copied
                # in from elsewhere can carry control characters in
                # its file name, and the raw name used to reach the
                # terminal here — ESC sequences plus an injected fake
                # listing line. Render it through the same sanitizer
                # as verify's issue names: the name is the identifier
                # the user acts on, so it is kept recognizable but
                # safe (see _sanitize_issue_name). "created" needs no
                # such treatment: list_backups already normalizes it
                # to a canonical ISO string or None.
                safe_name = BackupManager._sanitize_issue_name(backup['name'])
                print(f"  {safe_name} - {created_fmt} ({size_mb:.1f} MB)")
        else:
            print("No backups found")

    elif command == "describe":
        if len(sys.argv) < 3:
            print("Usage: backup.py describe <backup_name>")
            sys.exit(1)

        backup_name = sys.argv[2]
        details = backup_manager.describe_backup(backup_name)
        if not details:
            print(f"Backup '{backup_name}' not found", file=sys.stderr)
            sys.exit(1)

        print(f"Name: {details['name']}")
        print(f"Path: {details['path']}")
        print(f"Size: {details['size'] / (1024 * 1024):.2f} MB")
        if details.get("created"):
            print(f"Created: {details['created']}")

        print("Files:")
        # Print describe_backup's normalized display surfaces only:
        # "files" (from the archive metadata) or "entries" (from the
        # archive members). The raw nested "metadata" copy is never
        # printed here — its unvalidated fields carried terminal
        # escapes, fake dates and overlong strings into this listing,
        # and a non-dict metadata crashed the command outright on
        # .get(). Every value below is either a validated string or
        # an archive-derived number.
        files_meta = details.get("files") or details.get("entries", [])
        for entry in files_meta:
            name = entry.get("name") or "-"
            size_bytes = entry.get("bytes")
            if size_bytes is None:
                size_bytes = entry.get("uncompressed")
            modified = entry.get("modified") or "-"
            checksum = entry.get("checksum") or "-"
            print(f"  {name}: {size_bytes} bytes, modified {modified}, checksum {checksum}")

    elif command == "restore":
        if len(sys.argv) < 3:
            print("Usage: backup.py restore <backup_name>")
            sys.exit(1)

        backup_name = sys.argv[2]
        if backup_manager.restore_backup(backup_name):
            print(f"Restored from backup: {backup_name}")
        else:
            print(f"Failed to restore backup: {backup_name}")

    elif command == "cleanup":
        keep_count = int(sys.argv[2]) if len(sys.argv) > 2 else 10
        removed = backup_manager.cleanup_old_backups(keep_count)
        print(f"Removed {removed} old backups")

    elif command == "verify":
        if len(sys.argv) < 3:
            print("Usage: backup.py verify <backup_name>")
            sys.exit(1)

        ok, issues = backup_manager.verify_backup(sys.argv[2])
        if ok:
            print("Backup verified successfully")
        else:
            print("Backup verification failed:")
            for issue in issues:
                print(f"  - {issue}")

    elif command == "report":
        days = int(sys.argv[2]) if len(sys.argv) > 2 else 7
        report = backup_manager.generate_report(days)

        print(f"Total backups: {report['total']}")
        print(f"Backups in last {report['recent_days']} days: {report['recent_count']}")

        # The names are the archive files' own names, as in the list
        # command: render them through _sanitize_issue_name so a
        # crafted file name cannot inject escapes or fake lines (the
        # "created" values are list_backups' normalized ISO strings).
        newest = report.get("newest")
        if newest:
            safe_newest = BackupManager._sanitize_issue_name(newest['name'])
            print(f"Most recent: {safe_newest} ({newest.get('created')})")
        oldest = report.get("oldest")
        if oldest:
            safe_oldest = BackupManager._sanitize_issue_name(oldest['name'])
            print(f"Oldest: {safe_oldest} ({oldest.get('created')})")

        gap_hours = report.get("gap_hours")
        if gap_hours is not None:
            print(f"Span covered: {gap_hours:.1f} hours")

    elif command == "diff":
        json_flag = False
        args = sys.argv[2:]
        if "--json" in args:
            json_flag = True
            args = [arg for arg in args if arg != "--json"]

        if len(args) != 2:
            print("Usage: backup.py diff [--json] <older_backup> <newer_backup>", file=sys.stderr)
            sys.exit(1)

        older_name, newer_name = args
        diff_result = backup_manager.compare_backups(older_name, newer_name)
        if diff_result is None:
            print("One or both backups were not found", file=sys.stderr)
            sys.exit(1)

        if json_flag:
            print(json.dumps(diff_result, indent=2, ensure_ascii=False))
        else:
            # compare_backups returns normalized display values:
            # names are validated printable strings or None (print
            # "-" like the describe listing), sizes are ints or
            # None, so nothing below can carry terminal escapes or
            # a non-numeric "size" into the terminal.
            print(f"Comparing backups '{older_name}' -> '{newer_name}'")
            print(f"Added files: {len(diff_result['added'])}")
            for entry in diff_result["added"]:
                size = entry.get("bytes")
                size_str = f" ({size} bytes)" if size is not None else ""
                print(f"  + {entry.get('name') or '-'}{size_str}")

            print(f"Removed files: {len(diff_result['removed'])}")
            for entry in diff_result["removed"]:
                size = entry.get("bytes")
                size_str = f" ({size} bytes)" if size is not None else ""
                print(f"  - {entry.get('name') or '-'}{size_str}")

            print(f"Changed files: {len(diff_result['changed'])}")
            for entry in diff_result["changed"]:
                old_size = entry.get("old_bytes")
                new_size = entry.get("new_bytes")
                size_delta = ""
                if old_size is not None and new_size is not None:
                    try:
                        delta = int(new_size) - int(old_size)
                        size_delta = f" (Δ {delta:+d} bytes)"
                    except (TypeError, ValueError):
                        size_delta = ""
                print(f"  * {entry.get('name') or '-'}{size_delta}")

            print(f"Unchanged files: {diff_result['unchanged']}")
            if diff_result.get("older_checksum") and diff_result.get("newer_checksum"):
                print(f"Aggregate checksums: {diff_result['older_checksum']} -> {diff_result['newer_checksum']}")

    elif command == "sync":
        if len(sys.argv) < 3:
            print("Usage: backup.py sync <setup|status|to|from|show> [...]", file=sys.stderr)
            sys.exit(1)

        sync_cmd = sys.argv[2]

        def _resolve_directory_arg(arg_index: int) -> Path:
            if len(sys.argv) > arg_index:
                return Path(sys.argv[arg_index]).expanduser()

            config = sync_manager.get_sync_config()
            if not config or config.get("type") != "directory":
                print("No directory sync configuration found; specify a path explicitly", file=sys.stderr)
                sys.exit(1)

            stored_section = config.get("config")
            stored_path = stored_section.get("path") if isinstance(stored_section, dict) else None
            if not stored_path:
                print("Stored sync configuration is missing a directory path", file=sys.stderr)
                sys.exit(1)

            return Path(stored_path).expanduser()

        if sync_cmd == "setup":
            if len(sys.argv) < 5 or sys.argv[3] != "directory":
                print("Usage: backup.py sync setup directory <path>", file=sys.stderr)
                sys.exit(1)

            target_dir = Path(sys.argv[4]).expanduser()
            config = {"path": str(target_dir)}
            if sync_manager.setup_sync("directory", config):
                print(f"Configured directory sync: {target_dir}")
            else:
                print("Failed to write sync configuration", file=sys.stderr)
                sys.exit(1)

        elif sync_cmd == "status" or sync_cmd == "show":
            config = sync_manager.get_sync_config()
            if not config:
                print("No sync configuration found")
                sys.exit(0)

            print("Sync configuration:")
            # Every value printed here comes from sync_config.json, a
            # data file the app does not solely author: it is one of
            # the *.json* files a backup archives (so a crafted
            # backup restores a crafted config) and sync-from copies
            # it in from an external directory. The raw values used
            # to reach the terminal — control characters, injected
            # lines, unbounded length — so render each through the
            # same sanitizer as the other archive-derived surfaces.
            # Legitimate values pass through unchanged.
            print(f"  Type: {BackupManager._sanitize_issue_name(config.get('type'))}")
            config_section = config.get("config")
            if isinstance(config_section, dict):
                for key, value in config_section.items():
                    safe_key = BackupManager._sanitize_issue_name(key)
                    safe_value = BackupManager._sanitize_issue_name(value)
                    print(f"  {safe_key}: {safe_value}")
            last_sync = config.get('last_sync')
            safe_sync = BackupManager._sanitize_issue_name(last_sync) if last_sync else '-'
            print(f"  Last sync: {safe_sync}")
            last_checksum = config.get('last_checksum')
            safe_checksum = BackupManager._sanitize_issue_name(last_checksum) if last_checksum else '-'
            print(f"  Last checksum: {safe_checksum}")
            print(f"Pending changes: {'yes' if sync_manager.has_changes_since_sync() else 'no'}")

        elif sync_cmd == "to":
            target_dir = _resolve_directory_arg(3)
            if sync_manager.sync_to_directory(target_dir):
                print(f"Synced memo data to {target_dir}")
            else:
                print("Directory sync failed", file=sys.stderr)
                sys.exit(1)

        elif sync_cmd == "from":
            source_dir = _resolve_directory_arg(3)
            if sync_manager.sync_from_directory(source_dir):
                print(f"Synced memo data from {source_dir}")
            else:
                print("Directory import failed", file=sys.stderr)
                sys.exit(1)

        else:
            print(f"Unknown sync subcommand: {sync_cmd}", file=sys.stderr)
            sys.exit(1)

    elif command == "schedule":
        import argparse

        schedule_parser = argparse.ArgumentParser(description="Generate automation instructions for backups")
        schedule_parser.add_argument("target", nargs="?", default="cron", help="cron, systemd, or powershell")
        schedule_parser.add_argument("frequency", nargs="?", default="daily", help="hourly, daily, weekly, monthly")
        schedule_parser.add_argument("time", nargs="?", default="02:00", help="Trigger time in HH:MM (24h)")
        schedule_parser.add_argument("--report-days", type=int, default=7, help="Days to include in backup report")
        schedule_parser.add_argument("--log-path", help="Optional log file for backup output")
        schedule_parser.add_argument("-o", "--output", help="Write instructions to file")

        args = schedule_parser.parse_args(sys.argv[2:])

        instructions = generate_schedule_instructions(
            args.target,
            args.frequency,
            args.time,
            args.report_days,
            args.log_path,
        )

        if args.output:
            output_path = Path(args.output).expanduser()
            try:
                output_path.parent.mkdir(parents=True, exist_ok=True)
                output_path.write_text(instructions, encoding="utf-8")
                print(f"Wrote schedule instructions to {output_path}")
            except OSError as exc:
                print(f"Failed to write instructions: {exc}", file=sys.stderr)
                sys.exit(1)
        else:
            print(instructions)

    else:
        print(f"Unknown command: {command}")
        sys.exit(1)