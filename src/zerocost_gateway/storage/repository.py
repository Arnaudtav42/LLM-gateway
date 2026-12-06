"""Protected storage repository (M07.2): a dedicated, encrypted, principal-bound SQLite store.

This database is separate from the quota database, from the planned M08 audit storage and
from credentials. It is never wired into the completion path in M07.2. Every payload is
sealed with ``StorageKeys`` before it reaches SQLite: no table or staging area holds
plaintext.

Key binding: at creation, the database stores a random 128-bit database identifier and
``HMAC(key-check subkey, identifier)``. Opening it under another master key raises
``StorageKeyError("key_mismatch")`` before any read, write or cleanup. The binding is
rechecked in every transaction, so a database file substituted while the store is open
is refused. Nothing is ever erased or re-keyed.

Encryption lifetime: each database has its own AES-256-GCM key (HKDF of the master key and
the database identifier). Before every encryption, a separate committed ``BEGIN
IMMEDIATE`` transaction increments the persistent per-database counter and refuses at
``MAX_ENCRYPTIONS_PER_KEY``. A write that later fails still counts, so the counter never
under-counts encryptions, across restarts, processes and concurrent writers alike.

Then one ``BEGIN IMMEDIATE`` transaction removes expired rows, checks for duplicates and
the global logical budget, and inserts the row. Nothing is written unless it commits.

The logical budget counts the stored nonce, ciphertext and tag bytes. The physical file,
WAL, freelist and filesystem overhead are larger and are not bounded by it.

Administration (M07.4): ``list_entries``, ``delete_entry`` and ``purge`` are scoped to one
principal and read metadata only (never ciphertext or fingerprints). They delete rows, never
files. ``create=False`` opens an existing store only and never creates one.

Diagnostics (M08.3): ``read_only=True`` opens an existing store with SQLite ``mode=ro``
after the same filesystem checks, without creating, preparing or repairing anything and
without any write transaction (no WAL switch, no ``BEGIN IMMEDIATE``). The key binding is
still verified (a wrong key raises ``StorageKeyError``); ``stats`` works, every write
method is refused, and nothing is decrypted.
"""

import hmac
import os
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from zerocost_gateway.domain.contracts import is_reserved_mock_alias
from zerocost_gateway.storage import files
from zerocost_gateway.storage.crypto import (
    CATEGORIES,
    ENVELOPE_VERSION,
    FINGERPRINT_VERSION,
    Fingerprint,
    Principal,
    StorageKeys,
)
from zerocost_gateway.storage.errors import (
    StorageBudgetExhausted,
    StorageConflictError,
    StorageEntryExpired,
    StorageEntryNotFound,
    StorageError,
    StorageFormatError,
    StorageKeyError,
    StoragePayloadTooLarge,
    StorageUnavailableError,
)
from zerocost_gateway.storage.payload import PAYLOAD_VERSION, StoredCompletion

# v1 was an unreleased M07.2 development schema without key binding; it is refused.
SCHEMA_VERSION = 2
# "ZCPS": identifies this file as protected storage, so a quota or other database is refused.
APPLICATION_ID = 0x5A435053
# Random 96-bit GCM nonces: stay far below the 2**32 invocations per key that NIST
# SP 800-38D allows for random nonces. This bounds the collision probability (about
# n**2 / 2**97, so about 2**-35 at 2**31); it is not a uniqueness guarantee.
MAX_ENCRYPTIONS_PER_KEY = 2**31
MAX_LIST_ENTRIES = 500
ENTRY_ID_CHARS = frozenset("0123456789abcdef")
ALIAS_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-")
# M09.1: the logical size is always derived from the stored blobs, never read from the
# unauthenticated ``size`` column (still written, for format compatibility): a row whose
# ``size`` was understated by direct database modification cannot bypass the budget.
STORED_BYTES = "length(nonce) + length(ciphertext)"

