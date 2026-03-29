"""Tests for export/json_exporter.py."""

import json
from pathlib import Path

import pytest

from imessage_backup.db.models import Chat, Handle
from imessage_backup.db.queries import iter_chats, iter_messages, load_all_handles
from imessage_backup.export.json_exporter import JSONExporter


def test_exports_all_messages(sample_conn, output_dir):
    """All messages for a chat must appear in the JSON output."""
    handles = load_all_handles(sample_conn)
    contact_names = {hid: None for hid in handles}

    exporter = JSONExporter(output_dir)

    chats = list(iter_chats(sample_conn))
    chat1 = chats[0]

    exporter.begin_conversation(chat1, handles, contact_names)
    messages = list(iter_messages(sample_conn, chat1.rowid))
    for msg in messages:
        exporter.write_message(msg)
    summary = exporter.end_conversation()
    exporter.finalize([summary])

    # Verify JSON file exists and is valid
    json_path = output_dir / "json" / f"{chat1.safe_name}.json"
    assert json_path.exists(), f"JSON file not found: {json_path}"

    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    assert "chat" in data
    assert "messages" in data
    assert len(data["messages"]) == len(messages)
    assert summary.message_count_written == len(messages)


def test_json_is_valid_for_group_chat(sample_conn, output_dir):
    """Group chat exports should include participant info."""
    handles = load_all_handles(sample_conn)
    contact_names = {hid: None for hid in handles}

    exporter = JSONExporter(output_dir)
    chats = list(iter_chats(sample_conn))
    group_chat = chats[1]  # Chat 2 is group

    exporter.begin_conversation(group_chat, handles, contact_names)
    for msg in iter_messages(sample_conn, group_chat.rowid):
        exporter.write_message(msg)
    summary = exporter.end_conversation()
    exporter.finalize([summary])

    json_path = output_dir / "json" / f"{group_chat.safe_name}.json"
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    assert data["chat"]["is_group"] is True
    assert len(data["participants"]) == 2


def test_message_fields_present(sample_conn, output_dir):
    """Each message JSON object must contain required fields."""
    handles = load_all_handles(sample_conn)
    exporter = JSONExporter(output_dir)
    chat = list(iter_chats(sample_conn))[0]

    exporter.begin_conversation(chat, handles, {})
    messages = list(iter_messages(sample_conn, chat.rowid))
    for msg in messages:
        exporter.write_message(msg)
    exporter.end_conversation()

    json_path = output_dir / "json" / f"{chat.safe_name}.json"
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)

    required_fields = {"rowid", "guid", "text", "date", "is_from_me", "service",
                       "is_tapback", "is_icloud_placeholder", "attachments", "tapbacks"}
    for msg in data["messages"]:
        missing = required_fields - set(msg.keys())
        assert not missing, f"Message missing fields: {missing}"


def test_resume_skips_existing(sample_conn, output_dir):
    """With resume=True, existing JSON files should not be re-exported."""
    handles = load_all_handles(sample_conn)
    exporter = JSONExporter(output_dir, resume=False)
    chat = list(iter_chats(sample_conn))[0]

    # First export
    exporter.begin_conversation(chat, handles, {})
    for msg in iter_messages(sample_conn, chat.rowid):
        exporter.write_message(msg)
    exporter.end_conversation()

    # Now check resume detection
    resume_exporter = JSONExporter(output_dir, resume=True)
    assert resume_exporter.is_already_exported(chat) is True
