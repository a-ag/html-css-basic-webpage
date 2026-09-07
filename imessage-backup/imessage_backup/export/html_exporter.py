"""
HTML exporter for iMessage Backup.

Renders one html/<safe_name>.html per conversation using Jinja2 templates,
plus a top-level index.html listing all conversations.

Uses Jinja2's stream() API to avoid buffering entire conversations in memory.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from ..db.models import (
    REACTION_EMOJI,
    REACTION_LABELS,
    Chat,
    Handle,
    Message,
    Tapback,
)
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

        self._templates_dir = templates_dir
        # Conversations whose HTML could not be written. Surfaced by the CLI so
        # a template fault cannot masquerade as a successful export.
        self.render_failures = 0

        if _JINJA2_AVAILABLE:
            self._env = _make_jinja_env(templates_dir)
            self._copy_assets()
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

        rendered = False
        if _JINJA2_AVAILABLE and self._env and self._current_path:
            rendered = self._render_conversation(chat, display_name)
        if not rendered:
            self.render_failures += 1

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
            html_path=self._current_path if rendered else None,
        )

        # Clear buffer
        self._messages = []
        return summary

    def _copy_assets(self) -> None:
        """
        Copy templates/assets/ into <output_dir>/assets/.

        The pages link to assets/style.css and assets/script.js. Without this
        the export renders as unstyled HTML and, because images are lazy-loaded
        via data-src by script.js, no attachment images would appear at all.
        """
        src_assets = self._templates_dir / "assets"
        if not src_assets.is_dir():
            log.warning("Template assets directory not found: %s", src_assets)
            return

        dest_assets = self._output_dir / "assets"
        dest_assets.mkdir(parents=True, exist_ok=True)
        for item in src_assets.iterdir():
            if item.is_file():
                try:
                    shutil.copy2(item, dest_assets / item.name)
                except OSError as exc:
                    log.warning("Could not copy asset %s: %s", item.name, exc)
        log.debug("Copied HTML assets → %s", dest_assets)

    def _asset_href(self, dest_path: Optional[Path]) -> str:
        """
        Build the href for an attachment as seen from a conversation page.

        Conversation pages live in <output_dir>/html/ while attachments live in
        <output_dir>/attachments/, so the link must climb one level. Returning a
        path relative to output_dir instead would resolve to
        <output_dir>/html/attachments/... and every attachment would 404.
        """
        if dest_path is None:
            return ""
        try:
            rel = dest_path.relative_to(self._output_dir)
        except ValueError:
            return dest_path.as_uri()
        return "../" + rel.as_posix()

    def _render_conversation(self, chat: Chat, display_name: str) -> bool:
        """
        Render the conversation HTML file. Returns True on success.

        A template problem affects every conversation identically, so failures
        are counted and reported by the caller rather than only logged — an
        export that produced no HTML must not be announced as a success.
        """
        try:
            template = self._env.get_template("conversation.html.j2")
        except jinja2.TemplateNotFound:
            log.error("conversation.html.j2 template not found — cannot render HTML")
            return False
        except jinja2.TemplateSyntaxError as exc:
            log.error(
                "conversation.html.j2 has a syntax error at line %s: %s",
                exc.lineno, exc.message,
            )
            return False

        # Build tapback index: target message guid → reacting messages.
        # iMessage prefixes the target guid with a part specifier for
        # multi-part messages (e.g. "p:0/<guid>"), so normalise before indexing.
        # Reacting rows are Message records; convert them to Tapback objects,
        # which is what both the template and the JSON serializer expect. Passing
        # the raw Message through would leave `reaction_type` undefined and the
        # reaction would silently vanish from the rendered page.
        tapback_index: dict[str, list] = {}
        for msg in self._messages:
            if msg.is_tapback and msg.associated_message_guid:
                key = msg.associated_message_guid.rsplit("/", 1)[-1]
                tapback_index.setdefault(key, []).append(
                    Tapback(
                        message_guid=msg.guid,
                        associated_message_guid=msg.associated_message_guid,
                        reaction_type=msg.associated_message_type,
                        sender_handle_id=msg.handle_id,
                        date=msg.date,
                        is_from_me=msg.is_from_me,
                    )
                )

        # Attach tapbacks to their targets and drop them from the main flow.
        # Filtering here rather than in the template keeps the template free of
        # loop-control tags, which Jinja only supports via an optional extension.
        renderable = []
        for msg in self._messages:
            if msg.is_tapback:
                continue
            if msg.guid in tapback_index:
                msg.tapbacks = tapback_index[msg.guid]
            renderable.append(msg)

        context = {
            "chat": chat,
            "handles": self._current_handles,
            "contact_names": self._current_contact_names,
            "messages": renderable,
            "icloud_placeholder_count": self._placeholder_count,
            "export_date": datetime.now(timezone.utc).strftime("%B %-d, %Y"),
            "asset_href": self._asset_href,
            "reaction_emoji": REACTION_EMOJI,
            "reaction_labels": REACTION_LABELS,
        }

        try:
            with open(self._current_path, "w", encoding="utf-8") as f:
                template.stream(context).dump(f)
            log.debug("Rendered HTML for chat %d → %s", chat.rowid, self._current_path)
            return True
        except Exception as exc:
            log.error("Failed to render HTML for chat %d: %s", chat.rowid, exc)
            return False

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
