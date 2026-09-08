"""
Regression tests for defects found during code review.

Each test here corresponds to a bug that shipped in the first version and
would silently lose data or produce a broken export. They are grouped by the
defect they guard against so a future change that reintroduces one fails loudly.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from imessage_backup.db.models import Attachment, Chat, Handle
from imessage_backup.db.queries import (
    _NANOSECONDS_PER_SECOND,
    _to_datetime,
    count_messages_for_chat,
    detect_date_scale,
    iter_chats,
    iter_messages,
    load_all_handles,
)
from imessage_backup.export.attachment_copier import AttachmentCopier

_EPOCH = 978307200


# ---------------------------------------------------------------------------
# Timestamp unit handling
# ---------------------------------------------------------------------------

def _build_db(scale):
    """Build a chat.db-shaped database whose dates use the given scale."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE message (
            ROWID INTEGER PRIMARY KEY, guid TEXT, text TEXT, attributedBody BLOB,
            handle_id INTEGER, date INTEGER, is_from_me INTEGER DEFAULT 0,
            service TEXT DEFAULT 'iMessage', thread_originator_guid TEXT,
            associated_message_guid TEXT, associated_message_type INTEGER DEFAULT 0);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, guid TEXT, chat_identifier TEXT,
            display_name TEXT, service TEXT DEFAULT 'iMessage');
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
        CREATE TABLE chat_handle_join (chat_id INTEGER, handle_id INTEGER);
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, country TEXT DEFAULT '');
        CREATE TABLE attachment (ROWID INTEGER PRIMARY KEY, guid TEXT, filename TEXT,
            mime_type TEXT, total_bytes INTEGER DEFAULT 0, is_outgoing INTEGER DEFAULT 0);
        CREATE TABLE message_attachment_join (message_id INTEGER, attachment_id INTEGER);
        INSERT INTO chat VALUES (1, 'g', '+15550001', NULL, 'iMessage');
    """)
    dates = [(2024, 3, 15), (2024, 6, 1), (2025, 1, 20)]
    for i, (y, m, d) in enumerate(dates, start=1):
        dt = datetime(y, m, d, 12, 0, tzinfo=timezone.utc)
        conn.execute(
            "INSERT INTO message (ROWID, guid, text, date) VALUES (?,?,?,?)",
            (i, f"g{i}", f"msg{i}", (int(dt.timestamp()) - _EPOCH) * scale),
        )
        conn.execute("INSERT INTO chat_message_join VALUES (1, ?)", (i,))
    return conn


@pytest.mark.parametrize(
    "scale,expected_unit",
    [(_NANOSECONDS_PER_SECOND, _NANOSECONDS_PER_SECOND), (1, 1)],
    ids=["nanosecond-db-modern-macos", "second-db-legacy"],
)
def test_date_scale_is_detected(scale, expected_unit):
    conn = _build_db(scale)
    assert detect_date_scale(conn) == expected_unit


@pytest.mark.parametrize(
    "scale", [_NANOSECONDS_PER_SECOND, 1], ids=["nanosecond-db", "second-db"]
)
def test_timestamps_decode_to_real_dates(scale):
    """
    Regression: a too-high nanosecond threshold made every modern timestamp
    overflow and fall back to 2001-01-01, destroying chronological order.
    """
    conn = _build_db(scale)
    dates = [m.date.strftime("%Y-%m-%d") for m in iter_messages(conn, 1)]
    assert dates == ["2024-03-15", "2024-06-01", "2025-01-20"]


@pytest.mark.parametrize(
    "scale", [_NANOSECONDS_PER_SECOND, 1], ids=["nanosecond-db", "second-db"]
)
def test_until_filter_does_not_silently_drop_everything(scale):
    """
    Regression: the filter emitted seconds while modern databases store
    nanoseconds, so `--until` matched zero rows. Because the count query used
    the same broken filter, the consistency check compared 0 to 0 and passed —
    reporting success while backing up nothing.
    """
    conn = _build_db(scale)
    assert count_messages_for_chat(conn, 1) == 3
    assert count_messages_for_chat(
        conn, 1, until=datetime(2024, 12, 31, tzinfo=timezone.utc)
    ) == 2
    assert count_messages_for_chat(
        conn, 1, since=datetime(2024, 5, 1, tzinfo=timezone.utc)
    ) == 2
    assert count_messages_for_chat(
        conn, 1,
        since=datetime(2024, 5, 1, tzinfo=timezone.utc),
        until=datetime(2024, 12, 31, tzinfo=timezone.utc),
    ) == 1


def test_until_includes_the_whole_final_day():
    """Regression: `--until DATE` parsed to midnight, dropping that day's messages."""
    import argparse
    from imessage_backup.config import resolve_config

    tmp_db = Path("/tmp/_regression_chat.db")
    tmp_db.write_bytes(b"")
    args = argparse.Namespace(
        output_dir="/tmp/_regression_out", db=str(tmp_db), attachments=None,
        contacts=None, chat_id=None, since=None, until="2024-12-31",
        resume=False, skip_attachments=False, html_only=False, json_only=False,
        no_verify=False, verify_only=False,
    )
    config = resolve_config(args)
    assert config.until.hour == 23 and config.until.minute == 59
    tmp_db.unlink()


