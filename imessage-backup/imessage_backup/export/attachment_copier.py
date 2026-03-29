"""
Attachment copier for iMessage Backup.

Copies attachment files from ~/Library/Messages/Attachments/ to the
output directory, deduplicating by SHA256 so forwarded photos are stored
only once.

Destination layout:
    <output_dir>/attachments/<first2_of_sha256>/<sha256>.<ext>

If an attachment's source file doesn't exist (iCloud not downloaded,
deleted, etc.), the record is preserved with originally_missing=True
so the manifest and consistency checker can report it accurately.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..db.models import Attachment

log = logging.getLogger(__name__)


@dataclass
class AttachmentRecord:
    source_path: Optional[Path]
    dest_path: Path
    sha256: str
    size_bytes: int
    mime_type: Optional[str]
    originally_missing: bool


def _sha256_file(path: Path) -> str:
    """Compute SHA256 of a file, reading in 1 MB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1_048_576), b""):
            h.update(chunk)
    return h.hexdigest()


def _dest_for_sha256(output_dir: Path, sha256: str, ext: str) -> Path:
    """Build the deduplicated destination path for a file."""
    prefix = sha256[:2]
    return output_dir / "attachments" / prefix / f"{sha256}{ext}"


class AttachmentCopier:
    """
    Copies attachments to the backup destination with SHA256 deduplication.

    Usage:
        copier = AttachmentCopier(output_dir, skip=False)
        attachment = copier.copy(attachment)  # returns attachment with dest_path + sha256 set
        records = copier.get_all_records()    # for manifest
    """

    def __init__(self, output_dir: Path, skip: bool = False) -> None:
        self._output_dir = output_dir
        self._skip = skip
        self._records: list[AttachmentRecord] = []
        self._seen_sha256: dict[str, Path] = {}  # sha256 → dest_path (for dedup)

        if not skip:
            (output_dir / "attachments").mkdir(parents=True, exist_ok=True)

    def copy(self, attachment: Attachment) -> Attachment:
        """
        Copy the attachment file to the output directory.

        Modifies attachment.dest_path, attachment.sha256, and
        attachment.originally_missing in place, then returns the attachment.
        """
        if self._skip:
            return attachment

        src = attachment.filename
        if src is None or not src.exists():
            attachment.originally_missing = True
            if src:
                log.debug("Attachment missing from disk (possibly iCloud): %s", src)
            else:
                log.debug("Attachment has no filename (rowid=%s)", attachment.rowid)
            # Still record it so the manifest tracks missing attachments
            placeholder_sha = f"MISSING_{attachment.guid}"
            record = AttachmentRecord(
                source_path=src,
                dest_path=self._output_dir / "attachments" / "missing" / attachment.guid,
                sha256=placeholder_sha,
                size_bytes=0,
                mime_type=attachment.mime_type,
                originally_missing=True,
            )
            self._records.append(record)
            attachment.dest_path = record.dest_path
            attachment.sha256 = placeholder_sha
            return attachment

        # Compute SHA256 to deduplicate
        try:
            sha256 = _sha256_file(src)
        except OSError as exc:
            log.warning("Cannot read attachment %s: %s", src, exc)
            attachment.originally_missing = True
            return attachment

        # Determine destination
        ext = src.suffix.lower()
        dest = _dest_for_sha256(self._output_dir, sha256, ext)

        # Dedup: if we've already copied this exact file, reuse it
        if sha256 in self._seen_sha256:
            existing_dest = self._seen_sha256[sha256]
            attachment.dest_path = existing_dest
            attachment.sha256 = sha256
            log.debug("Deduplication: reusing %s for %s", existing_dest, src)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(src, dest)
                log.debug("Copied %s → %s", src, dest)
            self._seen_sha256[sha256] = dest
            attachment.dest_path = dest
            attachment.sha256 = sha256

        record = AttachmentRecord(
            source_path=src,
            dest_path=dest,
            sha256=sha256,
            size_bytes=dest.stat().st_size,
            mime_type=attachment.mime_type,
            originally_missing=False,
        )
        self._records.append(record)
        return attachment

    def get_all_records(self) -> list[AttachmentRecord]:
        """Return all attachment records accumulated so far."""
        return list(self._records)
