"""Configuration dataclass and path resolution for iMessage Backup."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .exceptions import DatabaseNotFoundError, FullDiskAccessError

_DEFAULT_DB = Path.home() / "Library" / "Messages" / "chat.db"
_DEFAULT_ATTACHMENTS = Path.home() / "Library" / "Messages" / "Attachments"
_DEFAULT_CONTACTS_DB = (
    Path.home()
    / "Library"
    / "Application Support"
    / "AddressBook"
    / "AddressBook-v22.abcddb"
)


@dataclass(frozen=True)
class Config:
    source_db: Path
    source_attachments: Path
    contacts_db: Optional[Path]
    output_dir: Path
    resume: bool
    skip_attachments: bool
    html_only: bool
    json_only: bool
    chat_ids: Optional[list]  # None = all chats
    since: Optional[datetime]
    until: Optional[datetime]
    no_verify: bool
    verify_only: bool


def resolve_config(args: argparse.Namespace) -> Config:
    """Resolve and validate all paths from parsed CLI arguments."""
    source_db = Path(args.db).expanduser().resolve() if args.db else _DEFAULT_DB
    source_attachments = (
        Path(args.attachments).expanduser().resolve()
        if args.attachments
        else _DEFAULT_ATTACHMENTS
    )
    contacts_db_path = (
        Path(args.contacts).expanduser().resolve() if args.contacts else _DEFAULT_CONTACTS_DB
    )
    contacts_db: Optional[Path] = contacts_db_path if contacts_db_path.exists() else None

    output_dir = Path(args.output_dir).expanduser().resolve()

    # Validate DB exists and is readable
    if not source_db.exists():
        if "Library/Messages" in str(source_db):
            raise FullDiskAccessError(
                f"Cannot find {source_db}. "
                "Grant Full Disk Access to Terminal in: "
                "System Settings → Privacy & Security → Full Disk Access"
            )
        raise DatabaseNotFoundError(f"chat.db not found at: {source_db}")

    # Parse dates
    since: Optional[datetime] = None
    until: Optional[datetime] = None
    if args.since:
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if args.until:
        # --until is a date, and users mean "through the end of that day".
        # Parsing to midnight would silently drop every message sent that day.
        until = datetime.strptime(args.until, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, microsecond=999999, tzinfo=timezone.utc
        )

    chat_ids = list(args.chat_id) if args.chat_id else None

    return Config(
        source_db=source_db,
        source_attachments=source_attachments,
        contacts_db=contacts_db,
        output_dir=output_dir,
        resume=args.resume,
        skip_attachments=args.skip_attachments,
        html_only=args.html_only,
        json_only=args.json_only,
        chat_ids=chat_ids,
        since=since,
        until=until,
        no_verify=args.no_verify,
        verify_only=args.verify_only,
    )
