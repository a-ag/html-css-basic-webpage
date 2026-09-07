"""
All SQL queries for iMessage Backup.

All public functions are generators that yield model instances one at a time
to support streaming of large conversations without loading everything into RAM.

Timestamps: iMessage uses macOS epoch (seconds since 2001-01-01 UTC).
Some newer versions use nanoseconds. We detect and handle both.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .attributedbody import decode_attributed_body
from .models import Attachment, Chat, Handle, Message, Tapback

log = logging.getLogger(__name__)

# macOS epoch offset from Unix epoch (seconds)
_MACOS_EPOCH_OFFSET = 978307200

# macOS 10.13+ stores message dates in NANOSECONDS since 2001-01-01; older
# databases use SECONDS. The two ranges are far apart, so a single threshold
# separates them unambiguously: 1e11 seconds since 2001 is the year 5138,
# while any nanosecond value after 2004 already exceeds 1e17.
_NANOSECOND_THRESHOLD = 100_000_000_000  # 1e11
_NANOSECONDS_PER_SECOND = 1_000_000_000

# Cache of the detected date scale, keyed by id(connection).
#
# sqlite3.Connection supports neither weak references nor attribute assignment,
# so the connection itself is stored alongside the value. That strong reference
# is load-bearing: without it a closed connection could be collected and a new
# one allocated at the same address, silently inheriting the wrong scale. The
# cache is bounded because a stale entry pins a connection object.
_DATE_SCALE_CACHE: dict[int, tuple[sqlite3.Connection, int]] = {}
_DATE_SCALE_CACHE_MAX = 8

_SQL_MAX_DATE = "SELECT MAX(date) FROM message"


def detect_date_scale(conn: sqlite3.Connection) -> int:
    """
    Return the divisor that converts this database's `date` values to seconds.

    Returns 1_000_000_000 for nanosecond databases (macOS 10.13+) and 1 for
    legacy second-based databases. Detected once per connection and cached,
    because comparison values used in WHERE clauses must be built in the same
    unit the column actually stores.
    """
    key = id(conn)
    cached = _DATE_SCALE_CACHE.get(key)
    if cached is not None and cached[0] is conn:
        return cached[1]

    scale = _NANOSECONDS_PER_SECOND  # safe default for modern databases
    try:
        row = conn.execute(_SQL_MAX_DATE).fetchone()
        max_date = row[0] if row and row[0] is not None else 0
        scale = _NANOSECONDS_PER_SECOND if max_date > _NANOSECOND_THRESHOLD else 1
        log.debug("Detected date scale: %d (max date value %s)", scale, max_date)
    except sqlite3.Error as exc:
        log.warning("Could not detect date scale (%s); assuming nanoseconds", exc)

    if len(_DATE_SCALE_CACHE) >= _DATE_SCALE_CACHE_MAX:
        _DATE_SCALE_CACHE.clear()
    _DATE_SCALE_CACHE[key] = (conn, scale)
    return scale


def _to_datetime(macos_ts: Optional[int], scale: int = _NANOSECONDS_PER_SECOND) -> datetime:
    """Convert a macOS `date` column value to a UTC datetime."""
    if macos_ts is None or macos_ts == 0:
        return datetime(2001, 1, 1, tzinfo=timezone.utc)

    # Guard against a mis-detected scale on a per-value basis.
    if scale == 1 and macos_ts > _NANOSECOND_THRESHOLD:
        scale = _NANOSECONDS_PER_SECOND

    seconds = macos_ts // scale if scale > 1 else macos_ts
    unix_ts = seconds + _MACOS_EPOCH_OFFSET
    try:
        return datetime.fromtimestamp(unix_ts, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        log.warning("Out-of-range message date value: %s (scale %d)", macos_ts, scale)
        return datetime(2001, 1, 1, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# SQL constants
# ---------------------------------------------------------------------------

_SQL_ALL_HANDLES = """
    SELECT ROWID, id, COALESCE(country, '') AS country
    FROM handle
