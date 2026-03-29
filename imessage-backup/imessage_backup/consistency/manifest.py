"""
Manifest writer and reader for iMessage Backup.

Writes manifest.json to the output directory, tracking per-conversation
message counts, file paths, SHA256 hashes, and attachment records.

Design principles:
- Written INCREMENTALLY: update_conversation() is called after each chat
  completes, so a crash mid-export leaves a valid partial manifest.
- ATOMIC final write: finalize() writes via tempfile + os.replace() —
  never leaves a corrupt manifest on disk.
- RELOCATABLE: all paths stored relative to output_dir.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
TOOL_VERSION = "1.0.0"


def _sha256_file(path: Path) -> str:
    """Compute SHA256 of a file, reading in 1 MB chunks."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1_048_576), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: Optional[Path], output_dir: Path) -> Optional[str]:
    """Return path relative to output_dir as a string, or None."""
    if path is None:
        return None
    try:
        return str(path.relative_to(output_dir))
    except ValueError:
        return str(path)


@dataclass
class ConversationEntry:
    chat_id: int
    chat_guid: str
    display_name: str
    service: str
    is_group: bool
    message_count: int
    icloud_placeholder_count: int
    json_path: Optional[str]       # relative to output_dir
    json_sha256: Optional[str]
    html_path: Optional[str]       # relative to output_dir
    html_sha256: Optional[str]
    exported_at: str               # ISO timestamp


@dataclass
class AttachmentEntry:
    source_path: Optional[str]
    dest_path: str                 # relative to output_dir
    sha256: str
    size_bytes: int
    mime_type: Optional[str]
    originally_missing: bool


@dataclass
class Manifest:
    schema_version: int
    tool_version: str
    export_timestamp: str
    source_db_path: str
    source_db_sha256: str
    config_summary: dict
    totals: dict
    conversations: dict[str, ConversationEntry] = field(default_factory=dict)
    attachments: list[AttachmentEntry] = field(default_factory=list)


class ManifestWriter:
    """
    Builds and writes manifest.json incrementally.

    Call update_conversation() after each chat exports.
    Call update_attachments() once after all attachments are copied.
    Call finalize() at the very end to write the final manifest.json.
    """

    def __init__(self, output_dir: Path, source_db: Path) -> None:
        self._output_dir = output_dir
        self._source_db = source_db
        self._manifest_path = output_dir / "manifest.json"

        # In-progress data
        self._conversations: dict[str, ConversationEntry] = {}
        self._attachments: list[AttachmentEntry] = []
        self._export_timestamp = datetime.now(timezone.utc).isoformat()

    def update_conversation(
        self,
        summary,           # ConversationSummary from export/base.py
        output_dir: Path,
    ) -> None:
        """Record a completed conversation in the manifest."""
        json_sha = None
        if summary.json_path and summary.json_path.exists():
            try:
                json_sha = _sha256_file(summary.json_path)
            except OSError as exc:
                log.warning("Cannot hash %s: %s", summary.json_path, exc)

        html_sha = None
        if summary.html_path and summary.html_path.exists():
            try:
                html_sha = _sha256_file(summary.html_path)
            except OSError as exc:
                log.warning("Cannot hash %s: %s", summary.html_path, exc)

        entry = ConversationEntry(
            chat_id=summary.chat_id,
            chat_guid=summary.chat_guid,
            display_name=summary.display_name,
            service=summary.service,
            is_group=summary.is_group,
            message_count=summary.message_count_written,
            icloud_placeholder_count=summary.icloud_placeholder_count,
            json_path=_rel(summary.json_path, output_dir),
            json_sha256=json_sha,
            html_path=_rel(summary.html_path, output_dir),
            html_sha256=html_sha,
            exported_at=datetime.now(timezone.utc).isoformat(),
        )
        self._conversations[str(summary.chat_id)] = entry

        # Write a partial manifest after every conversation so crashes don't lose all progress
        self._write_partial()

    def update_attachments(self, records: list, output_dir: Path) -> None:
        """Record all attachment copy records in the manifest."""
        for rec in records:
            self._attachments.append(
                AttachmentEntry(
                    source_path=str(rec.source_path) if rec.source_path else None,
                    dest_path=_rel(rec.dest_path, output_dir) or str(rec.dest_path),
                    sha256=rec.sha256,
                    size_bytes=rec.size_bytes,
                    mime_type=rec.mime_type,
                    originally_missing=rec.originally_missing,
                )
            )

    def finalize(self, source_db_sha256: str, config_summary: dict) -> Path:
        """Write the final manifest.json atomically and return its path."""
        total_messages = sum(e.message_count for e in self._conversations.values())
        total_placeholders = sum(e.icloud_placeholder_count for e in self._conversations.values())
        total_attachment_bytes = sum(
            a.size_bytes for a in self._attachments if not a.originally_missing
        )

        manifest = {
            "schema_version": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "export_timestamp": self._export_timestamp,
            "source_db_path": str(self._source_db),
            "source_db_sha256": source_db_sha256,
            "config_summary": config_summary,
            "totals": {
                "conversation_count": len(self._conversations),
                "message_count": total_messages,
                "icloud_placeholder_count": total_placeholders,
                "attachment_count": len(self._attachments),
                "attachment_count_missing": sum(1 for a in self._attachments if a.originally_missing),
                "attachment_bytes_total": total_attachment_bytes,
            },
            "conversations": {
                k: _entry_to_dict(v) for k, v in self._conversations.items()
            },
            "attachments": [_att_entry_to_dict(a) for a in self._attachments],
        }

        # Atomic write via temp file + os.replace
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=self._output_dir, prefix=".manifest_tmp_", suffix=".json"
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=2, ensure_ascii=False)
                f.write("\n")
            os.replace(tmp_path, self._manifest_path)
            log.info("Manifest written → %s", self._manifest_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

        return self._manifest_path

    def load(self, path: Path) -> dict:
        """Load a manifest JSON file and return its contents as a dict."""
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)

    def _write_partial(self) -> None:
        """Write a partial manifest (without finalization) after each conversation."""
        partial = {
            "schema_version": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "export_timestamp": self._export_timestamp,
            "source_db_path": str(self._source_db),
            "partial": True,
            "conversations": {
                k: _entry_to_dict(v) for k, v in self._conversations.items()
            },
        }
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=self._output_dir, prefix=".manifest_partial_", suffix=".json"
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                json.dump(partial, f, indent=2, ensure_ascii=False)
            os.replace(tmp_path, self._manifest_path)
        except Exception as exc:
            log.warning("Could not write partial manifest: %s", exc)
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _entry_to_dict(e: ConversationEntry) -> dict:
    return {
        "chat_id": e.chat_id,
        "chat_guid": e.chat_guid,
        "display_name": e.display_name,
        "service": e.service,
        "is_group": e.is_group,
        "message_count": e.message_count,
        "icloud_placeholder_count": e.icloud_placeholder_count,
        "json_path": e.json_path,
        "json_sha256": e.json_sha256,
        "html_path": e.html_path,
        "html_sha256": e.html_sha256,
        "exported_at": e.exported_at,
    }


def _att_entry_to_dict(a: AttachmentEntry) -> dict:
    return {
        "source_path": a.source_path,
        "dest_path": a.dest_path,
        "sha256": a.sha256,
        "size_bytes": a.size_bytes,
        "mime_type": a.mime_type,
        "originally_missing": a.originally_missing,
    }
