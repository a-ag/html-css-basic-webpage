# iMessage Backup

A professional-grade Python tool that exports **all** iMessage conversations from macOS to JSON and HTML, copies all attachments, and verifies integrity with SHA256 consistency checking.

## Features

- **Complete export**: Every message — SMS and iMessage, 1:1 and group chats
- **Dual format**: iMessage-style HTML viewer + structured JSON
- **Attachments**: All images, videos, audio, and files copied and SHA256-deduplicated
- **3-pass consistency check**: Message counts, attachment presence, SHA256 spot-check
- **SHA256 manifest**: `manifest.json` records hashes for every exported file
- **Resume support**: Skip already-exported conversations with `--resume`
- **iCloud awareness**: Detects and reports iCloud placeholders without failing
- **Streaming**: Handles arbitrarily large conversations without RAM limits
- **Dark mode**: HTML viewer respects system dark/light mode preference
- **Never silently drops messages**: Exit code 2 if any messages are missing

## Requirements

- macOS 10.14+ (Mojave or later)
- Python 3.10+
- **Full Disk Access** for Terminal (System Settings → Privacy & Security → Full Disk Access)

## Installation

```bash
cd imessage-backup
pip install -e .
```

Or without installing:

```bash
pip install rich jinja2
python -m imessage_backup ~/Desktop/iMessage-Backup
```

## Usage

```bash
# Full backup — JSON + HTML + attachments + consistency check
imessage-backup ~/Desktop/iMessage-Backup

# Resume a previous run (skip already-exported conversations)
imessage-backup --resume ~/Desktop/iMessage-Backup

# Export only messages since a date
imessage-backup --since 2024-01-01 ~/Desktop/iMessage-Backup

# Export a specific chat only
imessage-backup --chat-id 42 ~/Desktop/iMessage-Backup

# JSON only (no HTML rendering)
imessage-backup --json-only ~/Desktop/iMessage-Backup

# Re-verify an existing backup without re-exporting
imessage-backup --verify-only ~/Desktop/iMessage-Backup

# Skip attachment copying (faster, messages only)
imessage-backup --skip-attachments ~/Desktop/iMessage-Backup
```

## Output Structure

```
OUTPUT_DIR/
├── index.html                  # Browsable conversation list (open this in a browser)
├── html/                       # One HTML file per conversation
│   ├── chat1_Alice.html
│   └── chat2_Family_Group.html
├── json/                       # One JSON file per conversation
│   ├── chat1_Alice.json
│   └── chat2_Family_Group.json
├── attachments/                # All attachments, SHA256-deduplicated
│   └── ab/abc123...jpg
├── manifest.json               # SHA256 hashes, message counts, all metadata
├── consistency_report.json     # Results of the 3-pass consistency check
└── export.log                  # Full debug log
```

## Consistency Check

After every export, three verification passes run automatically:

**Pass 1 — Message counts**: Re-queries the DB and compares to each JSON file's record count. Any `db_count > json_count` is a hard error (exit code 2) — messages cannot be silently lost.

**Pass 2 — Attachment presence**: Every non-iCloud attachment in the manifest must exist on disk at the expected path with the correct byte size.

**Pass 3 — SHA256 spot-check**: Re-hashes all files under 1 MB plus a deterministic 10% sample of larger files.

Re-run at any time against an existing backup:
```bash
imessage-backup --verify-only ~/Desktop/iMessage-Backup
```

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success — all consistency checks passed |
| 1 | Fatal error (missing permissions, DB not found) |
| 2 | Export succeeded but consistency check failed (messages missing) |
| 3 | Interrupted by user (Ctrl-C) |

## Granting Full Disk Access (macOS)

The tool needs Full Disk Access to read `~/Library/Messages/chat.db`:

1. Open **System Settings** → **Privacy & Security** → **Full Disk Access**
2. Click **+** and add your **Terminal** app (or the Python binary)
3. Restart Terminal and re-run

## Data Safety

This tool is **read-only with respect to your existing data**. It never deletes,
moves, or modifies anything it did not create.

- **Your `chat.db` is only ever opened read-only.** This is enforced, not
  incidental: opening a WAL-mode database read-write lets SQLite run recovery
  and checkpoint on close, which rewrites the live database. The snapshot is
  taken over a `mode=ro` handle, and if that path fails the fallback copies the
  files out first and does any recovery work on the copy.
- **Attachments are copied, never moved.** Source files keep their contents and
  timestamps.
- **Messages.app is never asked to do anything**, and no AppleScript is used.
- **The output directory is guarded.** If it already contains files this tool
  did not create, the run aborts rather than writing over them. Pass `--force`
  to override.
- **Nothing is ever deleted.** The only `unlink` in the codebase removes a
  temporary file the tool itself just created while writing `manifest.json`
  atomically.
- **Re-running is safe.** A second run regenerates its own output in place;
  `--resume` skips conversations already exported.

Verified by tests that fingerprint (SHA256 + size + mtime) the source database
and attachment files before and after a full export and assert nothing changed.

## Technical Details

- **Snapshot-first**: Uses SQLite's Online Backup API to take a transactionally
  consistent copy before reading, so the export is safe even while Messages is
  running. (Copying `chat.db`, `-wal` and `-shm` one after another is *not*
  atomic — a commit landing between copies yields a torn snapshot.)
- **Streaming**: Processes one message at a time — no RAM limit on conversation size
- **SHA256 deduplication**: Forwarded photos stored only once in `attachments/`
- **macOS Ventura+ support**: Decodes the `attributedBody` column for messages
  where `text` is NULL. That column holds Apple's **typedstream** format (magic
  bytes `\x04\x0bstreamtyped`), *not* a binary plist — `plistlib` raises
  `InvalidFileException` on it, which would silently blank every message body on
  Ventura and later.
- **Timestamp units**: macOS 10.13+ stores dates in nanoseconds since 2001-01-01
  while older databases use seconds. The unit is detected per database and used
  for both decoding and date-range filtering, since comparing a seconds value
  against a nanosecond column matches zero rows.
- **iCloud placeholders**: Rows where both `text` and `attributedBody` are NULL are exported as placeholder entries and counted separately

## Running Tests

```bash
cd imessage-backup
pip install -e ".[dev]"
pytest
```
