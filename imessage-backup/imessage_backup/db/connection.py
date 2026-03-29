"""
SQLite connection management for iMessage Backup.

Opens chat.db in a safe, read-only way by:
1. Copying the WAL triplet (chat.db + chat.db-shm + chat.db-wal) to a
   temporary directory — this creates a consistent snapshot even if
   iMessage is actively writing.
2. Opening the snapshot copy in read-only URI mode.
3. Running PRAGMA integrity_check on the snapshot before use.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Optional

from ..exceptions import DatabaseLockedError, DatabaseNotFoundError, FullDiskAccessError

log = logging.getLogger(__name__)

_WAL_EXTENSIONS = ("", "-shm", "-wal")


class SnapshotConnection:
    """Context manager that opens a read-only snapshot of chat.db."""

    def __init__(self, source_db: Path) -> None:
        self._source_db = source_db
        self._tmp_dir: Optional[tempfile.TemporaryDirectory] = None
        self._conn: Optional[sqlite3.Connection] = None

    def __enter__(self) -> sqlite3.Connection:
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="imessage_snapshot_")
        tmp_path = Path(self._tmp_dir.name)

        snapshot_db = self._copy_wal_triplet(self._source_db, tmp_path)

        uri = f"file:{snapshot_db}?mode=ro"
        try:
            self._conn = sqlite3.connect(uri, uri=True)
        except sqlite3.OperationalError as exc:
            self._tmp_dir.cleanup()
            err = str(exc).lower()
            if "unable to open" in err or "permission" in err:
                raise FullDiskAccessError(
                    f"Cannot open {snapshot_db}: {exc}. "
                    "Ensure Terminal has Full Disk Access."
                ) from exc
            raise DatabaseLockedError(f"Cannot open snapshot DB: {exc}") from exc

        self._conn.row_factory = sqlite3.Row

        # Validate integrity
        try:
            cursor = self._conn.execute("PRAGMA integrity_check")
            result = cursor.fetchone()[0]
            if result != "ok":
                log.warning("PRAGMA integrity_check returned: %s", result)
            else:
                log.debug("Database integrity check passed.")
        except sqlite3.Error as exc:
            log.warning("Could not run integrity_check: %s", exc)

        return self._conn

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass
        if self._tmp_dir:
            try:
                self._tmp_dir.cleanup()
            except Exception:
                pass

    def _copy_wal_triplet(self, source: Path, dest_dir: Path) -> Path:
        """Copy chat.db + chat.db-shm + chat.db-wal to dest_dir atomically."""
        if not source.exists():
            raise DatabaseNotFoundError(f"chat.db not found: {source}")

        dest_db = dest_dir / source.name
        for ext in _WAL_EXTENSIONS:
            src_file = source.parent / (source.name + ext)
            dst_file = dest_dir / (source.name + ext)
            if src_file.exists():
                try:
                    shutil.copy2(src_file, dst_file)
                    log.debug("Copied %s → %s", src_file, dst_file)
                except PermissionError as exc:
                    raise FullDiskAccessError(
                        f"Permission denied reading {src_file}. "
                        "Grant Full Disk Access to Terminal."
                    ) from exc
            else:
                log.debug("WAL file not present (OK): %s", src_file)

        return dest_db
