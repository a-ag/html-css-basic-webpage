"""
Tests for db/attributedbody.py.

These build blobs in Apple's *typedstream* format — the format chat.db
actually stores in the attributedBody column. An earlier version of this
suite built binary plists instead, which let a decoder that could never
parse a real message pass every test.
"""

import pytest

from imessage_backup.db.attributedbody import TYPEDSTREAM_MAGIC, decode_attributed_body


def _length_prefix(n: int) -> bytes:
    """Encode a typedstream length prefix the way Apple's archiver does."""
    if n < 0x80:
        return bytes([n])
    if n <= 0x7FFF:
        return b"\x81" + n.to_bytes(2, "little", signed=True)
    if n <= 0x7FFFFFFF:
        return b"\x82" + n.to_bytes(4, "little", signed=True)
    return b"\x83" + n.to_bytes(8, "little", signed=True)


def make_attributed_body(text: str) -> bytes:
    """Construct a blob shaped like a real attributedBody typedstream."""
    payload = text.encode("utf-8")
    return (
        TYPEDSTREAM_MAGIC
        + b"\x81\xe8\x03\x84\x01@\x84\x84\x84\x12"
        + b"NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08"
        + b"NSString\x01\x94\x84\x01+"
        + _length_prefix(len(payload))
        + payload
        + b"\x86\x84\x02iI\x00"  # trailing attribute-run metadata
    )


def test_blob_is_not_a_plist():
    """Guard against a regression to plistlib-based decoding."""
    import plistlib

    blob = make_attributed_body("Hello")
    with pytest.raises(plistlib.InvalidFileException):
        plistlib.loads(blob)


def test_decode_simple_string():
    assert decode_attributed_body(make_attributed_body("Hello, World!")) == "Hello, World!"


def test_decode_emoji():
    text = "Hello 👋 there 🌍"
    assert decode_attributed_body(make_attributed_body(text)) == text


def test_decode_two_byte_length():
    """Text over 127 bytes uses the 0x81 two-byte length prefix."""
    text = "A" * 500
    assert decode_attributed_body(make_attributed_body(text)) == text


def test_decode_four_byte_length():
    """Text over 32767 bytes uses the 0x82 four-byte length prefix."""
    text = "x" * 70000
    assert decode_attributed_body(make_attributed_body(text)) == text


def test_decode_text_containing_plus_signs():
    """A '+' inside the body must not be mistaken for the text-start marker."""
    text = "1 + 1 = 2 and C++ is fine + so is this"
    assert decode_attributed_body(make_attributed_body(text)) == text


def test_decode_multiline_and_tabs():
    text = "line one\nline two\ttabbed\r\nwindows ending"
    assert decode_attributed_body(make_attributed_body(text)) == text


def test_decode_empty_body_returns_empty_string():
    """A zero-length body is empty text, which is distinct from a decode failure."""
    assert decode_attributed_body(make_attributed_body("")) == ""


def test_decode_none_input():
    assert decode_attributed_body(None) is None


def test_decode_empty_bytes():
    assert decode_attributed_body(b"") is None


def test_decode_garbage_returns_none():
    assert decode_attributed_body(b"not a typedstream at all \x00\xff") is None


def test_decode_truncated_blob_does_not_raise():
    """A blob cut short mid-payload must degrade, not crash."""
    blob = make_attributed_body("some reasonably long message body")[:-10]
    result = decode_attributed_body(blob)
    assert result is None or isinstance(result, str)


def test_decode_absurd_length_rejected():
    """A bogus huge length prefix must not be trusted."""
    blob = (
        TYPEDSTREAM_MAGIC
        + b"\x84\x84\x08NSString\x01\x94\x84\x01+"
        + b"\x82" + (2**30).to_bytes(4, "little", signed=True)
        + b"short"
    )
    assert decode_attributed_body(blob) is None
