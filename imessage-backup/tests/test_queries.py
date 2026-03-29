"""Tests for db/queries.py."""

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from imessage_backup.db.queries import (
    count_messages_for_chat,
    iter_chats,
    iter_messages,
    load_all_handles,
)
from imessage_backup.db.models import Chat, Handle, Message


def test_load_all_handles(sample_conn):
    handles = load_all_handles(sample_conn)
    assert len(handles) == 3
    assert handles[1].identifier == "+14155550101"
    assert handles[3].identifier == "alice@example.com"


def test_iter_chats_all(sample_conn):
    chats = list(iter_chats(sample_conn))
    assert len(chats) == 2
    chat1, chat2 = chats
    assert chat1.rowid == 1
    assert chat1.service == "iMessage"
    assert not chat1.is_group
    assert chat2.rowid == 2
    assert chat2.display_name == "Family Group"
    assert chat2.is_group


def test_iter_chats_filter(sample_conn):
    chats = list(iter_chats(sample_conn, chat_ids=[1]))
    assert len(chats) == 1
    assert chats[0].rowid == 1


def test_count_messages_for_chat(sample_conn):
    # Chat 1 has 4 messages (including tapback)
    assert count_messages_for_chat(sample_conn, 1) == 4
    # Chat 2 has 2 messages
    assert count_messages_for_chat(sample_conn, 2) == 2


def test_count_messages_date_filter(sample_conn):
    # Filter to only March 2024 — chat 1 has 4 messages, chat 2 has 0
    since = datetime(2024, 3, 1, tzinfo=timezone.utc)
    until = datetime(2024, 3, 31, tzinfo=timezone.utc)
    assert count_messages_for_chat(sample_conn, 1, since=since, until=until) == 4
    assert count_messages_for_chat(sample_conn, 2, since=since, until=until) == 0


def test_iter_messages_basic(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=1))
    assert len(messages) == 4

    first = messages[0]
    assert first.guid == "msg-guid-001"
    assert first.text == "Hello there!"
    assert first.is_from_me is True
    assert first.is_tapback is False


def test_iter_messages_tapback(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=1))
    tapbacks = [m for m in messages if m.is_tapback]
    assert len(tapbacks) == 1
    tb = tapbacks[0]
    assert tb.associated_message_guid == "msg-guid-001"
    assert tb.associated_message_type == 2000


def test_iter_messages_placeholder(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=1))
    placeholders = [m for m in messages if m.is_icloud_placeholder]
    assert len(placeholders) == 1


def test_iter_messages_attachment(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=1))
    with_attachments = [m for m in messages if m.attachments]
    assert len(with_attachments) == 1
    att = with_attachments[0].attachments[0]
    assert att.mime_type == "image/jpeg"
    assert att.total_bytes == 204800


def test_iter_messages_group(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=2))
    assert len(messages) == 2
    assert messages[1].handle_id == 2


def test_chat_safe_name(sample_conn):
    chats = list(iter_chats(sample_conn))
    name = chats[0].safe_name
    assert name.startswith("chat1_")
    # Should not contain unsafe chars
    for ch in r'/\:*?"<>|':
        assert ch not in name


def test_timestamps_are_utc(sample_conn):
    messages = list(iter_messages(sample_conn, chat_id=1))
    for msg in messages:
        assert msg.date.tzinfo is not None
        assert msg.date.year == 2024
