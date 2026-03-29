"""
HTML exporter for iMessage Backup.

Renders one html/<safe_name>.html per conversation using Jinja2 templates,
plus a top-level index.html listing all conversations.

Uses Jinja2's stream() API to avoid buffering entire conversations in memory.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..db.models import Chat, Handle, Message, REACTION_EMOJI, REACTION_LABELS
from .base import ConversationSummary, Exporter

log = logging.getLogger(__name__)

try:
    import jinja2
    _JINJA2_AVAILABLE = True
except ImportError:
    _JINJA2_AVAILABLE = False
    log.warning("jinja2 not installed — HTML export disabled. Run: pip install jinja2")


def _make_jinja_env(templates_dir: Path) -> "jinja2.Environment":
    loader = jinja2.FileSystemLoader(str(templates_dir))
    env = jinja2.Environment(
        loader=loader,
        autoescape=jinja2.select_autoescape(["html"]),
        keep_trailing_newline=True,
    )
    return env


class HTMLExporter(Exporter):
    """
    Renders conversations as iMessage-style HTML using Jinja2 templates.

    Because Jinja2's streaming API requires the full message list at render
    time, we buffer messages per conversation (acceptable since HTML rendering
    is inherently per-page). For very large conversations this uses more RAM,
    but avoids requiring a two-pass approach.
    """

    def __init__(
        self,
        output_dir: Path,
        templates_dir: Path,
        resume: bool = False,
    ) -> None:
        self._output_dir = output_dir
        self._resume = resume
        self._html_dir = output_dir / "html"
        self._html_dir.mkdir(parents=True, exist_ok=True)

        if _JINJA2_AVAILABLE:
            self._env = _make_jinja_env(templates_dir)
        else:
            self._env = None

        # Current conversation state
        self._current_chat: Optional[Chat] = None
        self._current_handles: dict[int, Handle] = {}
        self._current_contact_names: dict[int, Optional[str]] = {}
        self._messages: list[Message] = []
        self._placeholder_count = 0
        self._attachment_count = 0
        self._current_path: Optional[Path] = None

    def is_already_exported(self, chat: Chat) -> bool:
        if not self._resume:
            return False
        path = self._html_dir / f"{chat.safe_name}.html"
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
        self._messages = []
        self._placeholder_count = 0
        self._attachment_count = 0
        self._current_path = self._html_dir / f"{chat.safe_name}.html"

    def write_message(self, message: Message) -> None:
        if message.is_icloud_placeholder:
            self._placeholder_count += 1
        self._attachment_count += len(message.attachments)
        self._messages.append(message)

    def end_conversation(self) -> ConversationSummary:
        chat = self._current_chat
        display_name = (
            chat.display_name
            or self._current_contact_names.get(chat.handle_ids[0] if chat.handle_ids else -1)
            or chat.chat_identifier
        )

        if _JINJA2_AVAILABLE and self._env and self._current_path:
            self._render_conversation(chat, display_name)

        summary = ConversationSummary(
            chat_id=chat.rowid,
            chat_guid=chat.guid,
            chat_identifier=chat.chat_identifier,
            display_name=display_name,
            service=chat.service,
            is_group=chat.is_group,
            message_count_written=len(self._messages),
            icloud_placeholder_count=self._placeholder_count,
            attachment_count=self._attachment_count,
            html_path=self._current_path,
        )

        # Clear buffer
        self._messages = []
        return summary

    def _render_conversation(self, chat: Chat, display_name: str) -> None:
        """Render the conversation HTML file using Jinja2."""
        try:
            template = self._env.get_template("conversation.html.j2")
        except jinja2.TemplateNotFound:
            log.warning("conversation.html.j2 template not found — skipping HTML render")
            return

        # Build tapback index: message_guid → list[Tapback]
        # We pass this alongside messages so the template can look up reactions
        tapback_index: dict[str, list] = {}
        for msg in self._messages:
            if msg.is_tapback and msg.associated_message_guid:
                key = msg.associated_message_guid
                tapback_index.setdefault(key, []).append(msg)

        # Attach tapbacks to their target messages
        for msg in self._messages:
            if msg.guid in tapback_index:
                msg.tapbacks = tapback_index[msg.guid]

        context = {
            "chat": chat,
            "handles": self._current_handles,
            "contact_names": self._current_contact_names,
            "messages": self._messages,
            "icloud_placeholder_count": self._placeholder_count,
            "export_date": datetime.now(timezone.utc).strftime("%B %-d, %Y"),
            "output_dir": self._output_dir,
            "reaction_emoji": REACTION_EMOJI,
            "reaction_labels": REACTION_LABELS,
        }

        try:
            with open(self._current_path, "w", encoding="utf-8") as f:
                stream = template.stream(context)
                stream.dump(f)
            log.debug("Rendered HTML for chat %d → %s", chat.rowid, self._current_path)
        except Exception as exc:
            log.error("Failed to render HTML for chat %d: %s", chat.rowid, exc)

    def finalize(self, summaries: list[ConversationSummary]) -> None:
        """Render the index.html listing all conversations."""
        if not _JINJA2_AVAILABLE or not self._env:
            return

        try:
            template = self._env.get_template("index.html.j2")
        except jinja2.TemplateNotFound:
            log.warning("index.html.j2 template not found — skipping index render")
            return

        total_messages = sum(s.message_count_written for s in summaries)
        context = {
            "summaries": summaries,
            "total_messages": total_messages,
            "export_date": datetime.now(timezone.utc).strftime("%B %-d, %Y"),
            "source_db": "~/Library/Messages/chat.db",
            "consistency_passed": None,
        }

        index_path = self._output_dir / "index.html"
        try:
            with open(index_path, "w", encoding="utf-8") as f:
                template.stream(context).dump(f)
            log.debug("Rendered index.html → %s", index_path)
        except Exception as exc:
            log.error("Failed to render index.html: %s", exc)
