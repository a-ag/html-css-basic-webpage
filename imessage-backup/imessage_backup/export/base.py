"""Abstract base class and shared types for iMessage exporters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from ..db.models import Chat, Handle, Message


@dataclass
class ConversationSummary:
    """Summary of a single exported conversation, used for manifest + index page."""
    chat_id: int
    chat_guid: str
    chat_identifier: str
    display_name: str
    service: str
    is_group: bool
    message_count_written: int
    icloud_placeholder_count: int
    attachment_count: int
    json_path: Optional[Path] = None
    html_path: Optional[Path] = None

    @property
    def html_filename(self) -> Optional[str]:
        return self.html_path.name if self.html_path else None

    @property
    def avatar_letter(self) -> str:
        """First letter of display name for the avatar circle."""
        if self.is_group:
            return "G"
        return (self.display_name or "?")[0].upper()


class Exporter(ABC):
    """
    Abstract exporter interface.

    The main export loop calls:
        exporter.begin_conversation(chat, handles, contact_names)
        for message in messages:
            exporter.write_message(message)
        summary = exporter.end_conversation()
        ...
        exporter.finalize(all_summaries)
    """

    @abstractmethod
    def begin_conversation(
        self,
        chat: Chat,
        handles: dict[int, Handle],
        contact_names: dict[int, Optional[str]],
    ) -> None: ...

    @abstractmethod
    def write_message(self, message: Message) -> None: ...

    @abstractmethod
    def end_conversation(self) -> ConversationSummary: ...

    @abstractmethod
    def finalize(self, summaries: list[ConversationSummary]) -> None: ...

    def is_already_exported(self, chat: Chat) -> bool:
        """Return True if this chat was already exported (for --resume)."""
        return False
