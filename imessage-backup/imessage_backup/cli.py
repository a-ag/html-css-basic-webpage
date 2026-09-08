"""
iMessage Backup — Command-line entry point.

Orchestrates the full export pipeline:
1. Parse args → resolve Config
2. Open snapshot connection to chat.db
3. Load handles and contacts
4. For each chat: export JSON + HTML, copy attachments, update manifest
5. Run consistency check
6. Write final manifest.json + consistency_report.json
7. Exit with appropriate code
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

from .config import resolve_config
from .consistency.checker import ConsistencyChecker
from .consistency.manifest import ManifestWriter, _sha256_file
from .contacts.resolver import ContactResolver
from .db.connection import SnapshotConnection
from .db.queries import count_messages_for_chat, iter_chats, iter_messages, load_all_handles
from .exceptions import IMessageBackupError, OutputDirectoryNotEmptyError
from .export.attachment_copier import AttachmentCopier
from .export.base import ConversationSummary
from .export.html_exporter import HTMLExporter
from .export.json_exporter import JSONExporter
from .progress import (
    make_progress,
    print_consistency_report,
    print_error,
    print_info,
    print_success,
    print_warning,
    setup_logging,
)

log = logging.getLogger(__name__)

_TEMPLATES_DIR = Path(__file__).parent.parent / "templates"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="imessage-backup",
        description=(
            "Export all iMessage conversations to JSON and HTML with "
            "attachment copying and SHA256 consistency verification."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Exit codes:
  0   Success — consistency check passed
  1   Fatal error (permissions, DB not found, etc.)
  2   Export succeeded but messages are missing (consistency check failed)
  3   Interrupted by user (KeyboardInterrupt)

Examples:
  imessage-backup ~/Desktop/iMessage-Backup
  imessage-backup --resume ~/Desktop/iMessage-Backup
  imessage-backup --since 2024-01-01 --json-only ~/Desktop/iMessage-Backup
  imessage-backup --verify-only ~/Desktop/iMessage-Backup
        """,
    )

    p.add_argument("output_dir", metavar="OUTPUT_DIR",
                   help="Destination directory for backup output. Created if absent.")

    src = p.add_argument_group("Source overrides")
    src.add_argument("--db", metavar="PATH",
                     help="Override default chat.db path (~/.../Messages/chat.db)")
    src.add_argument("--attachments", metavar="PATH",
                     help="Override default attachments directory")
    src.add_argument("--contacts", metavar="PATH",
                     help="Override default AddressBook database path")

    scope = p.add_argument_group("Scope")
    scope.add_argument("--chat-id", type=int, action="append", metavar="INT",
                       help="Export only this chat ID (repeatable)")
    scope.add_argument("--since", metavar="YYYY-MM-DD",
                       help="Only export messages on or after this date")
    scope.add_argument("--until", metavar="YYYY-MM-DD",
                       help="Only export messages on or before this date")

    fmt = p.add_argument_group("Format")
    fmt_ex = fmt.add_mutually_exclusive_group()
    fmt_ex.add_argument("--json-only", action="store_true", help="Skip HTML rendering")
    fmt_ex.add_argument("--html-only", action="store_true", help="Skip JSON export")
    fmt.add_argument("--skip-attachments", action="store_true",
                     help="Do not copy attachment files")

    ctl = p.add_argument_group("Execution")
    ctl.add_argument("--force", action="store_true",
                     help="Write into a non-empty output directory (may overwrite files)")
    ctl.add_argument("--resume", action="store_true",
                     help="Skip chats that already have output files")
    ctl.add_argument("--no-verify", action="store_true",
                     help="Skip post-export consistency check")
    ctl.add_argument("--verify-only", action="store_true",
                     help="Re-run consistency check on an existing OUTPUT_DIR and exit")

    out = p.add_argument_group("Output")
    out.add_argument("--log-file", metavar="PATH",
                     help="Write debug log here (default: OUTPUT_DIR/export.log)")
    out.add_argument("--quiet", action="store_true",
                     help="Suppress progress bars, only print errors")
    out.add_argument("--version", action="version", version="imessage-backup 1.0.0")

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    output_dir = Path(args.output_dir).expanduser().resolve()
    try:
        _guard_output_dir(output_dir, force=args.force)
    except IMessageBackupError as exc:
        print_error(str(exc))
        return exc.exit_code
    output_dir.mkdir(parents=True, exist_ok=True)

    log_file = Path(args.log_file) if args.log_file else output_dir / "export.log"
    setup_logging(log_file, quiet=args.quiet)

    try:
        return _run(args, output_dir)
    except KeyboardInterrupt:
        print_error("Interrupted by user.")
        return 3
    except IMessageBackupError as exc:
        print_error(str(exc))
        log.debug("IMessageBackupError", exc_info=True)
        return getattr(exc, "exit_code", 1)
    except Exception as exc:
        print_error(f"Unexpected error: {exc}")
        log.exception("Unexpected error")
        return 1