"""

_SQL_CHATS = """
    SELECT
        c.ROWID,
        c.guid,
        c.chat_identifier,
        COALESCE(c.display_name, '') AS display_name,
        COALESCE(c.service, 'iMessage') AS service
    FROM chat c
    {where}
    ORDER BY c.ROWID
"""

_SQL_CHAT_HANDLE_IDS = """
    SELECT handle_id FROM chat_handle_join WHERE chat_id = ?
"""

_SQL_MESSAGE_COUNT = """
    SELECT COUNT(*)
    FROM message m
    JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
    WHERE cmj.chat_id = ?
    {date_filter}
"""

_SQL_MESSAGES = """
    SELECT
        m.ROWID,
        m.guid,
        m.text,
        m.attributedBody,
        m.handle_id,
        m.date,
        COALESCE(m.is_from_me, 0) AS is_from_me,
        COALESCE(m.service, 'iMessage') AS service,
        m.thread_originator_guid,
        m.associated_message_guid,
        COALESCE(m.associated_message_type, 0) AS associated_message_type
    FROM message m
    JOIN chat_message_join cmj ON cmj.message_id = m.ROWID
    WHERE cmj.chat_id = ?
    {date_filter}
    ORDER BY m.date ASC, m.ROWID ASC
"""

_SQL_ATTACHMENTS_FOR_MESSAGE = """
    SELECT
        a.ROWID,
        a.guid,
        a.filename,
        COALESCE(a.mime_type, '') AS mime_type,
        COALESCE(a.total_bytes, 0) AS total_bytes,
        COALESCE(a.is_outgoing, 0) AS is_outgoing
    FROM attachment a
    JOIN message_attachment_join maj ON maj.attachment_id = a.ROWID
    WHERE maj.message_id = ?
"""

_SQL_ALL_ATTACHMENTS = """
    SELECT
        a.ROWID,
        a.guid,
        a.filename,
        COALESCE(a.mime_type, '') AS mime_type,
        COALESCE(a.total_bytes, 0) AS total_bytes,
        COALESCE(a.is_outgoing, 0) AS is_outgoing
    FROM attachment a
