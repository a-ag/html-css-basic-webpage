"""Pure dataclass models for iMessage data. No business logic."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class Handle:
    rowid: int
    identifier: str  # phone number or email, raw from DB
    country: str


@dataclass
class Tapback:
    message_guid: str
    associated_message_guid: str
    reaction_type: int  # 2000-2005=add, 3000-3005=remove
    sender_handle_id: Optional[int]
    date: datetime
    is_from_me: bool


# Reaction type labels
REACTION_LABELS = {
    2000: "loved",
    2001: "liked",
    2002: "disliked",
    2003: "laughed at",
    2004: "emphasized",
    2005: "questioned",
    3000: "removed love from",
    3001: "removed like from",
    3002: "removed dislike from",
    3003: "removed laugh from",
    3004: "removed emphasis from",
    3005: "removed question from",
}

REACTION_EMOJI = {
    2000: "❤️",
    2001: "👍",
    2002: "👎",
    2003: "😂",
    2004: "‼️",
    2005: "❓",
}


@dataclass
class Attachment:
    rowid: int
    guid: str
    filename: Optional[Path]  # expanded path, or None if missing
    mime_type: Optional[str]
    total_bytes: int
    is_outgoing: bool
    # Filled in by AttachmentCopier after export
    dest_path: Optional[Path] = None
    sha256: Optional[str] = None
    originally_missing: bool = False  # True if source file didn't exist at export time


@dataclass
class Message:
    rowid: int
    guid: str
    text: Optional[str]  # None for iCloud placeholders or tapbacks
    date: datetime
    is_from_me: bool
    handle_id: Optional[int]  # None when is_from_me=True in 1:1 chats
    service: str  # "iMessage" or "SMS"
    thread_originator_guid: Optional[str]
    associated_message_guid: Optional[str]
    associated_message_type: int  # 0=normal message, non-zero=tapback
    attachments: list[Attachment] = field(default_factory=list)
    tapbacks: list[Tapback] = field(default_factory=list)  # reactions ON this message

    @property
    def is_tapback(self) -> bool:
        return self.associated_message_type != 0

    @property
    def is_icloud_placeholder(self) -> bool:
        return self.text is None and not self.attachments and not self.is_tapback

    @property
    def is_thread_reply(self) -> bool:
        return self.thread_originator_guid is not None


@dataclass
class Chat:
    rowid: int
    guid: str
    chat_identifier: str  # phone/email for 1:1, group UUID for group
    display_name: Optional[str]  # set for named group chats
    service: str
    handle_ids: list[int] = field(default_factory=list)
    message_count: int = 0  # populated by count_messages_for_chat()

    @property
    def is_group(self) -> bool:
        return len(self.handle_ids) > 1

    @property
    def safe_name(self) -> str:
        """Filesystem-safe identifier for use in file names."""
        name = self.display_name or self.chat_identifier
        # Replace chars that are unsafe in filenames
        for ch in r'/\:*?"<>|':
            name = name.replace(ch, "_")
        return f"chat{self.rowid}_{name[:50]}"