def _run(args, output_dir: Path) -> int:
    try:
        config = resolve_config(args)
    except IMessageBackupError as exc:
        print_error(str(exc))
        return 1

    if config.verify_only:
        return _verify_only(config, output_dir)

    print_info(f"Source DB:  {config.source_db}")
    print_info(f"Output dir: {output_dir}")
    if config.since or config.until:
        print_info(
            f"Date range: {config.since.date() if config.since else '(start)'} → "
            f"{config.until.date() if config.until else '(end)'}"
        )

    with SnapshotConnection(config.source_db) as conn:
        handles = load_all_handles(conn)
        contact_resolver = ContactResolver(config.contacts_db)
        contact_names_by_handle = {
            hid: contact_resolver.resolve(h.identifier)
            for hid, h in handles.items()
        }

        exporters = []
        if not config.html_only:
            exporters.append(JSONExporter(output_dir, resume=config.resume))
        if not config.json_only:
            exporters.append(HTMLExporter(output_dir, _TEMPLATES_DIR, resume=config.resume))

        copier = AttachmentCopier(output_dir, skip=config.skip_attachments)
        manifest_writer = ManifestWriter(output_dir, config.source_db)

        all_summaries = []
        chats = list(iter_chats(conn, config.chat_ids))

        if not chats:
            print_warning("No conversations found matching your filters.")
            return 0

        print_info(f"Found {len(chats)} conversation(s) to export.")

        if config.contacts_db is None:
            print_warning(
                "AddressBook not found — contacts will show as phone numbers/emails."
            )

        progress = make_progress()
        with progress:
            try:
                chat_task = progress.add_task("Conversations", total=len(chats))
            except Exception:
                chat_task = None

            for chat in chats:
                if config.resume and exporters and all(e.is_already_exported(chat) for e in exporters):
                    log.info("Skipping chat %d (resume, already exported)", chat.rowid)
                    try:
                        progress.advance(chat_task)
                    except Exception:
                        pass
                    continue

                chat.message_count = count_messages_for_chat(
                    conn, chat.rowid, since=config.since, until=config.until
                )

                display = _chat_display_name(chat, contact_names_by_handle)
                log.info("Exporting chat %d '%s' (%d messages)",
                         chat.rowid, display, chat.message_count)

                for exp in exporters:
                    exp.begin_conversation(chat, handles, contact_names_by_handle)

                try:
                    msg_task = progress.add_task(f"  {display[:40]}", total=chat.message_count)
                except Exception:
                    msg_task = None

                for message in iter_messages(conn, chat.rowid,
                                             since=config.since, until=config.until):
                    for i, att in enumerate(message.attachments):
                        message.attachments[i] = copier.copy(att)
                    for exp in exporters:
                        exp.write_message(message)
                    try:
                        progress.advance(msg_task)
                    except Exception:
                        pass

                chat_summaries = [exp.end_conversation() for exp in exporters]
                merged = _merge_summaries(chat_summaries)
                all_summaries.append(merged)
                manifest_writer.update_conversation(merged, output_dir)

                try:
                    progress.advance(chat_task)
                except Exception:
                    pass

        manifest_writer.update_attachments(copier.get_all_records(), output_dir)

        for exp in exporters:
            exp.finalize(all_summaries)

        try:
            source_sha = _sha256_file(config.source_db)
        except OSError:
            source_sha = "unavailable"

        config_summary = {
            "since": config.since.isoformat() if config.since else None,
            "until": config.until.isoformat() if config.until else None,
            "chat_ids": config.chat_ids,
            "skip_attachments": config.skip_attachments,
            "html_only": config.html_only,
            "json_only": config.json_only,
        }
        manifest_path = manifest_writer.finalize(source_sha, config_summary)
        print_success(f"Manifest written → {manifest_path}")

        total_msgs = sum(s.message_count_written for s in all_summaries)
        print_success(f"Exported {len(all_summaries)} conversations, {total_msgs} messages.")

        if config.skip_attachments:
            print_warning("Attachments were skipped (--skip-attachments).")

        html_failures = sum(
            getattr(e, "render_failures", 0) for e in exporters
        )
        if html_failures:
            print_error(
                f"{html_failures} conversation(s) could not be rendered to HTML — "
                f"see {output_dir / 'export.log'} for details. "
                "JSON output is unaffected."
            )

        if config.no_verify:
            print_warning("Consistency check skipped (--no-verify).")
            return 0

        manifest_data = manifest_writer.load(manifest_path)
        checker = ConsistencyChecker(conn, output_dir, manifest_data)
        report = checker.run(all_summaries, since=config.since, until=config.until)

        report_path = output_dir / "consistency_report.json"
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2)
        print_success(f"Consistency report → {report_path}")

        print_consistency_report(report)

        if report.passed:
            print_success("All checks passed.")
            return 0
        else:
            print_error(
                f"Consistency check FAILED: "
                f"{len(report.message_count_mismatches)} message count mismatch(es), "
                f"{len(report.sha256_mismatches)} SHA256 mismatch(es)."
            )
            return 2


