"""Custom exception hierarchy for iMessage Backup."""


class IMessageBackupError(Exception):
    """Base class for all iMessage backup errors."""
    exit_code: int = 1


class FullDiskAccessError(IMessageBackupError):
    """Raised when the process cannot read ~/Library/Messages/ due to missing Full Disk Access."""
    exit_code = 1


class DatabaseLockedError(IMessageBackupError):
    """Raised when chat.db cannot be read because it is locked by another process."""
    exit_code = 1


class DatabaseNotFoundError(IMessageBackupError):
    """Raised when chat.db does not exist at the expected path."""
    exit_code = 1


class AttributedBodyDecodeError(IMessageBackupError):
    """Raised when the attributedBody BLOB cannot be decoded."""
    exit_code = 1


class AttachmentMissingError(IMessageBackupError):
    """Raised when an attachment file is missing from disk."""
    exit_code = 1


class ConsistencyError(IMessageBackupError):
    """Raised when the post-export consistency check finds discrepancies."""
    exit_code = 2


class ContactsUnavailableError(IMessageBackupError):
    """Raised when the AddressBook database cannot be accessed (non-fatal, handled gracefully)."""
    exit_code = 1


class OutputDirectoryNotEmptyError(IMessageBackupError):
    """Raised when the output directory holds unrelated files that could be overwritten."""
    exit_code = 1