SCHEMA = (
    """CREATE TABLE entries (
        id TEXT PRIMARY KEY CHECK (length(id) = 32),
        principal BLOB NOT NULL CHECK (length(principal) = 32),
        category TEXT NOT NULL CHECK (category IN ('recording', 'exact_cache')),
        fingerprint_version INTEGER NOT NULL,
        fingerprint BLOB NOT NULL CHECK (length(fingerprint) = 32),
        alias TEXT NOT NULL,
        created INTEGER NOT NULL,
        expires INTEGER NOT NULL CHECK (expires > created),
        format INTEGER NOT NULL,
        payload_version INTEGER NOT NULL,
        key_id TEXT NOT NULL,
        nonce BLOB NOT NULL CHECK (length(nonce) = 12),
        ciphertext BLOB NOT NULL,
        size INTEGER NOT NULL CHECK (size > 0),
        UNIQUE (principal, category, fingerprint)
    ) STRICT""",
    "CREATE INDEX entries_expires ON entries (expires)",
    """CREATE TABLE store_meta (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        database_id BLOB NOT NULL CHECK (length(database_id) = 16),
        key_id TEXT NOT NULL,
        key_verifier BLOB NOT NULL CHECK (length(key_verifier) = 32)
    ) STRICT""",
    """CREATE TABLE key_usage (
        key_id TEXT PRIMARY KEY,
        encryptions INTEGER NOT NULL CHECK (encryptions >= 0)
    ) STRICT""",
)


def _now():
    return int(time.time())


