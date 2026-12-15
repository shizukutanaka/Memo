#!/usr/bin/env python3
"""
Cloud Synchronization Module for Memo Application

This module provides local-first cloud synchronization capabilities for the memo application.
Supports multiple sync targets:
- Local filesystem (for development/testing)
- WebDAV (Nextcloud, ownCloud, generic WebDAV servers)
- Future: S3, Dropbox, OneDrive

Architecture:
- Local-first: All changes are made locally first
- Delta sync: Only changed items are synced
- Conflict resolution: Last-write-wins with timestamp comparison
- Offline support: Works seamlessly offline with sync on reconnection

Usage:
    from cloud_sync import CloudSyncManager

    sync_manager = CloudSyncManager(
        local_store=store,
        sync_type='local',  # or 'webdav'
        local_sync_dir='/path/to/sync'
    )

    # Push local changes to sync target
    sync_manager.push()

    # Pull remote changes to local
    sync_manager.pull()

    # Bi-directional sync
    sync_manager.sync()
"""

import hashlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import memo_json


class _RemoteReadError(Exception):
    pass


# Fetched files are materialized whole: download targets copy the full body
# and the manager json.load()s it, so an oversized remote file can exhaust
# memory or disk before any per-memo validation runs. Bound every fetched
# file at 32 MiB — the same materialization bound used for imports
# (memo.MAX_IMPORT_FILE_SIZE). A single remote memo or tombstone file is
# far smaller than a whole export, so this never rejects legitimate sync
# data; it only stops unbounded fetches. Oversize data is refused, never
# silently truncated.
MAX_REMOTE_FILE_SIZE = 32 * 1024 * 1024

_DOWNLOAD_CHUNK_SIZE = 64 * 1024


def _write_bounded_download(chunks, local_path: Path, logger: logging.Logger) -> bool:
    """Write downloaded chunks to local_path, refusing oversize bodies.

    Returns False (and removes the partial file) when the body grows past
    MAX_REMOTE_FILE_SIZE, so transfer memory and disk stay bounded even
    when the remote side misreports or omits its size.
    """
    total = 0
    exceeded = False
    try:
        with open(local_path, "wb") as dst:
            for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_REMOTE_FILE_SIZE:
                    exceeded = True
                    break
                dst.write(chunk)
    except Exception:
        local_path.unlink(missing_ok=True)
        raise
    if exceeded:
        logger.error(
            f"Remote file exceeds the {MAX_REMOTE_FILE_SIZE} byte download "
            f"limit: {local_path}"
        )
        local_path.unlink(missing_ok=True)
        return False
    return True


@dataclass
class SyncMetadata:
    """Metadata for tracking sync state."""

    local_version: int = 0
    remote_version: int = 0
    last_sync_time: Optional[str] = None
    conflict_strategy: str = "last-write-wins"  # or "client-first", "server-first"
    checksum: Optional[str] = None


class SyncTarget(ABC):
    """Abstract base class for sync targets."""

    def __init__(self, logger: Optional[logging.Logger] = None):
        self.logger = logger or logging.getLogger(__name__)

    @abstractmethod
    def connect(self) -> bool:
        """Connect to the sync target. Returns True if successful."""
        pass

    @abstractmethod
    def upload_file(self, local_path: Path, remote_path: str) -> bool:
        """Upload a file to the sync target."""
        pass

    @abstractmethod
    def download_file(self, remote_path: str, local_path: Path) -> bool:
        """Download a file from the sync target."""
        pass

    @abstractmethod
    def list_files(self, remote_dir: str = "/") -> List[str]:
        """List files in remote directory."""
        pass

    @abstractmethod
    def delete_file(self, remote_path: str) -> bool:
        """Delete a file from the sync target."""
        pass

    @abstractmethod
    def get_file_metadata(self, remote_path: str) -> Optional[Dict[str, Any]]:
        """Get metadata (mtime, size, etc.) for a remote file."""
        pass