# ---------------------------------------------------------------------------
# Attachment copying
# ---------------------------------------------------------------------------

def _make_attachment(rowid, path, guid=None):
    return Attachment(
        rowid=rowid, guid=guid or f"att-{rowid}", filename=path,
        mime_type="image/jpeg", total_bytes=path.stat().st_size if path.exists() else 0,
        is_outgoing=False,
    )


def test_deduplicated_attachment_emits_one_manifest_record(tmp_path):
    """
    Regression: a record was appended on every reference, so a photo forwarded
    into 100 messages produced 100 identical manifest entries and inflated
    attachment_count and attachment_bytes_total.
    """
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    photo_a = src_dir / "a.jpg"
    photo_b = src_dir / "b.jpg"
    photo_a.write_bytes(b"identical image bytes")
    photo_b.write_bytes(b"identical image bytes")  # same content, different path

    out = tmp_path / "out"
    out.mkdir()
    copier = AttachmentCopier(out)

    copier.copy(_make_attachment(1, photo_a))
    copier.copy(_make_attachment(2, photo_b))
    copier.copy(_make_attachment(3, photo_a))  # same file referenced again

    records = copier.get_all_records()
    assert len(records) == 1, f"expected 1 deduplicated record, got {len(records)}"
    assert sum(r.size_bytes for r in records) == len(b"identical image bytes")


