"""
SQLite connection management for iMessage Backup.

Produces a transactionally consistent, read-only snapshot of chat.db.

Why not just copy the files?
    chat.db runs in WAL mode, so its state is spread across chat.db,
    chat.db-wal and chat.db-shm. Copying those three files one after another
    is *not* atomic: if Messages.app commits between the copies, the resulting
    WAL can reference pages that disagree with the copied database and the
    snapshot is torn. SQLite's Online Backup API instead holds a read lock for
    the duration and emits a single consistent database, so that is the primary
    path here. The file copy remains only as a last-resort fallback.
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
    """Context manager yielding a read-only connection to a consistent snapshot."""

    def __init__(self, source_db: Path) -> None:
        self._source_db = source_db
        self._tmp_dir: Optional[tempfile.TemporaryDirectory] = None
        self._conn: Optional[sqlite3.Connection] = None

    # -- context manager -------------------------------------------------

    def __enter__(self) -> sqlite3.Connection:
        if not self._source_db.exists():
            raise DatabaseNotFoundError(f"chat.db not found: {self._source_db}")

        self._tmp_dir = tempfile.TemporaryDirectory(prefix="imessage_snapshot_")
        tmp_path = Path(self._tmp_dir.name)
        snapshot_db = tmp_path / self._source_db.name

        try:
            self._make_snapshot(self._source_db, snapshot_db)
            self._conn = self._open_readonly(snapshot_db)
        except Exception:
            self._cleanup()
            raise

        self._check_integrity()
        return self._conn

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self._cleanup()

    def _cleanup(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None
        if self._tmp_dir is not None:
            try:
                self._tmp_dir.cleanup()
            except Exception:
                pass
            self._tmp_dir = None

    # -- snapshot creation -----------------------------------------------

    def _make_snapshot(self, source: Path, dest: Path) -> None:
        """
        Create a consistent snapshot of `source` at `dest`.

        SAFETY INVARIANT: the source database is only ever *read*. It is never
        opened with a writable handle. That matters because opening a WAL
        database read-write lets SQLite run recovery and checkpoint on close,
        which rewrites the user's live chat.db and truncates its -wal. This
        tool must never modify the Messages database, so when the read-only
        path fails the fallback copies the files out first and does any
        recovery work on the copy instead.
        """
        # 1. Preferred: Online Backup API over a strictly read-only handle.
        if self._try_backup_api(source, dest):
            return

        # 2. Fallback: copy the WAL triplet (a pure read of the source), then
        #    consolidate the copy into a single clean database. Any WAL replay
        #    happens against our temporary copy, never the original.
        log.debug(
            "Read-only backup API unavailable; copying WAL triplet and "
            "consolidating the copy instead."
        )
        staging = dest.parent / f"staging_{dest.name}"
        self._copy_wal_triplet(source, staging)

        if self._consolidate_copy(staging, dest):
            return

        # 3. Last resort: use the raw copy as-is.
        log.warning(
            "Could not consolidate the copied database. Using the raw file copy, "
            "which is not atomic — if Messages was writing during the copy this "
            "snapshot may be inconsistent. Quit Messages and re-run if the "
            "consistency check reports problems. (Your original chat.db was not "
            "modified.)"
        )
        if staging.exists():
            shutil.copy2(staging, dest)
        for ext in ("-shm", "-wal"):
            side = staging.parent / (staging.name + ext)
            if side.exists():
                shutil.copy2(side, dest.parent / (dest.name + ext))

    def _consolidate_copy(self, staging: Path, dest: Path) -> bool:
        """
        Collapse a copied WAL triplet into a single self-contained database.

        Operates only on our temporary copy, so the read-write handle used here
        can never reach the user's original database.
        """
        src_conn = None
        dst_conn = None
        try:
            src_conn = sqlite3.connect(str(staging), timeout=30.0)
            dst_conn = sqlite3.connect(str(dest))
            src_conn.backup(dst_conn)
            dst_conn.commit()
            log.debug("Consolidated copied database → %s", dest)
            return True
        except sqlite3.Error as exc:
            log.debug("Could not consolidate copied database: %s", exc)
            return False
        finally:
            for conn in (src_conn, dst_conn):
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _try_backup_api(self, source: Path, dest: Path) -> bool:
        """
        Attempt a consistent copy via sqlite3's backup API. Returns success.

        The source handle is always opened `mode=ro`; this function must never
        acquire write access to the user's database.
        """
        uri = f"file:{source}?mode=ro"
        src_conn = None
        dst_conn = None
        try:
            src_conn = sqlite3.connect(uri, uri=True, timeout=30.0)
            dst_conn = sqlite3.connect(str(dest))
            src_conn.backup(dst_conn)
            dst_conn.commit()
            log.debug("Snapshot created via read-only backup API → %s", dest)
            return True
        except sqlite3.Error as exc:
            msg = str(exc).lower()
            if "permission" in msg or "unable to open" in msg:
                # Distinguish a genuine permissions problem from WAL/shm quirks:
                # if we cannot even stat the source, it is Full Disk Access.
                if not _is_readable(source):
                    raise FullDiskAccessError(
                        f"Permission denied reading {source}. Grant Full Disk "
                        "Access to your terminal in System Settings → Privacy & "
                        "Security → Full Disk Access, then re-run."
                    ) from exc
            log.debug("Read-only backup API attempt failed: %s", exc)
            return False
        finally:
            for conn in (src_conn, dst_conn):
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _copy_wal_triplet(self, source: Path, dest: Path) -> None:
        """Fallback: copy chat.db plus its -shm/-wal sidecars."""
        for ext in _WAL_EXTENSIONS:
            src_file = source.parent / (source.name + ext)
            dst_file = dest.parent / (dest.name + ext)
            if not src_file.exists():
                continue
            try:
                shutil.copy2(src_file, dst_file)
                log.debug("Copied %s → %s", src_file, dst_file)
            except PermissionError as exc:
                raise FullDiskAccessError(
                    f"Permission denied reading {src_file}. Grant Full Disk "
                    "Access to your terminal in System Settings → Privacy & "
                    "Security → Full Disk Access, then re-run."
                ) from exc

    # -- opening and validation -------------------------------------------

    def _open_readonly(self, snapshot_db: Path) -> sqlite3.Connection:
        try:
            conn = sqlite3.connect(f"file:{snapshot_db}?mode=ro", uri=True)
        except sqlite3.OperationalError as exc:
            raise DatabaseLockedError(
                f"Cannot open snapshot database {snapshot_db}: {exc}"
            ) from exc
        conn.row_factory = sqlite3.Row
        return conn

    def _check_integrity(self) -> None:
        """Run PRAGMA integrity_check on the snapshot and log the result."""
        if self._conn is None:
            return
        try:
            result = self._conn.execute("PRAGMA integrity_check").fetchone()[0]
            if result != "ok":
                log.warning("PRAGMA integrity_check on snapshot returned: %s", result)
            else:
                log.debug("Snapshot integrity check passed.")
        except sqlite3.Error as exc:
            log.warning("Could not run integrity_check: %s", exc)


def _is_readable(path: Path) -> bool:
    try:
        with open(path, "rb") as f:
            f.read(1)
        return True
    except OSError:
        return False
