"""Shared pytest fixtures for iMessage Backup tests."""

import sqlite3
import tempfile
from pathlib import Path

import pytest


@pytest.fixture
def sample_db(tmp_path):
    """
    Create a minimal in-memory SQLite database that mimics chat.db structure.
    Returns the path to the temporary DB file.
    """
    db_path = tmp_path / "chat.db"
    conn = sqlite3.connect(str(db_path))
    _create_schema(conn)
    _insert_sample_data(conn)
    conn.commit()
    conn.close()
    return db_path


@pytest.fixture
def sample_conn(sample_db):
    """Return an open sqlite3.Connection to the sample DB (with Row factory)."""
    conn = sqlite3.connect(str(sample_db))
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture
def output_dir(tmp_path):
    """Return a temporary output directory."""
    out = tmp_path / "backup_output"
    out.mkdir()
    return out


def _create_schema(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS handle (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            id TEXT NOT NULL,
            country TEXT DEFAULT '',
            person_centric_id TEXT
        );

        CREATE TABLE IF NOT EXISTS chat (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            guid TEXT NOT NULL,
            chat_identifier TEXT NOT NULL,
            display_name TEXT,
            service TEXT DEFAULT 'iMessage'
        );

        CREATE TABLE IF NOT EXISTS message (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            guid TEXT NOT NULL UNIQUE,
            text TEXT,
            attributedBody BLOB,
            handle_id INTEGER,
            date INTEGER NOT NULL DEFAULT 0,
            is_from_me INTEGER DEFAULT 0,
            service TEXT DEFAULT 'iMessage',
            thread_originator_guid TEXT,
            associated_message_guid TEXT,
            associated_message_type INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS attachment (
            ROWID INTEGER PRIMARY KEY AUTOINCREMENT,
            guid TEXT NOT NULL,
            filename TEXT,
            mime_type TEXT,
            total_bytes INTEGER DEFAULT 0,
            is_outgoing INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS chat_message_join (
            chat_id INTEGER NOT NULL,
            message_id INTEGER NOT NULL,
            PRIMARY KEY (chat_id, message_id)
        );

        CREATE TABLE IF NOT EXISTS chat_handle_join (
            chat_id INTEGER NOT NULL,
            handle_id INTEGER NOT NULL,
            UNIQUE (chat_id, handle_id)
        );

        CREATE TABLE IF NOT EXISTS message_attachment_join (
            message_id INTEGER NOT NULL,
            attachment_id INTEGER NOT NULL,
            UNIQUE (message_id, attachment_id)
        );
    """)


# macOS epoch offset: Jan 1 2001 = Unix 978307200
_EPOCH = 978307200

# macOS 10.13+ (2017 onward) stores message dates in NANOSECONDS since 2001.
# The fixture uses that unit because it is what real users' databases contain;
# a seconds-based fixture would not exercise the code path they actually hit.
_NANOSECONDS_PER_SECOND = 1_000_000_000


def _mac_ts(year, month, day, hour=12, minute=0, nanoseconds=True):
    """Return a macOS `date` column value for the given date."""
    import datetime
    dt = datetime.datetime(year, month, day, hour, minute, tzinfo=datetime.timezone.utc)
    seconds = int(dt.timestamp()) - _EPOCH
    return seconds * _NANOSECONDS_PER_SECOND if nanoseconds else seconds


def _insert_sample_data(conn):
    # Handles
    conn.execute("INSERT INTO handle (ROWID, id, country) VALUES (1, '+14155550101', 'us')")
    conn.execute("INSERT INTO handle (ROWID, id, country) VALUES (2, '+14155550202', 'us')")
    conn.execute("INSERT INTO handle (ROWID, id, country) VALUES (3, 'alice@example.com', '')")

    # Chat 1: 1:1 iMessage with handle 1
    conn.execute("""
        INSERT INTO chat (ROWID, guid, chat_identifier, display_name, service)
        VALUES (1, 'iMessage;-;+14155550101', '+14155550101', NULL, 'iMessage')
    """)
    conn.execute("INSERT INTO chat_handle_join VALUES (1, 1)")

    # Chat 2: group chat with handles 1 and 2
    conn.execute("""
        INSERT INTO chat (ROWID, guid, chat_identifier, display_name, service)
        VALUES (2, 'iMessage;+;group-uuid-abc', 'chat-group-uuid-abc', 'Family Group', 'iMessage')
    """)
    conn.execute("INSERT INTO chat_handle_join VALUES (2, 1)")
    conn.execute("INSERT INTO chat_handle_join VALUES (2, 2)")

    # Messages for chat 1
    ts1 = _mac_ts(2024, 3, 15, 10, 0)
    ts2 = _mac_ts(2024, 3, 15, 10, 5)
    ts3 = _mac_ts(2024, 3, 15, 10, 10)

    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service)
        VALUES (1, 'msg-guid-001', 'Hello there!', NULL, ?, 1, 'iMessage')
    """, (ts1,))
    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service)
        VALUES (2, 'msg-guid-002', 'Hey! How are you?', 1, ?, 0, 'iMessage')
    """, (ts2,))
    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service)
        VALUES (3, 'msg-guid-003', NULL, 1, ?, 0, 'iMessage')
    """, (ts3,))  # iCloud placeholder

    conn.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 2)")
    conn.execute("INSERT INTO chat_message_join VALUES (1, 3)")

    # Tapback on message 1
    ts_tb = _mac_ts(2024, 3, 15, 10, 2)
    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service,
                             associated_message_guid, associated_message_type)
        VALUES (4, 'msg-guid-tb001', '', 1, ?, 0, 'iMessage', 'msg-guid-001', 2000)
    """, (ts_tb,))
    conn.execute("INSERT INTO chat_message_join VALUES (1, 4)")

    # Messages for chat 2 (group)
    ts4 = _mac_ts(2024, 4, 1, 9, 0)
    ts5 = _mac_ts(2024, 4, 1, 9, 5)
    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service)
        VALUES (5, 'msg-guid-grp-001', 'Good morning everyone!', NULL, ?, 1, 'iMessage')
    """, (ts4,))
    conn.execute("""
        INSERT INTO message (ROWID, guid, text, handle_id, date, is_from_me, service)
        VALUES (6, 'msg-guid-grp-002', 'Morning!', 2, ?, 0, 'iMessage')
    """, (ts5,))
    conn.execute("INSERT INTO chat_message_join VALUES (2, 5)")
    conn.execute("INSERT INTO chat_message_join VALUES (2, 6)")

    # Attachment for message 2
    conn.execute("""
        INSERT INTO attachment (ROWID, guid, filename, mime_type, total_bytes, is_outgoing)
        VALUES (1, 'att-guid-001', '~/Library/Messages/Attachments/ab/01/photo.jpg', 'image/jpeg', 204800, 0)
    """)
    conn.execute("INSERT INTO message_attachment_join VALUES (2, 1)")