"""


# ---------------------------------------------------------------------------
# Public query functions
# ---------------------------------------------------------------------------

def load_all_handles(conn: sqlite3.Connection) -> dict[int, Handle]:
    """Return all handles keyed by ROWID."""
    handles: dict[int, Handle] = {}
    for row in conn.execute(_SQL_ALL_HANDLES):
        handles[row["ROWID"]] = Handle(
            rowid=row["ROWID"],
            identifier=row["id"] or "",
            country=row["country"],
        )
    return handles


def iter_chats(
    conn: sqlite3.Connection,
    chat_ids: Optional[list] = None,
) -> Iterator[Chat]:
    """Yield Chat objects, optionally filtered by a list of chat ROWIDs."""
    if chat_ids:
        placeholders = ",".join("?" * len(chat_ids))
        where = f"WHERE c.ROWID IN ({placeholders})"
        params = chat_ids
    else:
        where = ""
        params = []

    sql = _SQL_CHATS.format(where=where)
    cursor = conn.execute(sql, params)
    cursor.arraysize = 50

    for row in cursor:
        chat = Chat(
            rowid=row["ROWID"],
            guid=row["guid"],
            chat_identifier=row["chat_identifier"],
            display_name=row["display_name"] or None,
            service=row["service"],
        )
        # Load participant handle IDs
        for h_row in conn.execute(_SQL_CHAT_HANDLE_IDS, (chat.rowid,)):
            chat.handle_ids.append(h_row[0])
        yield chat


def count_messages_for_chat(
    conn: sqlite3.Connection,
    chat_id: int,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
) -> int:
    """Return the total message count for a chat within the optional date range."""
    scale = detect_date_scale(conn)
    date_filter, params = _build_date_filter(since, until, scale)
    sql = _SQL_MESSAGE_COUNT.format(date_filter=date_filter)
    row = conn.execute(sql, [chat_id] + params).fetchone()
    return row[0] if row else 0


def iter_messages(
    conn: sqlite3.Connection,
    chat_id: int,
    since: Optional[datetime] = None,
    until: Optional[datetime] = None,
) -> Iterator[Message]:
    """
    Yield Message objects for a chat in chronological order.

    Attachments are pre-joined per message. Tapbacks are NOT included here;
    they are yielded as regular Message objects (associated_message_type != 0)
    so the caller can aggregate them.
    """
    scale = detect_date_scale(conn)
    date_filter, params = _build_date_filter(since, until, scale)
    sql = _SQL_MESSAGES.format(date_filter=date_filter)

    cursor = conn.execute(sql, [chat_id] + params)
    cursor.arraysize = 100

    for row in cursor:
        text = row["text"]
        attributed_body = row["attributedBody"]

        # Prefer attributedBody (Ventura+) when text is empty/None
        if not text and attributed_body:
            try:
                text = decode_attributed_body(bytes(attributed_body))
            except Exception as exc:
                log.warning("Failed to decode attributedBody for message %s: %s", row["ROWID"], exc)
                text = None

        attachments = _load_attachments_for_message(conn, row["ROWID"])

        yield Message(
            rowid=row["ROWID"],
            guid=row["guid"] or "",
            text=text,
            date=_to_datetime(row["date"], scale),
            is_from_me=bool(row["is_from_me"]),
            handle_id=row["handle_id"],
            service=row["service"],
            thread_originator_guid=row["thread_originator_guid"],
            associated_message_guid=row["associated_message_guid"],
            associated_message_type=int(row["associated_message_type"]),
            attachments=attachments,
        )


def iter_all_attachments(conn: sqlite3.Connection) -> Iterator[Attachment]:
    """Yield every attachment record in the database."""
    cursor = conn.execute(_SQL_ALL_ATTACHMENTS)
    cursor.arraysize = 200
    for row in cursor:
        yield _make_attachment(row)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_date_filter(
    since: Optional[datetime],
    until: Optional[datetime],
    scale: int = _NANOSECONDS_PER_SECOND,
) -> tuple[str, list]:
    """
    Build a SQL date filter clause and parameter list.

    `scale` must match the unit the `date` column actually stores (see
    detect_date_scale). Comparing a seconds value against a nanoseconds
    column silently matches zero rows, so this is not optional.
    """
    clauses = []
    params = []
    if since:
        macos_ts = (int(since.timestamp()) - _MACOS_EPOCH_OFFSET) * scale
        clauses.append("AND m.date >= ?")
        params.append(macos_ts)
    if until:
        macos_ts = (int(until.timestamp()) - _MACOS_EPOCH_OFFSET) * scale
        clauses.append("AND m.date <= ?")
        params.append(macos_ts)
    return " ".join(clauses), params


def _load_attachments_for_message(
    conn: sqlite3.Connection, message_id: int
) -> list[Attachment]:
    attachments = []
    for row in conn.execute(_SQL_ATTACHMENTS_FOR_MESSAGE, (message_id,)):
        attachments.append(_make_attachment(row))
    return attachments


def _make_attachment(row: sqlite3.Row) -> Attachment:
    filename_str = row["filename"]
    filename: Optional[Path] = None
    if filename_str:
        try:
            filename = Path(filename_str).expanduser()
        except Exception:
            log.warning("Could not parse attachment filename: %s", filename_str)
    return Attachment(
        rowid=row["ROWID"],
        guid=row["guid"] or "",
        filename=filename,
        mime_type=row["mime_type"] or None,
        total_bytes=int(row["total_bytes"]),
        is_outgoing=bool(row["is_outgoing"]),
    )