def test_distinct_attachments_each_get_a_record(tmp_path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    one = src_dir / "one.jpg"
    two = src_dir / "two.jpg"
    one.write_bytes(b"first image")
    two.write_bytes(b"second image, different")

    out = tmp_path / "out"
    out.mkdir()
    copier = AttachmentCopier(out)
    copier.copy(_make_attachment(1, one))
    copier.copy(_make_attachment(2, two))

    assert len(copier.get_all_records()) == 2


def test_missing_attachment_is_recorded_without_dest_path(tmp_path):
    """An iCloud-only attachment must be tracked but never claim a real file."""
    out = tmp_path / "out"
    out.mkdir()
    copier = AttachmentCopier(out)

    ghost = _make_attachment(1, tmp_path / "does_not_exist.jpg")
    result = copier.copy(ghost)

    assert result.originally_missing is True
    assert result.dest_path is None
    records = copier.get_all_records()
    assert len(records) == 1 and records[0].originally_missing is True


# ---------------------------------------------------------------------------
# HTML output
# ---------------------------------------------------------------------------

def test_attachment_href_climbs_out_of_the_html_directory(tmp_path):
    """
    Regression: hrefs were emitted relative to output_dir, but pages live in
    output_dir/html/, so every attachment link resolved to
    output_dir/html/attachments/... and 404'd.
    """
    jinja2 = pytest.importorskip("jinja2")
    from imessage_backup.export.html_exporter import HTMLExporter

    templates = Path(__file__).parent.parent / "templates"
    exporter = HTMLExporter(tmp_path, templates)

    dest = tmp_path / "attachments" / "ab" / "abc123.jpg"
    href = exporter._asset_href(dest)

    assert href == "../attachments/ab/abc123.jpg"
    # The href must resolve to the real file from a page inside html/
    page_dir = tmp_path / "html"
    assert (page_dir / href).resolve() == dest.resolve()


def test_assets_are_copied_into_the_output(tmp_path):
    """
    Regression: templates link to assets/style.css and assets/script.js but
    nothing copied them, so pages rendered unstyled and — because images are
    lazy-loaded by script.js via data-src — no attachment images appeared.
    """
    pytest.importorskip("jinja2")
    from imessage_backup.export.html_exporter import HTMLExporter

    templates = Path(__file__).parent.parent / "templates"
    HTMLExporter(tmp_path, templates)

    assert (tmp_path / "assets" / "style.css").is_file()
    assert (tmp_path / "assets" / "script.js").is_file()


# ---------------------------------------------------------------------------
# Full HTML pipeline
#
# The original suite exercised only JSONExporter, which is why a template that
# could never compile shipped undetected. These render real pages.
# ---------------------------------------------------------------------------

def _export_html(sample_conn, out_dir):
    from imessage_backup.export.html_exporter import HTMLExporter

    templates = Path(__file__).parent.parent / "templates"
    exporter = HTMLExporter(out_dir, templates)
    handles = load_all_handles(sample_conn)
    summaries = []
    for chat in iter_chats(sample_conn):
        exporter.begin_conversation(chat, handles, {})
        for msg in iter_messages(sample_conn, chat.rowid):
            exporter.write_message(msg)
        summaries.append(exporter.end_conversation())
    exporter.finalize(summaries)
    return exporter, summaries


def test_conversation_template_compiles_and_renders(sample_conn, tmp_path):
    """
    Regression: the template used {% continue %}, which Jinja rejects without
    the loopcontrols extension, so HTML export raised on every single run.
    """
    pytest.importorskip("jinja2")
    exporter, summaries = _export_html(sample_conn, tmp_path)

    assert exporter.render_failures == 0, "HTML rendering failed"
    pages = list((tmp_path / "html").glob("*.html"))
    assert len(pages) == len(summaries) > 0
    for page in pages:
        assert page.stat().st_size > 0
        assert "<div class=\"conversation\"" in page.read_text()


def test_rendered_page_contains_message_text(sample_conn, tmp_path):
    pytest.importorskip("jinja2")
    _export_html(sample_conn, tmp_path)
    combined = "\n".join(p.read_text() for p in (tmp_path / "html").glob("*.html"))
    assert "Hello there!" in combined
    assert "Good morning everyone!" in combined


def test_tapback_renders_as_a_chip_not_a_bubble(sample_conn, tmp_path):
    """
    Regression: raw Message objects were placed in msg.tapbacks, but the
    template reads tb.reaction_type, which only Tapback carries. The reaction
    silently disappeared from the page.
    """
    pytest.importorskip("jinja2")
    _export_html(sample_conn, tmp_path)
    combined = "\n".join(p.read_text() for p in (tmp_path / "html").glob("*.html"))
    assert "tapback-chip" in combined, "tapback did not render"
    assert "❤" in combined, "loved reaction emoji missing"


def test_html_failure_is_reported_not_swallowed(sample_conn, tmp_path, monkeypatch):
    """A broken template must be counted, not logged and forgotten."""
    pytest.importorskip("jinja2")
    from imessage_backup.export.html_exporter import HTMLExporter

    broken = tmp_path / "broken_templates"
    (broken / "assets").mkdir(parents=True)
    (broken / "conversation.html.j2").write_text("{% for x in %}")  # syntax error
    (broken / "index.html.j2").write_text("ok")

    exporter = HTMLExporter(tmp_path / "out", broken)
    handles = load_all_handles(sample_conn)
    chat = next(iter_chats(sample_conn))
    exporter.begin_conversation(chat, handles, {})
    summary = exporter.end_conversation()

    assert exporter.render_failures == 1
    assert summary.html_path is None, "must not claim an HTML file that was never written"


# ---------------------------------------------------------------------------
# Data safety
#
# The tool must never modify anything it did not create. These tests fingerprint
# the source data and the output directory and assert nothing of the user's is
# touched.
# ---------------------------------------------------------------------------

def _fingerprint(directory: Path) -> dict:
    """Map every file under `directory` to (sha256, size, mtime_ns)."""
    import hashlib
    out = {}
    for p in sorted(Path(directory).rglob("*")):
        if p.is_file():
            st = p.stat()
            out[str(p.relative_to(directory))] = (
                hashlib.sha256(p.read_bytes()).hexdigest(), st.st_size, st.st_mtime_ns
            )
    return out


def test_source_database_is_never_modified(sample_db, tmp_path):
    """
    The source chat.db must be byte-identical after an export, with its mtime
    untouched and no -wal/-shm sidecars left behind.

    Opening a WAL database read-write lets SQLite run recovery and checkpoint on
    close, rewriting the user's live Messages database. The snapshot path must
    therefore only ever open the source read-only.
    """
    from imessage_backup.cli import main

    source_dir = sample_db.parent
    before = _fingerprint(source_dir)

    rc = main([str(tmp_path / "out"), "--db", str(sample_db), "--quiet"])
    assert rc == 0

    after = {k: v for k, v in _fingerprint(source_dir).items()
             if not k.startswith("out")}
    before = {k: v for k, v in before.items() if not k.startswith("out")}

    assert after == before, "the source database or its directory was modified"


def test_source_attachments_are_copied_not_moved(tmp_path):
    """Attachment files must remain in place and unchanged after copying."""
    src = tmp_path / "Attachments"
    src.mkdir()
    photo = src / "photo.jpg"
    photo.write_bytes(b"original attachment bytes")
    before = _fingerprint(src)

    out = tmp_path / "out"
    out.mkdir()
    copier = AttachmentCopier(out)
    copier.copy(_make_attachment(1, photo))

    assert photo.exists(), "source attachment was moved or deleted"
    assert _fingerprint(src) == before, "source attachment was modified"


def test_refuses_to_write_into_a_directory_with_unrelated_files(tmp_path):
    """Pointing OUTPUT_DIR at a folder holding other files must abort, not overwrite."""
    from imessage_backup.cli import main

    target = tmp_path / "documents"
    target.mkdir()
    (target / "tax_return.pdf").write_text("important")
    (target / "index.html").write_text("MY WEBSITE")
    before = _fingerprint(target)

    rc = main([str(target), "--quiet"])

    assert rc == 1, "should refuse a directory containing unrelated files"
    assert _fingerprint(target) == before, "existing files were modified"


def test_force_allows_writing_into_a_non_empty_directory(sample_db, tmp_path):
    """--force is the explicit opt-in past the guard."""
    from imessage_backup.cli import main

    target = tmp_path / "documents"
    target.mkdir()
    (target / "notes.txt").write_text("keep me")

    rc = main([str(target), "--db", str(sample_db), "--quiet", "--force"])
    assert rc == 0
    assert (target / "notes.txt").read_text() == "keep me"


def test_empty_or_previous_backup_directory_is_accepted(sample_db, tmp_path):
    """An empty dir, and re-running over a prior backup, must both work."""
    from imessage_backup.cli import main

    out = tmp_path / "backup"
    out.mkdir()
    assert main([str(out), "--db", str(sample_db), "--quiet"]) == 0
    # Re-running over our own output is not a foreign-file situation.
    assert main([str(out), "--db", str(sample_db), "--quiet"]) == 0
