"""
JSON exporter for iMessage Backup.

Writes one json/<safe_name>.json per conversation, streaming messages
one at a time without buffering the full conversation in memory.

Output format per conversation:
{
  "chat": { ...chat metadata... },
  "participants": [ ...handle info... ],
  "messages": [ ...message objects... ]
}

Messages are written as a JSON array, incrementally (open bracket,
write each item, close bracket) to handle arbitrarily large conversations.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..db.models import Attachment, Chat, Handle, Message, REACTION_LABELS, REACTION_EMOJI, Tapback
from .base import ConversationSummary, Exporter

log = logging.getLogger(__name__)


def _attachment_to_dict(att: Attachment) -> dict:
    return {
        "rowid": att.rowid,
        "guid": att.guid,
        "filename": str(att.filename) if att.filename else None,
        "dest_path": str(att.dest_path) if att.dest_path else None,
        "sha256": att.sha256,
        "mime_type": att.mime_type,
        "total_bytes": att.total_bytes,
        "is_outgoing": att.is_outgoing,
        "originally_missing": att.originally_missing,
    }


def _tapback_to_dict(tb: Tapback) -> dict:
    return {
        "reaction_type": tb.reaction_type,
        "label": REACTION_LABELS.get(tb.reaction_type, "unknown"),
        "emoji": REACTION_EMOJI.get(tb.reaction_type),
        "sender_handle_id": tb.sender_handle_id,
        "is_from_me": tb.is_from_me,
        "date": tb.date.isoformat(),
    }


def _message_to_dict(msg: Message) -> dict:
    return {
        "rowid": msg.rowid,
        "guid": msg.guid,
        "text": msg.text,
        "date": msg.date.isoformat(),
        "is_from_me": msg.is_from_me,
        "handle_id": msg.handle_id,
        "service": msg.service,
        "is_tapback": msg.is_tapback,
        "is_icloud_placeholder": msg.is_icloud_placeholder,
        "is_thread_reply": msg.is_thread_reply,
        "thread_originator_guid": msg.thread_originator_guid,
        "associated_message_guid": msg.associated_message_guid,
        "associated_message_type": msg.associated_message_type,
        "attachments": [_attachment_to_dict(a) for a in msg.attachments],
        "tapbacks": [_tapback_to_dict(t) for t in msg.tapbacks],
    }


class JSONExporter(Exporter):
    """Streams one JSON file per conversation to <output_dir>/json/."""

    def __init__(self, output_dir: Path, resume: bool = False) -> None:
        self._output_dir = output_dir
        self._resume = resume
        self._json_dir = output_dir / "json"
        self._json_dir.mkdir(parents=True, exist_ok=True)

        # State for current conversation
        self._current_chat: Optional[Chat] = None
        self._current_handles: dict[int, Handle] = {}
        self._current_contact_names: dict[int, Optional[str]] = {}
        self._current_file = None
        self._message_count = 0
        self._placeholder_count = 0
        self._attachment_count = 0
        self._first_message = True
        self._current_path: Optional[Path] = None

    def is_already_exported(self, chat: Chat) -> bool:
        if not self._resume:
            return False
        path = self._json_dir / f"{chat.safe_name}.json"
        return path.exists()

    def begin_conversation(
        self,
        chat: Chat,
        handles: dict[int, Handle],
        contact_names: dict[int, Optional[str]],
    ) -> None:
        self._current_chat = chat
        self._current_handles = handles
        self._current_contact_names = contact_names
        self._message_count = 0
        self._placeholder_count = 0
        self._attachment_count = 0
        self._first_message = True

        path = self._json_dir / f"{chat.safe_name}.json"
        self._current_path = path
        self._current_file = open(path, "w", encoding="utf-8")

        # Write chat header
        participants = []
        for hid in chat.handle_ids:
            h = handles.get(hid)
            if h:
                participants.append({
                    "handle_id": hid,
                    "identifier": h.identifier,
                    "display_name": contact_names.get(hid),
                })

        header = {
            "chat": {
                "rowid": chat.rowid,
                "guid": chat.guid,
                "chat_identifier": chat.chat_identifier,
                "display_name": chat.display_name,
                "service": chat.service,
                "is_group": chat.is_group,
            },
            "participants": participants,
        }
        # Write header portion then open messages array
        # We'll write the whole file as one JSON object, messages as a streaming array
        header_str = json.dumps(header, ensure_ascii=False)
        # Remove trailing } and add messages key
        self._current_file.write(header_str[:-1])
        self._current_file.write(', "messages": [\n')
        log.debug("Opened JSON for chat %d: %s", chat.rowid, path)

    def write_message(self, message: Message) -> None:
        if self._current_file is None:
            return

        if message.is_icloud_placeholder:
            self._placeholder_count += 1
        self._attachment_count += len(message.attachments)
        self._message_count += 1

        msg_json = json.dumps(_message_to_dict(message), ensure_ascii=False)

        if not self._first_message:
            self._current_file.write(",\n")
        self._current_file.write(msg_json)
        self._first_message = False

    def end_conversation(self) -> ConversationSummary:
        if self._current_file:
            self._current_file.write("\n]}\n")
            self._current_file.close()
            self._current_file = None
            log.debug(
                "Closed JSON for chat %d (%d messages)",
                self._current_chat.rowid,
                self._message_count,
            )

        chat = self._current_chat
        display_name = (
            chat.display_name
            or self._current_contact_names.get(chat.handle_ids[0] if chat.handle_ids else -1)
            or chat.chat_identifier
        )

        return ConversationSummary(
            chat_id=chat.rowid,
            chat_guid=chat.guid,
            chat_identifier=chat.chat_identifier,
            display_name=display_name,
            service=chat.service,
            is_group=chat.is_group,
            message_count_written=self._message_count,
            icloud_placeholder_count=self._placeholder_count,
            attachment_count=self._attachment_count,
            json_path=self._current_path,
        )

    def finalize(self, summaries: list[ConversationSummary]) -> None:
        log.debug("JSONExporter finalized with %d conversations.", len(summaries))
