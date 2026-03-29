"""
Post-export consistency checker for iMessage Backup.

Runs three verification passes after export completes:

Pass 1 — Message Count:
    Re-query DB message count per chat and compare to exported JSON record count.
    Any DB count > JSON count means messages were dropped (exit code 2).

Pass 2 — Attachment Presence:
    Every non-missing attachment in the manifest must exist on disk at dest_path
    with the correct byte size.

Pass 3 — SHA256 Spot-Check:
    Re-hash a deterministic 10% sample + all files < 1 MB and compare to manifest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..db.queries import count_messages_for_chat
from ..exceptions import ConsistencyError

log = logging.getLogger(__name__)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1_048_576), b""):
            h.update(chunk)
    return h.hexdigest()


def _count_json_messages(json_path: Path) -> int:
    """
    Count messages in a streaming JSON file without parsing the whole thing.
    Counts occurrences of '"is_from_me":' which appears exactly once per message
    object (not in chat metadata or attachment sub-objects).
    Falls back to full parse if the fast method gives 0.
    """
    count = 0
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            for line in f:
                count += line.count('"is_from_me":')
        if count > 0:
            return count
        # Fallback: full parse
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return len(data.get("messages", []))
    except Exception as exc:
        log.warning("Could not count messages in %s: %s", json_path, exc)
        return -1  # -1 signals unknown


@dataclass
class ConsistencyReport:
    checked_at: datetime
    checked_chats: int
    message_count_mismatches: list[dict] = field(default_factory=list)
    missing_attachments: list[dict] = field(default_factory=list)
    sha256_mismatches: list[dict] = field(default_factory=list)
    icloud_placeholder_count: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        """True if no messages were lost and no SHA256 mismatches."""
        return (
            not self.message_count_mismatches
            and not self.sha256_mismatches
        )

    def to_dict(self) -> dict:
        return {
            "checked_at": self.checked_at.isoformat(),
            "passed": self.passed,
            "checked_chats": self.checked_chats,
            "message_count_mismatches": self.message_count_mismatches,
            "missing_attachments": self.missing_attachments,
            "sha256_mismatches": self.sha256_mismatches,
            "icloud_placeholder_count": self.icloud_placeholder_count,
            "warnings": self.warnings,
        }


class ConsistencyChecker:
    """
    Runs all three verification passes and returns a ConsistencyReport.

    Usage:
        checker = ConsistencyChecker(conn, output_dir, manifest_data)
        report = checker.run(summaries, since=config.since, until=config.until)
    """

    def __init__(
        self,
        conn: sqlite3.Connection,
        output_dir: Path,
        manifest_data: dict,
    ) -> None:
        self._conn = conn
        self._output_dir = output_dir
        self._manifest = manifest_data

    def run(self, summaries: list, since=None, until=None) -> ConsistencyReport:
        report = ConsistencyReport(
            checked_at=datetime.now(timezone.utc),
            checked_chats=len(summaries),
        )

        log.info("Consistency check: Pass 1 — message counts")
        self._pass1_message_counts(report, summaries, since, until)

        log.info("Consistency check: Pass 2 — attachment presence")
        self._pass2_attachment_presence(report)

        log.info("Consistency check: Pass 3 — SHA256 spot-check")
        self._pass3_sha256_spotcheck(report)

        # Count iCloud placeholders across all conversations
        report.icloud_placeholder_count = sum(
            s.icloud_placeholder_count for s in summaries
        )

        return report

    def _pass1_message_counts(
        self, report: ConsistencyReport, summaries: list, since, until
    ) -> None:
        for summary in summaries:
            db_count = count_messages_for_chat(
                self._conn, summary.chat_id, since=since, until=until
            )
            if summary.json_path and summary.json_path.exists():
                json_count = _count_json_messages(summary.json_path)
            else:
                json_count = summary.message_count_written

            if json_count == -1:
                report.warnings.append(
                    f"Chat {summary.chat_id}: could not count JSON messages"
                )
                continue

            if db_count != json_count:
                delta = db_count - json_count
                report.message_count_mismatches.append({
                    "chat_id": summary.chat_id,
                    "chat_guid": summary.chat_guid,
                    "display_name": summary.display_name,
                    "expected": db_count,
                    "actual": json_count,
                    "delta": delta,
                    "severity": "ERROR" if delta > 0 else "WARNING",
                })
                if delta > 0:
                    log.error(
                        "Chat %d '%s': DB has %d messages but JSON has %d (MISSING %d)",
                        summary.chat_id, summary.display_name, db_count, json_count, delta,
                    )
                else:
                    log.warning(
                        "Chat %d '%s': JSON has %d more messages than DB (%d extra)",
                        summary.chat_id, summary.display_name, -delta, json_count,
                    )
            else:
                log.debug(
                    "Chat %d '%s': ✓ %d messages match",
                    summary.chat_id, summary.display_name, db_count,
                )

    def _pass2_attachment_presence(self, report: ConsistencyReport) -> None:
        attachments = self._manifest.get("attachments", [])
        for att in attachments:
            if att.get("originally_missing"):
                continue  # Expected to be absent

            dest_rel = att.get("dest_path")
            if not dest_rel:
                continue

            dest_path = self._output_dir / dest_rel
            if not dest_path.exists():
                report.missing_attachments.append({
                    "dest_path": dest_rel,
                    "sha256": att.get("sha256"),
                    "reason": "file_not_found",
                })
                log.warning("Missing attachment: %s", dest_path)
                continue

            actual_size = dest_path.stat().st_size
            expected_size = att.get("size_bytes", 0)
            if actual_size != expected_size:
                report.missing_attachments.append({
                    "dest_path": dest_rel,
                    "sha256": att.get("sha256"),
                    "reason": "size_mismatch",
                    "expected_bytes": expected_size,
                    "actual_bytes": actual_size,
                })
                log.warning(
                    "Attachment size mismatch: %s (expected %d, got %d)",
                    dest_path, expected_size, actual_size,
                )

    def _pass3_sha256_spotcheck(self, report: ConsistencyReport) -> None:
        """
        Spot-check SHA256 of:
        - all files < 1 MB (cheap)
        - deterministic 10% sample of larger files (every 10th when sorted by dest_path)
        """
        attachments = self._manifest.get("attachments", [])
        # Filter to present, non-missing attachments with a real sha256
        checkable = [
            a for a in attachments
            if not a.get("originally_missing")
            and a.get("sha256")
            and not a["sha256"].startswith("MISSING_")
            and a.get("dest_path")
        ]

        # Sort for determinism
        checkable.sort(key=lambda a: a["dest_path"])

        to_check = []
        for i, att in enumerate(checkable):
            dest_path = self._output_dir / att["dest_path"]
            if not dest_path.exists():
                continue
            size = dest_path.stat().st_size
            # Always check small files; sample 10% of large files
            if size < 1_048_576 or i % 10 == 0:
                to_check.append(att)

        log.debug("SHA256 spot-check: verifying %d / %d files", len(to_check), len(checkable))

        for att in to_check:
            dest_path = self._output_dir / att["dest_path"]
            try:
                actual_sha = _sha256_file(dest_path)
            except OSError as exc:
                report.warnings.append(f"Could not hash {att['dest_path']}: {exc}")
                continue

            if actual_sha != att["sha256"]:
                report.sha256_mismatches.append({
                    "dest_path": att["dest_path"],
                    "expected_sha256": att["sha256"],
                    "actual_sha256": actual_sha,
                })
                log.error("SHA256 mismatch: %s", att["dest_path"])

        # Also spot-check JSON files
        conversations = self._manifest.get("conversations", {})
        conv_list = list(conversations.values())
        conv_list.sort(key=lambda c: c.get("json_path", ""))
        for i, entry in enumerate(conv_list):
            if i % 10 != 0:
                continue
            json_rel = entry.get("json_path")
            expected_sha = entry.get("json_sha256")
            if not json_rel or not expected_sha:
                continue
            json_path = self._output_dir / json_rel
            if not json_path.exists():
                continue
            try:
                actual_sha = _sha256_file(json_path)
                if actual_sha != expected_sha:
                    report.sha256_mismatches.append({
                        "dest_path": json_rel,
                        "expected_sha256": expected_sha,
                        "actual_sha256": actual_sha,
                        "type": "json_file",
                    })
                    log.error("JSON SHA256 mismatch: %s", json_rel)
            except OSError:
                pass
