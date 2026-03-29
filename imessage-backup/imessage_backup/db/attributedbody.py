"""
Decoder for the attributedBody BLOB column in macOS Ventura+ chat.db.

On macOS 13+, the message text is stored as a binary plist (NSKeyedArchiver)
in the `attributedBody` column rather than the plain-text `text` column.
This module extracts the plain-text string from that BLOB.
"""

from __future__ import annotations

import logging
import plistlib
from typing import Optional

log = logging.getLogger(__name__)

# NSKeyedArchiver root key
_ARCHIVER_KEY = "$objects"
_NS_STRING_CLASS = "NSAttributedString"


def decode_attributed_body(blob: bytes) -> Optional[str]:
    """
    Decode an attributedBody BLOB and return the plain-text content.

    Returns None if the blob is empty, None, or cannot be decoded.
    Logs a warning rather than raising on unexpected structures.
    """
    if not blob:
        return None

    try:
        plist = plistlib.loads(blob)
    except Exception as exc:
        log.warning("plistlib failed to parse attributedBody blob (%d bytes): %s", len(blob), exc)
        return None

    # The plist is an NSKeyedArchiver archive. Navigate to the string value.
    # Structure: {"$top": {"NS.objects": [uid]}, "$objects": ["$null", {...}, ...]}
    objects = plist.get(_ARCHIVER_KEY)
    if not objects:
        log.warning("attributedBody plist missing '%s' key", _ARCHIVER_KEY)
        return None

    # Walk objects list looking for a dict with "NS.string" key (NSAttributedString)
    for obj in objects:
        if isinstance(obj, dict):
            if "NS.string" in obj:
                value = obj["NS.string"]
                if isinstance(value, str):
                    return value
                log.warning("NS.string is not a str but %s", type(value))
                return None

    # Fallback: some versions store the string directly as the second object
    for obj in objects:
        if isinstance(obj, str) and obj != "$null":
            return obj

    log.warning(
        "Could not find string value in attributedBody plist with %d objects", len(objects)
    )
    return None