def _verify_only(config, output_dir: Path) -> int:
    manifest_path = output_dir / "manifest.json"
    if not manifest_path.exists():
        print_error(f"No manifest.json found in {output_dir}. Run a full export first.")
        return 1

    writer = ManifestWriter(output_dir, config.source_db)
    manifest_data = writer.load(manifest_path)
    conversations = manifest_data.get("conversations", {})

    summaries = []
    for entry in conversations.values():
        summaries.append(_summary_from_entry(entry, output_dir))

    with SnapshotConnection(config.source_db) as conn:
        checker = ConsistencyChecker(conn, output_dir, manifest_data)
        report = checker.run(summaries, since=config.since, until=config.until)

    report_path = output_dir / "consistency_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report.to_dict(), f, indent=2)

    print_consistency_report(report)

    if report.passed:
        print_success("Verification passed.")
        return 0
    else:
        print_error("Verification FAILED — see consistency_report.json for details.")
        return 2


#: Entries this tool creates and may therefore safely reuse.
_OWNED_ENTRIES = {
    "index.html", "manifest.json", "consistency_report.json", "export.log",
    "json", "html", "attachments", "assets",
}


def _guard_output_dir(output_dir: Path, force: bool = False) -> None:
    """
    Refuse to write into a directory holding unrelated files.

    The exporter writes index.html, manifest.json and several subdirectories.
    Pointed at, say, ~/Documents it would drop those on top of whatever is
    already there and could overwrite an existing index.html. Rather than risk
    someone's files, stop unless the directory is empty, is a previous backup,
    or --force is given.
    """
    if force or not output_dir.exists():
        return
    if not output_dir.is_dir():
        raise OutputDirectoryNotEmptyError(
            f"Output path {output_dir} exists and is not a directory."
        )

    foreign = [p.name for p in output_dir.iterdir() if p.name not in _OWNED_ENTRIES]
    if not foreign:
        return

    preview = ", ".join(sorted(foreign)[:5])
    more = f" (and {len(foreign) - 5} more)" if len(foreign) > 5 else ""
    raise OutputDirectoryNotEmptyError(
        f"{output_dir} already contains unrelated files: {preview}{more}.\n"
        "Refusing to write here so nothing of yours is overwritten. Choose an "
        "empty directory, or pass --force if you are sure."
    )


def _chat_display_name(chat, contact_names: dict) -> str:
    if chat.display_name:
        return chat.display_name
    if chat.handle_ids:
        name = contact_names.get(chat.handle_ids[0])
        if name:
            return name
    return chat.chat_identifier


def _merge_summaries(summaries: list) -> ConversationSummary:
    """Merge summaries from multiple exporters (JSON + HTML) into one."""
    if not summaries:
        raise ValueError("No summaries to merge")
    base = summaries[0]
    merged = ConversationSummary(
        chat_id=base.chat_id,
        chat_guid=base.chat_guid,
        chat_identifier=base.chat_identifier,
        display_name=base.display_name,
        service=base.service,
        is_group=base.is_group,
        message_count_written=base.message_count_written,
        icloud_placeholder_count=base.icloud_placeholder_count,
        attachment_count=base.attachment_count,
    )
    for s in summaries:
        if s.json_path:
            merged.json_path = s.json_path
        if s.html_path:
            merged.html_path = s.html_path
    return merged


def _summary_from_entry(entry: dict, output_dir: Path) -> ConversationSummary:
    json_rel = entry.get("json_path")
    html_rel = entry.get("html_path")
    return ConversationSummary(
        chat_id=entry.get("chat_id", 0),
        chat_guid=entry.get("chat_guid", ""),
        chat_identifier=entry.get("chat_guid", ""),
        display_name=entry.get("display_name", ""),
        service=entry.get("service", "iMessage"),
        is_group=entry.get("is_group", False),
        message_count_written=entry.get("message_count", 0),
        icloud_placeholder_count=entry.get("icloud_placeholder_count", 0),
        attachment_count=0,
        json_path=output_dir / json_rel if json_rel else None,
        html_path=output_dir / html_rel if html_rel else None,
    )


if __name__ == "__main__":
    sys.exit(main())