class ProtectedStore:
    def __init__(
        self,
        path,
        keys: StorageKeys,
        *,
        cache_ttl_seconds=3600,
        recording_retention_seconds=604800,
        max_entry_bytes=262144,
        budget_bytes=104857600,
        quota_database=None,
        clock=_now,
        timeout=3.0,
        create=True,
        read_only=False,
    ):
        if not isinstance(keys, StorageKeys):
            raise StorageUnavailableError()
        self.keys, self.clock, self.timeout = keys, clock, timeout
        self.ttl = {"exact_cache": cache_ttl_seconds, "recording": recording_retention_seconds}
        self.max_entry_bytes, self.budget_bytes = max_entry_bytes, budget_bytes
        self.read_only = read_only
        self.create = create and not read_only
        self.database_id = None
        if read_only:
            self.path = files.check_open_only(str(path), quota_database=quota_database)
            self._initialize_read_only()
        else:
            self.path = files.prepare(str(path), quota_database=quota_database)
            self._initialize()
        self.cipher = self.keys.for_database(self.database_id)

    # --- database -------------------------------------------------------------------

    def _connect(self):
        files.check_existing(self.path)
        if self.read_only:
            conn = sqlite3.connect(
                Path(self.path).as_uri() + "?mode=ro",
                uri=True,
                timeout=self.timeout,
                isolation_level=None,
            )
        else:
            conn = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        conn.execute(f"PRAGMA busy_timeout={int(self.timeout * 1000)}")
        conn.execute("PRAGMA trusted_schema=OFF")
        return conn

    def _initialize(self):
        try:
            with closing(self._connect()) as conn:
                application = conn.execute("PRAGMA application_id").fetchone()[0]
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                tables = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
                if application not in (0, APPLICATION_ID) or (
                    application == 0 and (version != 0 or tables)
                ):
                    raise StorageUnavailableError("foreign_database")
                if version > SCHEMA_VERSION:
                    raise StorageUnavailableError("unsupported_schema")
                if version == 0 and not self.create:
                    raise StorageUnavailableError("database")  # open-only: never create
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                        raise StorageUnavailableError("database")
                conn.execute("BEGIN IMMEDIATE")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    # One transaction: tables, key binding and header markers commit
                    # together or not at all.
                    for statement in SCHEMA:
                        conn.execute(statement)
                    database_id = os.urandom(16)
                    conn.execute(
                        "INSERT INTO store_meta VALUES (1, ?, ?, ?)",
                        (database_id, self.keys.key_id, self.keys.key_verifier(database_id)),
                    )
                    conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
                    conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                elif version != SCHEMA_VERSION:
                    raise StorageUnavailableError("unsupported_schema")
                self.database_id = self._verify_binding(conn)
                conn.commit()
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise StorageUnavailableError("integrity_check")
            files.check_existing(self.path)
        except StorageError:
            raise
        except (sqlite3.Error, OSError):
            raise StorageUnavailableError("database") from None

    def _initialize_read_only(self):
        try:
            with closing(self._connect()) as conn:
                application = conn.execute("PRAGMA application_id").fetchone()[0]
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if application != APPLICATION_ID:
                    raise StorageUnavailableError(
                        "database" if application == 0 and version == 0 else "foreign_database"
                    )
                if version != SCHEMA_VERSION:
                    raise StorageUnavailableError("unsupported_schema")
                conn.execute("BEGIN")
                self.database_id = self._verify_binding(conn)
                conn.commit()
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise StorageUnavailableError("integrity_check")
        except StorageError:
            raise
        except (sqlite3.Error, OSError):
            raise StorageUnavailableError("database") from None

    def _verify_binding(self, conn):
        """Fail closed unless this database was created under the configured master key."""
        try:
            row = conn.execute(
                "SELECT database_id, key_id, key_verifier FROM store_meta WHERE singleton=1"
            ).fetchone()
        except sqlite3.Error:
            raise StorageUnavailableError("unsupported_schema") from None
        if row is None or type(row[0]) is not bytes or len(row[0]) != 16:
            raise StorageUnavailableError("unsupported_schema")
        database_id, key_id, verifier = row
        expected = self.keys.key_verifier(database_id)
        if not (
            isinstance(verifier, bytes)
            and hmac.compare_digest(verifier, expected)
            and key_id == self.keys.key_id
        ):
            raise StorageKeyError("key_mismatch")
        return database_id

    def _transaction(self, operation, *, write):
        if write and self.read_only:
            raise StorageUnavailableError("read_only")
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    if self._verify_binding(conn) != self.database_id:
                        raise StorageUnavailableError("database_substituted")
                    result = operation(conn)
                    conn.commit()
                    return result
                except BaseException:
                    conn.rollback()
                    raise
        except StorageError:
            raise
        except (sqlite3.Error, OSError):
            raise StorageUnavailableError("database") from None

    # --- validation -----------------------------------------------------------------

    def _check_request(self, principal, category, fingerprint):
        if category not in CATEGORIES:
            raise StorageFormatError("category")
        self.keys.check_fingerprint(principal, fingerprint, category)

    @staticmethod
    def _check_alias(alias):
        if (
            not isinstance(alias, str)
            or not 0 < len(alias) <= 128
            or not set(alias) <= ALIAS_CHARS
            or not alias[0].isalnum()
            or is_reserved_mock_alias(alias)
        ):
            raise StorageFormatError("alias")

    # --- operations -----------------------------------------------------------------

    def put(
        self,
        principal: Principal,
        category: str,
        fingerprint: Fingerprint,
        alias: str,
        payload: StoredCompletion,
    ) -> str:
        """Seal and insert one entry atomically; return its random entry identifier."""
        self._check_request(principal, category, fingerprint)
        self._check_alias(alias)
        if not isinstance(payload, StoredCompletion):
            raise StorageFormatError("payload_invalid")
        plaintext = payload.to_bytes()
        if len(plaintext) > self.max_entry_bytes:
            raise StoragePayloadTooLarge()
        created = self.clock()
        meta = {
            "format": ENVELOPE_VERSION,
            "key_id": self.keys.key_id,
            "id": uuid.uuid4().hex,
            "category": category,
            "principal": principal.digest,
            "fingerprint_version": FINGERPRINT_VERSION,
            "fingerprint": fingerprint.digest,
            "alias": alias,
            "created": created,
            "expires": created + self.ttl[category],
            "payload_version": PAYLOAD_VERSION,
        }

        def reserve(conn):
            # Committed before encrypting: a later failure still counts this encryption.
            row = conn.execute(
                "SELECT encryptions FROM key_usage WHERE key_id=?", (self.keys.key_id,)
            ).fetchone()
            if row is not None and row[0] >= MAX_ENCRYPTIONS_PER_KEY:
                raise StorageUnavailableError("nonce_budget")
            conn.execute(
                "INSERT INTO key_usage (key_id, encryptions) VALUES (?, 1) "
                "ON CONFLICT (key_id) DO UPDATE SET encryptions = encryptions + 1",
                (self.keys.key_id,),
            )

        self._transaction(reserve, write=True)
        nonce, ciphertext = self.cipher.seal(plaintext, meta)
        size = len(nonce) + len(ciphertext)

        def insert(conn):
            now = self.clock()
            conn.execute("DELETE FROM entries WHERE expires <= ?", (now,))
            if conn.execute(
                "SELECT 1 FROM entries WHERE principal=? AND category=? AND fingerprint=?",
                (principal.digest, category, fingerprint.digest),
            ).fetchone():
                raise StorageConflictError()
            used = conn.execute(f"SELECT coalesce(sum({STORED_BYTES}), 0) FROM entries").fetchone()[
                0
            ]
            if used + size > self.budget_bytes:
                raise StorageBudgetExhausted()
            conn.execute(
                "INSERT INTO entries (id, principal, category, fingerprint_version, fingerprint,"
                " alias, created, expires, format, payload_version, key_id, nonce, ciphertext,"
                " size) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    meta["id"],
                    meta["principal"],
                    category,
                    FINGERPRINT_VERSION,
                    meta["fingerprint"],
                    alias,
                    meta["created"],
                    meta["expires"],
                    ENVELOPE_VERSION,
                    PAYLOAD_VERSION,
                    self.keys.key_id,
                    nonce,
                    ciphertext,
                    size,
                ),
            )
            return meta["id"]

        return self._transaction(insert, write=True)

    def get(self, principal: Principal, category: str, fingerprint: Fingerprint):
        """Return ``(alias, payload)`` for this principal's live entry, or raise."""
        self._check_request(principal, category, fingerprint)

        def read(conn):
            return conn.execute(
                "SELECT id, fingerprint_version, alias, created, expires, format,"
                " payload_version, key_id, nonce, ciphertext FROM entries"
                " WHERE principal=? AND category=? AND fingerprint=?",
                (principal.digest, category, fingerprint.digest),
            ).fetchone()

        row = self._transaction(read, write=False)
        if row is None:
            raise StorageEntryNotFound()
        ident, fp_version, alias, created, expires, fmt, payload_version, key_id = row[:8]
        if self.clock() >= expires:
            raise StorageEntryExpired()
        meta = {
            "format": fmt,
            "key_id": key_id,
            "id": ident,
            "category": category,
            "principal": principal.digest,
            "fingerprint_version": fp_version,
            "fingerprint": fingerprint.digest,
            "alias": alias,
            "created": created,
            "expires": expires,
            "payload_version": payload_version,
        }
        plaintext = self.cipher.open(row[8], row[9], meta)
        if payload_version != PAYLOAD_VERSION:
            raise StorageFormatError("payload_version")
        return alias, StoredCompletion.from_bytes(plaintext)

    def exists(self, principal: Principal, category: str, fingerprint: Fingerprint) -> bool:
        """Whether this principal has a live (unexpired) entry; reads no ciphertext.

        Runs a full transaction, so it also re-verifies the key binding and the files.
        """
        self._check_request(principal, category, fingerprint)
        now = self.clock()
        return self._transaction(
            lambda conn: (
                conn.execute(
                    "SELECT 1 FROM entries WHERE principal=? AND category=? AND fingerprint=?"
                    " AND expires > ?",
                    (principal.digest, category, fingerprint.digest, now),
                ).fetchone()
                is not None
            ),
            write=False,
        )

    def available_bytes(self) -> int:
        """Logical budget left once expired entries are pruned (as ``put`` would)."""
        now = self.clock()
        used = self._transaction(
            lambda conn: conn.execute(
                f"SELECT coalesce(sum({STORED_BYTES}), 0) FROM entries WHERE expires > ?", (now,)
            ).fetchone()[0],
            write=False,
        )
        return max(self.budget_bytes - used, 0)

    def delete(self, principal: Principal, category: str, fingerprint: Fingerprint) -> None:
        self._check_request(principal, category, fingerprint)

        def remove(conn):
            return conn.execute(
                "DELETE FROM entries WHERE principal=? AND category=? AND fingerprint=?",
                (principal.digest, category, fingerprint.digest),
            ).rowcount

        if self._transaction(remove, write=True) != 1:
            raise StorageEntryNotFound()

    def cleanup(self) -> int:
        """Delete expired entries (no decryption needed); return how many were removed."""
        now = self.clock()
        return self._transaction(
            lambda conn: conn.execute("DELETE FROM entries WHERE expires <= ?", (now,)).rowcount,
            write=True,
        )

    # --- administration (M07.4) -------------------------------------------------------

    @staticmethod
    def _check_category(category):
        if category not in CATEGORIES:
            raise StorageFormatError("category")

    @staticmethod
    def _check_entry_id(entry_id):
        if (
            not isinstance(entry_id, str)
            or len(entry_id) != 32
            or not set(entry_id) <= (ENTRY_ID_CHARS)
        ):
            raise StorageFormatError("entry_id")

    def list_entries(self, principal: Principal, *, category=None, limit=50) -> list[dict]:
        """Metadata of this principal's entries, newest first, at most ``limit``.

        Never returns ciphertext, plaintext, fingerprints or principals. The alias is the
        stored response alias.
        """
        self.keys.check_principal(principal)
        if category is not None:
            self._check_category(category)
        if type(limit) is not int or not 1 <= limit <= MAX_LIST_ENTRIES:
            raise StorageFormatError("unspecified")
        now = self.clock()
        query = (
            f"SELECT id, category, alias, created, expires, {STORED_BYTES} FROM entries"
            " WHERE principal=?"
        )
        values = [principal.digest]
        if category is not None:
            query += " AND category=?"
            values.append(category)
        query += " ORDER BY created DESC, id LIMIT ?"
        values.append(limit)
        rows = self._transaction(lambda conn: conn.execute(query, values).fetchall(), write=False)
        return [
            {
                "entry_id": ident,
                "category": kind,
                "alias": alias,
                "created": created,
                "expires": expires,
                "expired": now >= expires,
                "size_bytes": size,
            }
            for ident, kind, alias, created, expires, size in rows
        ]

    def delete_entry(self, principal: Principal, category: str, entry_id: str) -> None:
        """Delete one entry of this principal by its random identifier and category.

        Another principal's entry, a wrong category and a missing entry all raise the same
        ``StorageEntryNotFound``, so nothing is disclosed about other principals.
        """
        self.keys.check_principal(principal)
        self._check_category(category)
        self._check_entry_id(entry_id)
        deleted = self._transaction(
            lambda conn: (
                conn.execute(
                    "DELETE FROM entries WHERE id=? AND principal=? AND category=?",
                    (entry_id, principal.digest, category),
                ).rowcount
            ),
            write=True,
        )
        if deleted != 1:
            raise StorageEntryNotFound()

    def purge(self, principal: Principal, category: str, *, confirm: bool = False) -> int:
        """Count (default) or delete every entry of this principal in one category."""
        self.keys.check_principal(principal)
        self._check_category(category)
        if not confirm:
            return self._transaction(
                lambda conn: conn.execute(
                    "SELECT count(*) FROM entries WHERE principal=? AND category=?",
                    (principal.digest, category),
                ).fetchone()[0],
                write=False,
            )
        return self._transaction(
            lambda conn: (
                conn.execute(
                    "DELETE FROM entries WHERE principal=? AND category=?",
                    (principal.digest, category),
                ).rowcount
            ),
            write=True,
        )

    def stats(self) -> dict:
        """Sanitized aggregates only: no principal, fingerprint, alias or identifier."""
        now = self.clock()

        def read(conn):
            counts = dict(conn.execute("SELECT category, count(*) FROM entries GROUP BY category"))
            used, expired = conn.execute(
                f"SELECT coalesce(sum({STORED_BYTES}), 0), coalesce(sum(expires <= ?), 0)"
                " FROM entries",
                (now,),
            ).fetchone()
            row = conn.execute(
                "SELECT encryptions FROM key_usage WHERE key_id=?", (self.keys.key_id,)
            ).fetchone()
            return counts, used, expired, row[0] if row else 0

        counts, used, expired, encryptions = self._transaction(read, write=False)
        return {
            "schema_version": SCHEMA_VERSION,
            "entries": {category: counts.get(category, 0) for category in CATEGORIES},
            "expired_pending_cleanup": expired,
            "logical_bytes": used,
            "budget_bytes": self.budget_bytes,
            "max_entry_bytes": self.max_entry_bytes,
            "encryptions_used": encryptions,
            "encryption_limit": MAX_ENCRYPTIONS_PER_KEY,
        }
