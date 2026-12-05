"""Sanitized protected-storage errors (M07.2).

Messages are fixed strings. They never contain a key, plaintext, ciphertext, principal,
fingerprint, path or database message. ``reason`` is a local diagnostic from a fixed
allowlist. "Unauthorized" is deliberately reported as ``StorageEntryNotFound``, so a
caller cannot learn whether another principal owns an entry.
"""

from zerocost_gateway.domain.errors import GatewayError


class StorageError(GatewayError):
    status, code, message = 503, "storage_unavailable", "Protected storage is unavailable."
    error_type = "server_error"
    REASONS = frozenset({"unspecified"})

    def __init__(self, reason: str = "unspecified"):
        self.reason = reason if reason in self.REASONS else "unspecified"
        super().__init__(self.reason)


class StorageDisabledError(StorageError):
    code, message = "storage_disabled", "Protected storage is disabled."


class StorageKeyError(StorageError):
    code, message = "storage_key_invalid", "The protected storage key is missing or invalid."
    REASONS = frozenset({"unspecified", "missing", "encoding", "length", "weak", "key_mismatch"})


class StorageEntryNotFound(StorageError):
    """No entry for this principal, category and fingerprint (including another principal's)."""

    status, code, message = 404, "storage_entry_not_found", "Stored entry not found."
    error_type = "invalid_request_error"


class StorageEntryExpired(StorageError):
    status, code, message = 404, "storage_entry_expired", "Stored entry expired."
    error_type = "invalid_request_error"


class StorageConflictError(StorageError):
    status, code, message = 409, "storage_entry_exists", "A stored entry already exists."
    error_type = "invalid_request_error"


class StorageIntegrityError(StorageError):
    code, message = "storage_integrity", "Stored entry failed integrity verification."


class StorageFormatError(StorageError):
    status, code, message = 400, "storage_format", "Unsupported protected storage format."
    error_type = "invalid_request_error"
    REASONS = frozenset(
        {
            "unspecified",
            "envelope_version",
            "payload_version",
            "payload_invalid",
            "fingerprint_input",
            "alias",
            "category",
            "principal",
            "entry_id",
        }
    )


class StoragePayloadTooLarge(StorageError):
    status, code, message = 413, "storage_payload_too_large", "Stored payload is too large."
    error_type = "invalid_request_error"


class StorageBudgetExhausted(StorageError):
    status, code, message = 507, "storage_budget_exhausted", "Protected storage budget exhausted."


class StorageUnavailableError(StorageError):
    REASONS = frozenset(
        {
            "unspecified",
            "database",
            "unsafe_path",
            "unsafe_permissions",
            "path_collision",
            "foreign_database",
            "unsupported_schema",
            "integrity_check",
            "platform",
            "nonce_budget",
            "database_substituted",
            "read_only",
        }
    )
