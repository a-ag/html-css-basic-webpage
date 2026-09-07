"""
Decoder for the attributedBody BLOB column in macOS chat.db.

IMPORTANT — format note:
    `attributedBody` is NOT a binary plist. It is Apple's *typedstream*
    format (the archive written by the legacy NSArchiver), which begins with
    the magic bytes b"\\x04\\x0bstreamtyped". Passing it to `plistlib.loads()`
    raises InvalidFileException on every real message.

On macOS 13 (Ventura) and later, Messages frequently leaves the plain-text
`text` column NULL and stores the message body only here, so a correct
decoder for this format is required or those messages lose their text.

Layout of the region we care about:

    \\x04\\x0bstreamtyped ... NSAttributedString ... NSString\\x01\\x94\\x84\\x01+<LEN><UTF-8 TEXT>

The <LEN> prefix is a signed little-endian integer whose width is announced
by its first byte:

    0x00-0x7F : the byte itself is the length (0-127)
    0x81      : next 2 bytes, little-endian
    0x82      : next 4 bytes, little-endian
    0x83      : next 8 bytes, little-endian
"""

from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)

TYPEDSTREAM_MAGIC = b"\x04\x0bstreamtyped"

_NSSTRING_MARKER = b"NSString"
_TEXT_START_MARKER = b"+"

# Length-prefix width markers
_WIDTH_BY_MARKER = {0x81: 2, 0x82: 4, 0x83: 8}

# Sanity bound: refuse absurd lengths that indicate a misparse
_MAX_REASONABLE_TEXT_BYTES = 50 * 1024 * 1024  # 50 MB


def _read_length(blob: bytes, pos: int) -> tuple[Optional[int], int]:
    """
    Read a typedstream length prefix at `pos`.

    Returns (length, next_pos), or (None, pos) if the prefix is malformed.
    """
    if pos >= len(blob):
        return None, pos

    first = blob[pos]
    pos += 1

    if first < 0x80:
        return first, pos

    width = _WIDTH_BY_MARKER.get(first)
    if width is None:
        # 0x80 or 0x84-0xFF here means we are not actually at a length prefix
        return None, pos

    if pos + width > len(blob):
        return None, pos

    length = int.from_bytes(blob[pos : pos + width], "little", signed=True)
    return length, pos + width


def _extract_after_nsstring(blob: bytes, search_from: int) -> tuple[Optional[str], int]:
    """
    Find the next NSString payload at or after `search_from`.

    Returns (text, position_after_payload). text is None when no payload
    could be decoded from this occurrence.
    """
    idx = blob.find(_NSSTRING_MARKER, search_from)
    if idx == -1:
        return None, len(blob)

    after_marker = idx + len(_NSSTRING_MARKER)

    # The text is introduced by a '+' shortly after the class name. Bound the
    # search so we do not run into an unrelated '+' inside the message body.
    plus = blob.find(_TEXT_START_MARKER, after_marker, after_marker + 16)
    if plus == -1:
        return None, after_marker

    length, text_start = _read_length(blob, plus + 1)
    if length is None or length < 0 or length > _MAX_REASONABLE_TEXT_BYTES:
        return None, after_marker
    if length == 0:
        # A genuinely empty body — distinct from "could not decode".
        return "", text_start

    raw = blob[text_start : text_start + length]
    if len(raw) < length:
        log.debug(
            "attributedBody claimed %d text bytes but only %d remain", length, len(raw)
        )

    try:
        return raw.decode("utf-8"), text_start + length
    except UnicodeDecodeError:
        # Emoji and other multi-byte sequences can be split when the declared
        # length is a character count rather than a byte count; salvage what we can.
        text = raw.decode("utf-8", errors="replace")
        log.debug("attributedBody text required lossy UTF-8 decoding")
        return text, text_start + length


def decode_attributed_body(blob: bytes) -> Optional[str]:
    """
    Decode an attributedBody typedstream BLOB and return its plain text.

    Returns None if the blob is empty or no text could be extracted.
    Never raises — a message that cannot be decoded is reported by the caller
    rather than aborting the export.
    """
    if not blob:
        return None

    if not blob.startswith(TYPEDSTREAM_MAGIC):
        log.warning(
            "attributedBody does not begin with the typedstream magic "
            "(got %r); attempting extraction anyway",
            blob[:16],
        )

    text, _ = _extract_after_nsstring(blob, 0)
    if text is not None:
        return text

    # Some archives place the body in a later NSString occurrence (the first
    # can belong to an attribute run). Walk the remaining occurrences.
    pos = 0
    while True:
        idx = blob.find(_NSSTRING_MARKER, pos)
        if idx == -1:
            break
        text, next_pos = _extract_after_nsstring(blob, idx)
        if text is not None:
            return text
        pos = max(idx + len(_NSSTRING_MARKER), next_pos)

    log.warning(
        "Could not extract text from attributedBody blob (%d bytes)", len(blob)
    )
    return None