class LocalSyncTarget(SyncTarget):
    """Local filesystem sync target for testing and development."""

    def __init__(self, sync_dir: Path, logger: Optional[logging.Logger] = None):
        super().__init__(logger)
        self.sync_dir = Path(sync_dir)
        self.sync_dir.mkdir(parents=True, exist_ok=True)

    def connect(self) -> bool:
        """Always connected for local filesystem."""
        return self.sync_dir.exists()

    def upload_file(self, local_path: Path, remote_path: str) -> bool:
        """Copy file to sync directory."""
        try:
            remote_full_path = self.sync_dir / remote_path.lstrip("/")
            remote_full_path.parent.mkdir(parents=True, exist_ok=True)

            with open(local_path, "rb") as src:
                with open(remote_full_path, "wb") as dst:
                    dst.write(src.read())

            self.logger.debug(f"Uploaded {remote_path}")
            return True
        except Exception as e:
            self.logger.error(f"Upload failed for {remote_path}: {e}")
            return False

    def download_file(self, remote_path: str, local_path: Path) -> bool:
        """Copy file from sync directory."""
        try:
            remote_full_path = self.sync_dir / remote_path.lstrip("/")

            if not remote_full_path.exists():
                self.logger.warning(f"Remote file not found: {remote_path}")
                return False

            local_path.parent.mkdir(parents=True, exist_ok=True)

            with open(remote_full_path, "rb") as src:
                if not _write_bounded_download(
                    iter(lambda: src.read(_DOWNLOAD_CHUNK_SIZE), b""),
                    local_path,
                    self.logger,
                ):
                    return False

            self.logger.debug(f"Downloaded {remote_path}")
            return True
        except Exception as e:
            self.logger.error(f"Download failed for {remote_path}: {e}")
            return False

    def list_files(self, remote_dir: str = "/") -> List[str]:
        """List files in remote directory."""
        try:
            remote_full_path = self.sync_dir / remote_dir.lstrip("/")
            if not remote_full_path.exists():
                return []

            files = []
            for item in remote_full_path.rglob("*"):
                if item.is_file():
                    rel_path = str(item.relative_to(self.sync_dir))
                    files.append("/" + rel_path.replace("\\", "/"))

            return files
        except Exception as e:
            self.logger.error(f"List files failed: {e}")
            return []

    def delete_file(self, remote_path: str) -> bool:
        """Delete file from sync directory."""
        try:
            remote_full_path = self.sync_dir / remote_path.lstrip("/")
            if remote_full_path.exists():
                remote_full_path.unlink()
                self.logger.debug(f"Deleted {remote_path}")
            return True
        except Exception as e:
            self.logger.error(f"Delete failed for {remote_path}: {e}")
            return False

    def get_file_metadata(self, remote_path: str) -> Optional[Dict[str, Any]]:
        """Get metadata for remote file."""
        try:
            remote_full_path = self.sync_dir / remote_path.lstrip("/")
            if not remote_full_path.exists():
                return None

            stat = remote_full_path.stat()
            return {
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "mtime_iso": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
            }
        except Exception as e:
            self.logger.error(f"Get metadata failed for {remote_path}: {e}")
            raise _RemoteReadError(
                f"Failed to inspect remote file: {remote_path}"
            ) from e


