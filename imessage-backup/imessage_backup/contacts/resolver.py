"""
Contact name resolver for iMessage Backup.

Queries the macOS AddressBook SQLite database (AddressBook-v22.abcddb)
to map phone numbers and email addresses to human-readable display names.

If the AddressBook database is unavailable (permissions, missing), falls
back gracefully and returns None for all lookups.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

# SQL to fetch names + phone/email values from AddressBook
# ZABCDRECORD has first/last/organization; ZABCDPHONENUMBER and ZABCDEMAILADDRESS
# link via ZOWNER foreign key.
_SQL_PHONES = """
    SELECT
        r.ZFIRSTNAME,
        r.ZLASTNAME,
        r.ZORGANIZATION,
        n.ZFULLNUMBER
    FROM ZABCDRECORD r
    JOIN ZABCDPHONENUMBER n ON n.ZOWNER = r.Z_PK
    WHERE n.ZFULLNUMBER IS NOT NULL
"""

_SQL_EMAILS = """
    SELECT
        r.ZFIRSTNAME,
        r.ZLASTNAME,
        r.ZORGANIZATION,
        e.ZADDRESS
    FROM ZABCDRECORD r
    JOIN ZABCDEMAILADDRESS e ON e.ZOWNER = r.Z_PK
    WHERE e.ZADDRESS IS NOT NULL
"""


def _display_name(first: Optional[str], last: Optional[str], org: Optional[str]) -> str:
    parts = [p for p in (first, last) if p]
    if parts:
        return " ".join(parts)
    return org or ""


def _normalize_phone(phone: str) -> str:
    """Strip everything except digits, then remove leading country codes."""
    digits = re.sub(r"\D", "", phone)
    # Remove leading 1 (US/Canada) if 11 digits
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


class ContactResolver:
    """
    Maps phone numbers and emails to display names using the AddressBook DB.

    Thread-safe for reads after __init__ (the cache is built once).
    """

    def __init__(self, contacts_db: Optional[Path]) -> None:
        self._phone_map: dict[str, str] = {}  # normalized digits → display name
        self._email_map: dict[str, str] = {}  # lowercased email → display name
        self._available = False

        if contacts_db is None:
            log.debug("No contacts DB path provided; contact resolution disabled.")
            return

        try:
            self._build_cache(contacts_db)
            self._available = True
            log.debug(
                "ContactResolver loaded %d phones, %d emails",
                len(self._phone_map),
                len(self._email_map),
            )
        except Exception as exc:
            log.warning("Could not load AddressBook (%s); contacts will show as identifiers.", exc)

    def resolve(self, identifier: str) -> Optional[str]:
        """
        Return the display name for a phone number or email, or None if unknown.

        identifier: raw value from handle.id (e.g. "+14155551234" or "alice@example.com")
        """
        if not identifier:
            return None

        # Try email match first
        if "@" in identifier:
            name = self._email_map.get(identifier.lower().strip())
            if name:
                return name

        # Try phone match
        normalized = _normalize_phone(identifier)
        if normalized:
            name = self._phone_map.get(normalized)
            if name:
                return name

        return None

    def _build_cache(self, db_path: Path) -> None:
        uri = f"file:{db_path}?mode=ro"
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        try:
            # Load phone mappings
            try:
                for row in conn.execute(_SQL_PHONES):
                    name = _display_name(row["ZFIRSTNAME"], row["ZLASTNAME"], row["ZORGANIZATION"])
                    if name and row["ZFULLNUMBER"]:
                        key = _normalize_phone(row["ZFULLNUMBER"])
                        if key:
                            self._phone_map[key] = name
            except sqlite3.OperationalError as exc:
                log.warning("Could not read ZABCDPHONENUMBER: %s", exc)

            # Load email mappings
            try:
                for row in conn.execute(_SQL_EMAILS):
                    name = _display_name(row["ZFIRSTNAME"], row["ZLASTNAME"], row["ZORGANIZATION"])
                    if name and row["ZADDRESS"]:
                        self._email_map[row["ZADDRESS"].lower().strip()] = name
            except sqlite3.OperationalError as exc:
                log.warning("Could not read ZABCDEMAILADDRESS: %s", exc)
        finally:
            conn.close()
