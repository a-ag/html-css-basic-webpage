"""Tests for consistency/checker.py and consistency/manifest.py."""

import json
from pathlib import Path

import pytest

from imessage_backup.consistency.checker import ConsistencyChecker, ConsistencyReport
from imessage_backup.consistency.manifest import ManifestWriter
from imessage_backup.db.queries import iter_chats, iter_messages, load_all_handles
from imessage_backup.export.base import ConversationSummary
from imessage_backup.export.json_exporter import JSONExporter


def _do_full_export(sample_conn, output_dir):
    """Helper: export all chats and return summaries."""
    handles = load_all_handles(sample_conn)
    exporter = JSONExporter(output_dir)
    summaries = []

    for chat in iter_chats(sample_conn):
        exporter.begin_conversation(chat, handles, {})
        for msg in iter_messages(sample_conn, chat.rowid):
            exporter.write_message(msg)
        summaries.append(exporter.end_conversation())

    exporter.finalize(summaries)
    return summaries


def test_manifest_writer_creates_file(sample_conn, output_dir, sample_db):
    summaries = _do_full_export(sample_conn, output_dir)

    writer = ManifestWriter(output_dir, sample_db)
    for s in summaries:
        writer.update_conversation(s, output_dir)
    manifest_path = writer.finalize("abc123deadbeef", {"skip_attachments": True})

    assert manifest_path.exists()
    with open(manifest_path) as f:
        data = json.load(f)

    assert data["schema_version"] == 1
    assert "totals" in data
    assert data["totals"]["conversation_count"] == 2
    assert str(summaries[0].chat_id) in data["conversations"]


def test_consistency_check_passes_after_clean_export(sample_conn, output_dir, sample_db):
    summaries = _do_full_export(sample_conn, output_dir)

    writer = ManifestWriter(output_dir, sample_db)
    for s in summaries:
        writer.update_conversation(s, output_dir)
    writer.update_attachments([], output_dir)
    writer.finalize("abc123", {})

    manifest_data = writer.load(output_dir / "manifest.json")
    checker = ConsistencyChecker(sample_conn, output_dir, manifest_data)
    report = checker.run(summaries)

    assert isinstance(report, ConsistencyReport)
    assert report.message_count_mismatches == [], f"Unexpected mismatches: {report.message_count_mismatches}"
    assert report.passed is True


def test_consistency_detects_missing_messages(sample_conn, output_dir, sample_db):
    """If a JSON file is missing one message, consistency check should detect it."""
    summaries = _do_full_export(sample_conn, output_dir)

    # Corrupt: truncate first JSON file to remove one message
    chat1_summary = summaries[0]
    json_path = chat1_summary.json_path
    with open(json_path, "r") as f:
        data = json.load(f)

    # Remove last message
    data["messages"] = data["messages"][:-1]
    with open(json_path, "w") as f:
        json.dump(data, f)

    writer = ManifestWriter(output_dir, sample_db)
    for s in summaries:
        writer.update_conversation(s, output_dir)
    writer.finalize("abc123", {})

    manifest_data = writer.load(output_dir / "manifest.json")
    checker = ConsistencyChecker(sample_conn, output_dir, manifest_data)
    report = checker.run(summaries)

    assert len(report.message_count_mismatches) >= 1
    mismatch = report.message_count_mismatches[0]
    assert mismatch["delta"] > 0  # DB has more messages than JSON


def test_manifest_is_incremental(sample_conn, output_dir, sample_db):
    """Partial manifest should be written after first conversation, before finalize."""
    handles = load_all_handles(sample_conn)
    exporter = JSONExporter(output_dir)
    writer = ManifestWriter(output_dir, sample_db)

    chats = list(iter_chats(sample_conn))
    chat1 = chats[0]

    exporter.begin_conversation(chat1, handles, {})
    for msg in iter_messages(sample_conn, chat1.rowid):
        exporter.write_message(msg)
    s1 = exporter.end_conversation()
    writer.update_conversation(s1, output_dir)

    # Manifest should exist after first conversation, before finalize
    assert (output_dir / "manifest.json").exists()


def test_consistency_report_to_dict(sample_conn, output_dir, sample_db):
    summaries = _do_full_export(sample_conn, output_dir)
    writer = ManifestWriter(output_dir, sample_db)
    for s in summaries:
        writer.update_conversation(s, output_dir)
    writer.finalize("abc123", {})
    manifest_data = writer.load(output_dir / "manifest.json")

    checker = ConsistencyChecker(sample_conn, output_dir, manifest_data)
    report = checker.run(summaries)
    d = report.to_dict()

    assert "passed" in d
    assert "checked_at" in d
    assert "message_count_mismatches" in d
    assert "missing_attachments" in d