class WebDAVSyncTarget(SyncTarget):
    """WebDAV sync target for Nextcloud/ownCloud integration."""

    def __init__(
        self,
        url: str,
        username: str,
        password: str,
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(logger)
        self.url = url.rstrip("/")
        self.username = username
        self.password = password
        self.connected = False

        try:
            import requests

            self.requests = requests
        except ImportError:
            self.logger.error(
                "requests library not installed. " "Install with: pip install requests"
            )
            self.requests = None

    def connect(self) -> bool:
        """Test connection to WebDAV server."""
        if not self.requests:
            return False

        try:
            response = self.requests.request(
                "PROPFIND",
                f"{self.url}/",
                auth=(self.username, self.password),
                timeout=10,
            )
            self.connected = response.status_code in [207, 200]
            self.logger.info(f"WebDAV connection: {'OK' if self.connected else 'FAILED'}")
            return self.connected
        except Exception as e:
            self.logger.error(f"WebDAV connection failed: {e}")
            self.connected = False
            return False

    def upload_file(self, local_path: Path, remote_path: str) -> bool:
        """Upload file to WebDAV server."""
        if not self.connected or not self.requests:
            return False

        try:
            with open(local_path, "rb") as f:
                response = self.requests.put(
                    f"{self.url}{remote_path}",
                    data=f,
                    auth=(self.username, self.password),
                    timeout=30,
                )

            success = response.status_code in [200, 201, 204]
            if success:
                self.logger.debug(f"Uploaded {remote_path}")
            else:
                self.logger.warning(f"Upload failed for {remote_path}: {response.status_code}")
            return success
        except Exception as e:
            self.logger.error(f"Upload failed for {remote_path}: {e}")
            return False

    def download_file(self, remote_path: str, local_path: Path) -> bool:
        """Download file from WebDAV server."""
        if not self.connected or not self.requests:
            return False

        try:
            response = self.requests.get(
                f"{self.url}{remote_path}",
                auth=(self.username, self.password),
                timeout=30,
                stream=True,
            )

            try:
                if response.status_code == 200:
                    local_path.parent.mkdir(parents=True, exist_ok=True)
                    if not _write_bounded_download(
                        response.iter_content(_DOWNLOAD_CHUNK_SIZE),
                        local_path,
                        self.logger,
                    ):
                        return False
                    self.logger.debug(f"Downloaded {remote_path}")
                    return True
                else:
                    self.logger.warning(f"Download failed for {remote_path}: {response.status_code}")
                    return False
            finally:
                response.close()
        except Exception as e:
            self.logger.error(f"Download failed for {remote_path}: {e}")
            return False

    def list_files(self, remote_dir: str = "/") -> List[str]:
        """List files in WebDAV directory."""
        if not self.connected or not self.requests:
            return []

        try:
            response = self.requests.request(
                "PROPFIND",
                f"{self.url}{remote_dir}",
                auth=(self.username, self.password),
                timeout=30,
            )

            if response.status_code == 207:
                # Parse WebDAV response (XML)
                # This is simplified - production code would parse XML properly
                files = []
                # Basic extraction of hrefs from WebDAV response
                import re

                hrefs = re.findall(r"<d:href>(.*?)</d:href>", response.text)
                files = [h for h in hrefs if h != remote_dir.rstrip("/") + "/"]
                return files
            else:
                self.logger.warning(f"List failed: {response.status_code}")
                return []
        except Exception as e:
            self.logger.error(f"List files failed: {e}")
            return []

    def delete_file(self, remote_path: str) -> bool:
        """Delete file from WebDAV server."""
        if not self.connected or not self.requests:
            return False

        try:
            response = self.requests.delete(
                f"{self.url}{remote_path}",
                auth=(self.username, self.password),
                timeout=30,
            )

            success = response.status_code in [200, 204, 404]
            if success:
                self.logger.debug(f"Deleted {remote_path}")
            return success
        except Exception as e:
            self.logger.error(f"Delete failed for {remote_path}: {e}")
            return False

    def get_file_metadata(self, remote_path: str) -> Optional[Dict[str, Any]]:
        """Get metadata for WebDAV file."""
        if not self.connected or not self.requests:
            return None

        try:
            response = self.requests.head(
                f"{self.url}{remote_path}",
                auth=(self.username, self.password),
                timeout=30,
            )

            if response.status_code == 200:
                return {
                    "size": int(response.headers.get("Content-Length", 0)),
                    "mtime": response.headers.get("Last-Modified"),
                }
            if response.status_code in [404, 410]:
                return None
            raise _RemoteReadError(
                f"Metadata lookup failed for {remote_path}: {response.status_code}"
            )
        except _RemoteReadError:
            raise
        except Exception as e:
            self.logger.error(f"Get metadata failed for {remote_path}: {e}")
            raise _RemoteReadError(
                f"Failed to inspect remote file: {remote_path}"
            ) from e


class CloudSyncManager:
    """
    Manages cloud synchronization for memos.

    Implements local-first sync with support for multiple sync targets.
    """

    def __init__(
        self,
        local_store,
        sync_target: SyncTarget,
        sync_dir: Path,
        logger: Optional[logging.Logger] = None,
    ):
        self.store = local_store
        self.sync_target = sync_target
        self.sync_dir = Path(sync_dir)
        self.metadata_file = self.sync_dir / ".sync_metadata.json"
        self.logger = logger or logging.getLogger(__name__)

        self.sync_dir.mkdir(parents=True, exist_ok=True)
        self.metadata = self._load_metadata()

    def _load_metadata(self) -> Dict[str, SyncMetadata]:
        """Load sync metadata from disk."""
        try:
            if self.metadata_file.exists():
                with open(self.metadata_file, "r") as f:
                    data = memo_json.load(f)
                    return {k: SyncMetadata(**v) for k, v in data.items()}
        except Exception as e:
            self.logger.warning(f"Failed to load metadata: {e}")

        return {}

    def _save_metadata(self) -> None:
        """Save sync metadata to disk."""
        try:
            with open(self.metadata_file, "w") as f:
                json.dump(
                    {k: asdict(v) for k, v in self.metadata.items()},
                    f,
                    indent=2,
                )
        except Exception as e:
            self.logger.error(f"Failed to save metadata: {e}")

    def _get_checksum(self, content: str) -> str:
        """Calculate checksum of content."""
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _iso_timestamp_or_none(value: Any) -> Optional[str]:
        if not isinstance(value, str):
            return None
        try:
            datetime.fromisoformat(value)
        except ValueError:
            return None
        return value

    @staticmethod
    def _parse_iso_timestamp(value: Any) -> Optional[datetime]:
        if not isinstance(value, str):
            return None
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed

    @staticmethod
    def _memo_conflict_key(memo: Dict[str, Any]) -> str:
        """Return a deterministic key for breaking equal-timestamp conflicts."""
        content = memo.get("content")
        if content is None:
            content = memo.get("text") or ""
        tags = memo.get("tags") or []
        if not isinstance(tags, list):
            tags = [tags]
        payload = {
            "category": memo.get("category") or "",
            "content": content,
            "status": memo.get("status") or "",
            "tags": sorted(str(tag) for tag in tags),
        }
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )

    @staticmethod
    def _memo_file_path(memo_id: str) -> str:
        return f"/memos/{memo_id}.json"

    @staticmethod
    def _tombstone_file_path(memo_id: str) -> str:
        return f"/memos/{memo_id}.tombstone"

    def _read_remote_json(
        self, remote_file: str, memo_id: str, temp_suffix: str
    ) -> Optional[Dict[str, Any]]:
        metadata = self.sync_target.get_file_metadata(remote_file)
        if metadata is None:
            return None

        reported_size = metadata.get("size")
        if isinstance(reported_size, int) and reported_size > MAX_REMOTE_FILE_SIZE:
            raise _RemoteReadError(
                f"Remote file is too large: {remote_file} "
                f"({reported_size} bytes exceeds the "
                f"{MAX_REMOTE_FILE_SIZE} byte limit)"
            )

        remote_temp = self.sync_dir / f".remote-{memo_id}.{temp_suffix}"
        if not self.sync_target.download_file(remote_file, remote_temp):
            remote_temp.unlink(missing_ok=True)
            raise _RemoteReadError(f"Failed to download remote file: {remote_file}")

        try:
            # The reported size can be absent or wrong (e.g. a WebDAV HEAD
            # without Content-Length reports 0), so verify the downloaded
            # bytes before json.load materializes them.
            downloaded_size = remote_temp.stat().st_size
            if downloaded_size > MAX_REMOTE_FILE_SIZE:
                raise _RemoteReadError(
                    f"Remote file is too large: {remote_file} "
                    f"({downloaded_size} bytes exceeds the "
                    f"{MAX_REMOTE_FILE_SIZE} byte limit)"
                )
            with open(remote_temp, "r", encoding="utf-8") as f:
                loaded = memo_json.load(f)
            if not isinstance(loaded, dict):
                raise ValueError("remote JSON is not an object")
            return loaded
        except json.JSONDecodeError as e:
            raise _RemoteReadError(
                f"Invalid JSON in remote file: {remote_file}: "
                f"{e.msg} at line {e.lineno} column {e.colno}"
            ) from e
        except (OSError, ValueError) as e:
            raise _RemoteReadError(
                f"Failed to read remote file: {remote_file}"
            ) from e
        finally:
            remote_temp.unlink(missing_ok=True)

    def _read_remote_memo(self, memo_file: str, memo_id: str) -> Optional[Dict[str, Any]]:
        return self._read_remote_json(memo_file, memo_id, "memo.json")

    def _read_remote_tombstone(self, memo_id: str) -> Optional[Dict[str, Any]]:
        return self._read_remote_json(
            self._tombstone_file_path(memo_id), memo_id, "tombstone"
        )

    def _write_remote_tombstone(self, memo_id: str, deleted_at: str) -> bool:
        tombstone_file = self._tombstone_file_path(memo_id)
        local_temp = self.sync_dir / f"{memo_id}.tombstone"
        payload = {
            "id": memo_id,
            "deleted_at": deleted_at,
        }

        try:
            with open(local_temp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            return self.sync_target.upload_file(local_temp, tombstone_file)
        except Exception as e:
            self.logger.error(f"Failed to write tombstone for {memo_id}: {e}")
            return False
        finally:
            local_temp.unlink(missing_ok=True)

    def push(self) -> Tuple[int, int]:
        """
        Push local changes to sync target.

        Returns:
            Tuple of (uploaded, deleted) counts
        """
        if not self.sync_target.connect():
            self.logger.error("Failed to connect to sync target")
            return 0, 0

        uploaded = 0
        deleted = 0

        try:
            # Get all local memos
            memos = self.store.list_all(limit=0)
            memo_ids = {memo["id"] for memo in memos}

            for memo in memos:
                memo_id = memo["id"]
                content = memo["content"]
                checksum = self._get_checksum(content)

                # Check if memo needs sync
                metadata = self.metadata.get(memo_id)
                if metadata and metadata.checksum == checksum:
                    continue  # No changes

                # Upload memo as JSON
                memo_file = self._memo_file_path(memo_id)
                tombstone_file = self._tombstone_file_path(memo_id)
                local_temp = self.sync_dir / f"{memo_id}.json"

                local_time = self._parse_iso_timestamp(memo.get("updated_at"))
                remote_tombstone = self._read_remote_tombstone(memo_id)
                if remote_tombstone:
                    tombstone_time = self._parse_iso_timestamp(
                        remote_tombstone.get("deleted_at")
                    )
                    if tombstone_time and (not local_time or tombstone_time >= local_time):
                        self.logger.info(
                            "Skipping push for %s: remote deletion is newer", memo_id
                        )
                        continue

                remote_memo = self._read_remote_memo(memo_file, memo_id)
                if remote_memo:
                    remote_time = self._parse_iso_timestamp(remote_memo.get("updated_at"))
                    if local_time and remote_time:
                        if remote_time > local_time:
                            self.logger.warning(
                                "Skipping push for %s: remote version is newer", memo_id
                            )
                            continue
                        if remote_time == local_time and self._memo_conflict_key(
                            remote_memo
                        ) > self._memo_conflict_key(memo):
                            self.logger.warning(
                                "Skipping push for %s: remote version wins timestamp tie",
                                memo_id,
                            )
                            continue

                with open(local_temp, "w", encoding="utf-8") as f:
                    json.dump(memo, f, ensure_ascii=False, indent=2)

                if self.sync_target.upload_file(local_temp, memo_file):
                    uploaded += 1
                    # Update metadata
                    self.metadata[memo_id] = SyncMetadata(
                        checksum=checksum,
                        last_sync_time=datetime.now(timezone.utc).isoformat(),
                    )
                    if remote_tombstone:
                        if not self.sync_target.delete_file(tombstone_file):
                            self.logger.warning(
                                "Failed to remove obsolete tombstone for %s", memo_id
                            )

                local_temp.unlink(missing_ok=True)

            for memo_id, deleted_at in self.store._get_memo_deletions().items():
                if memo_id in memo_ids:
                    self.store._clear_memo_deletion(memo_id)
                    continue

                deletion_time = self._parse_iso_timestamp(deleted_at)
                if not deletion_time:
                    self.logger.warning("Skipping deletion for %s: invalid timestamp", memo_id)
                    continue

                memo_file = self._memo_file_path(memo_id)
                remote_memo = self._read_remote_memo(memo_file, memo_id)
                if remote_memo:
                    remote_time = self._parse_iso_timestamp(remote_memo.get("updated_at"))
                    if not remote_time:
                        self.logger.warning(
                            "Skipping deletion for %s: remote timestamp is invalid", memo_id
                        )
                        continue
                    if remote_time > deletion_time:
                        self.logger.warning(
                            "Keeping remote memo %s: remote version is newer than deletion",
                            memo_id,
                        )
                        self.store._clear_memo_deletion(memo_id)
                        continue

                remote_tombstone = self._read_remote_tombstone(memo_id)
                tombstone_ready = False
                if remote_tombstone:
                    tombstone_time = self._parse_iso_timestamp(
                        remote_tombstone.get("deleted_at")
                    )
                    tombstone_ready = bool(tombstone_time and tombstone_time >= deletion_time)

                if not tombstone_ready:
                    tombstone_ready = self._write_remote_tombstone(memo_id, deleted_at)

                if not tombstone_ready:
                    continue

                if remote_memo:
                    if self.sync_target.delete_file(memo_file):
                        deleted += 1
                        self.store._clear_memo_deletion(memo_id)
                else:
                    self.store._clear_memo_deletion(memo_id)

            self._save_metadata()
            self.logger.info(f"Push complete: {uploaded} uploaded, {deleted} deleted")

        except Exception as e:
            self.logger.error(f"Push failed: {e}")

        return uploaded, deleted

    def pull(self) -> Tuple[int, int]:
        """
        Pull remote changes from sync target.

        Returns:
            Tuple of (downloaded, updated) counts
        """
        if not self.sync_target.connect():
            self.logger.error("Failed to connect to sync target")
            return 0, 0

        downloaded = 0
        updated = 0

        try:
            remote_files = self.sync_target.list_files("/memos/")
            memo_files = []
            tombstones: Dict[str, Dict[str, Any]] = {}

            for remote_file in remote_files:
                memo_id = Path(remote_file).stem
                if remote_file.endswith(".tombstone"):
                    tombstone = self._read_remote_json(remote_file, memo_id, "tombstone")
                    if tombstone and tombstone.get("id") == memo_id:
                        tombstones[memo_id] = tombstone
                elif remote_file.endswith(".json"):
                    memo_files.append(remote_file)

            for memo_id, tombstone in tombstones.items():
                deletion_time = self._parse_iso_timestamp(tombstone.get("deleted_at"))
                if not deletion_time:
                    continue

                local_memo = self.store.get_by_id(memo_id)
                if not local_memo:
                    self.metadata.pop(memo_id, None)
                    continue

                local_time = self._parse_iso_timestamp(local_memo.get("updated_at"))
                if not local_time or deletion_time >= local_time:
                    if self.store._delete_synced_memo(memo_id):
                        updated += 1
                    self.metadata.pop(memo_id, None)

            for remote_file in memo_files:
                memo_id = Path(remote_file).stem
                local_file = self.sync_dir / f"{memo_id}.json"

                if self.sync_target.download_file(remote_file, local_file):
                    # Verify the fetched size before json.load materializes
                    # it: a custom target is not required to bound its own
                    # downloads, so the manager enforces the limit itself.
                    local_size = local_file.stat().st_size
                    if local_size > MAX_REMOTE_FILE_SIZE:
                        self.logger.error(
                            f"Skipping oversized remote memo file {remote_file}: "
                            f"{local_size} bytes exceeds the "
                            f"{MAX_REMOTE_FILE_SIZE} byte limit"
                        )
                        local_file.unlink(missing_ok=True)
                        continue

                    downloaded += 1

                    # Load and update local memo if needed
                    try:
                        with open(local_file, "r", encoding="utf-8") as f:
                            remote_memo = memo_json.load(f)

                        remote_time = self._parse_iso_timestamp(remote_memo.get("updated_at"))
                        tombstone = tombstones.get(memo_id)
                        if tombstone:
                            deletion_time = self._parse_iso_timestamp(
                                tombstone.get("deleted_at")
                            )
                            if deletion_time and (not remote_time or deletion_time >= remote_time):
                                self.logger.debug(
                                    "Skipping stale remote memo %s: deletion is newer", memo_id
                                )
                                local_file.unlink(missing_ok=True)
                                continue

                        # Check for conflicts based on timestamp
                        local_memo = self.store.get_by_id(memo_id)
                        if local_memo:
                            local_time = self._parse_iso_timestamp(
                                local_memo.get("updated_at")
                            )

                            remote_wins = False
                            if local_time and remote_time:
                                remote_wins = remote_time > local_time or (
                                    remote_time == local_time
                                    and self._memo_conflict_key(remote_memo)
                                    > self._memo_conflict_key(local_memo)
                                )

                            if remote_wins:
                                self.logger.debug(f"Remote version newer for {memo_id}")
                                synced_memo = self.store._update_synced_memo(
                                    memo_id,
                                    remote_memo.get("content", ""),
                                    tags=remote_memo.get("tags"),
                                    category=remote_memo.get("category"),
                                    status=remote_memo.get("status"),
                                    created_at=self._iso_timestamp_or_none(
                                        remote_memo.get("created_at")
                                    ),
                                    updated_at=self._iso_timestamp_or_none(
                                        remote_memo.get("updated_at")
                                    ),
                                )
                                if synced_memo:
                                    updated += 1
                                    self.metadata[memo_id] = SyncMetadata(
                                        checksum=self._get_checksum(
                                            synced_memo["content"]
                                        ),
                                        last_sync_time=datetime.now(
                                            timezone.utc
                                        ).isoformat(),
                                    )

                        else:
                            # New remote memo, import it
                            synced_memo = self.store._add_synced_memo(
                                memo_id,
                                remote_memo.get("content", ""),
                                tags=remote_memo.get("tags", []),
                                category=remote_memo.get("category", "default"),
                                created_at=self._iso_timestamp_or_none(
                                    remote_memo.get("created_at")
                                ),
                                updated_at=self._iso_timestamp_or_none(
                                    remote_memo.get("updated_at")
                                ),
                            )
                            updated += 1
                            self.metadata[memo_id] = SyncMetadata(
                                checksum=self._get_checksum(synced_memo["content"]),
                                last_sync_time=datetime.now(timezone.utc).isoformat(),
                            )

                    except Exception as e:
                        self.logger.warning(f"Failed to process {memo_id}: {e}")

                    local_file.unlink(missing_ok=True)

            self._save_metadata()
            self.logger.info(f"Pull complete: {downloaded} downloaded, {updated} updated")

        except Exception as e:
            self.logger.error(f"Pull failed: {e}")

        return downloaded, updated

    def sync(self) -> None:
        """
        Perform bi-directional synchronization.

        Pushes local changes first, then pulls remote changes.
        """
        self.logger.info("Starting sync...")
        up, down = self.push()
        down, updated = self.pull()
        self.logger.info(f"Sync complete: {up} uploaded, {down} downloaded, {updated} updated")


# Convenience functions for quick setup
def create_local_sync(store, sync_dir: Path) -> CloudSyncManager:
    """Create a local filesystem sync manager."""
    target = LocalSyncTarget(sync_dir)
    return CloudSyncManager(store, target, sync_dir)


def create_webdav_sync(
    store, url: str, username: str, password: str, sync_dir: Path
) -> CloudSyncManager:
    """Create a WebDAV sync manager."""
    target = WebDAVSyncTarget(url, username, password)
    return CloudSyncManager(store, target, sync_dir)
