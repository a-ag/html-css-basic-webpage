"""Tests for db/attributedbody.py."""

import plistlib
import struct

import pytest

from imessage_backup.db.attributedbody import decode_attributed_body


def _make_attributed_body_plist(text: str) -> bytes:
    """Create a minimal NSKeyedArchiver-style plist with the given text."""
    plist_data = {
        "$version": 100000,
        "$archiver": "NSKeyedArchiver",
        "$top": {"root": plistlib.UID(1)},
        "$objects": [
            "$null",
            {"NS.string": text, "$class": plistlib.UID(2)},
            {
                "$classname": "NSAttributedString",
                "$classes": ["NSAttributedString", "NSObject"],
            },
        ],
    }
    return plistlib.dumps(plist_data, fmt=plistlib.FMT_BINARY)


def test_decode_simple_string():
    blob = _make_attributed_body_plist("Hello, World!")
    result = decode_attributed_body(blob)
    assert result == "Hello, World!"


def test_decode_emoji():
    blob = _make_attributed_body_plist("Hello 👋 there 🌍")
    result = decode_attributed_body(blob)
    assert result == "Hello 👋 there 🌍"


def test_decode_none_input():
    assert decode_attributed_body(None) is None


def test_decode_empty_bytes():
    assert decode_attributed_body(b"") is None


def test_decode_invalid_blob():
    result = decode_attributed_body(b"not a plist at all \x00\xff")
    assert result is None


def test_decode_plist_without_ns_string():
    # A valid plist but without NS.string key
    data = plistlib.dumps({"$objects": ["$null", {"other_key": "value"}]}, fmt=plistlib.FMT_BINARY)
    result = decode_attributed_body(data)
    # Should either return None or the string value via fallback
    assert result is None or isinstance(result, str)
