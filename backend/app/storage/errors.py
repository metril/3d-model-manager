"""Typed errors for the storage layer (SPEC "Storage layer").

Kept backend-agnostic: every :class:`~app.storage.base.StorageBackend`
implementation (local, and SMB/S3 in M3) raises these same types so callers
never need to know which backend they're talking to.
"""


class StorageError(Exception):
    """Base class for storage-layer errors (bad keys, backend failures)."""


class StorageKeyNotFound(StorageError):
    """Raised when an operation references a key that doesn't exist.

    Covers ``read``/``stat``/``delete``/``copy``/``move`` (source side).
    """

    def __init__(self, key: str) -> None:
        super().__init__(f"storage key not found: {key!r}")
        self.key = key


class StorageKeyExists(StorageError):
    """``write_new`` found something at the key and left it alone."""

    def __init__(self, key: str) -> None:
        super().__init__(f"storage key already exists: {key!r}")
        self.key = key


class StorageNotConnected(StorageError):
    """A local folder that is missing, or an empty mount point. Nothing may be
    written to it, and a file not found there is not known to be gone."""
