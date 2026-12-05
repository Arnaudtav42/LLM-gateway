"""Composition of protected storage from trusted settings (M07.2).

Disabled by default. When disabled, nothing is read, created or required. When enabled,
startup validates the key and the path (fail closed) without creating the database; the
database is created only when a store is explicitly opened.
"""

from zerocost_gateway.storage import files
from zerocost_gateway.storage.crypto import StorageKeys
from zerocost_gateway.storage.errors import StorageDisabledError


def validate_storage_settings(settings) -> StorageKeys | None:
    if not settings.storage_enabled:
        return None
    keys = StorageKeys.from_setting(settings.storage_key)
    files.check_path(settings.storage_database or "", quota_database=settings.quota_database)
    return keys


def open_protected_store(settings, *, clock=None, create=True, read_only=False):
    from zerocost_gateway.storage.repository import ProtectedStore

    keys = validate_storage_settings(settings)
    if keys is None:
        raise StorageDisabledError()
    options = {} if clock is None else {"clock": clock}
    return ProtectedStore(
        settings.storage_database,
        keys,
        cache_ttl_seconds=settings.storage_cache_ttl_seconds,
        recording_retention_seconds=settings.storage_recording_retention_seconds,
        max_entry_bytes=settings.storage_max_entry_bytes,
        budget_bytes=settings.storage_budget_bytes,
        quota_database=settings.quota_database,
        create=create,
        read_only=read_only,
        **options,
    )
