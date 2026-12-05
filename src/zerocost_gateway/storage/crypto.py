"""Keys, principals, keyed fingerprints and the authenticated encryption envelope (M07.2).

Primitives come from the maintained ``cryptography`` library only. Nothing here is a
custom algorithm:

- **Master key:** at least 256 bits of random material, supplied by the operator as
  ``zgk1_<base64url, no padding>``. It is never derived from a password or the gateway
  key, never generated at startup and never persisted.
- **Subkeys:** derived with HKDF-SHA256 and a distinct ``info`` label per purpose:
  principal, one fingerprint key per category, key identifier, key verification, and an
  AEAD root. Each database then gets its own AES-256-GCM key, derived from the AEAD root
  and the database's random 128-bit identifier, so independent stores never share an
  encryption key or its nonce budget.
- **Key binding:** a database stores ``HMAC(key-check subkey, database id)``. Opening it
  under another master key fails before any read, write or cleanup.
- **Payloads:** AES-256-GCM with a fresh 96-bit random nonce for every encryption.
  Security-relevant metadata is authenticated as associated data. Random nonces make a
  collision improbable, not impossible: uniqueness is probabilistic, and the repository
  caps encryptions per database key (see ``repository.MAX_ENCRYPTIONS_PER_KEY``).
- **Fingerprints and principals:** HMAC-SHA256 over an unambiguous length-prefixed
  encoding, with domain separation.

Nothing in this module logs. Key material is held only in memory: Python cannot
guarantee that it is erased.
"""

import base64
import hmac
import os
import re
import struct
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from zerocost_gateway.storage.errors import (
    StorageFormatError,
    StorageIntegrityError,
    StorageKeyError,
)

KEY_PREFIX = "zgk1_"
KEY_PATTERN = re.compile(r"zgk1_[A-Za-z0-9_-]{43,86}")
MIN_KEY_BYTES, MAX_KEY_BYTES = 32, 64
ENVELOPE_VERSION = 1
FINGERPRINT_VERSION = 1
NONCE_BYTES = 12
TAG_BYTES = 16
MAX_FINGERPRINT_INPUT_BYTES = 1024 * 1024
CATEGORIES = ("recording", "exact_cache")
HKDF_SALT = b"zerocost-protected-storage-v1"
DATABASE_ID_BYTES = 16


def _encode(*fields: bytes) -> bytes:
    """Unambiguous framing: each field is a 4-byte big-endian length, then its bytes."""
    out = bytearray()
    for item in fields:
        if not isinstance(item, bytes):
            raise StorageFormatError("unspecified")
        out += struct.pack(">I", len(item)) + item
    return bytes(out)


def _derive(master: bytes, label: str, context: bytes = b"") -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=HKDF_SALT,
        info=_encode(b"zerocost-storage", label.encode(), context),
    ).derive(master)


def parse_master_key(text) -> bytes:
    """Strictly parse ``zgk1_<base64url>``; reject anything ambiguous. Never echo the value."""
    if text is None or text == "":
        raise StorageKeyError("missing")
    if not isinstance(text, str) or not KEY_PATTERN.fullmatch(text):
        raise StorageKeyError("encoding")
    body = text[len(KEY_PREFIX) :]
    try:
        raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
    except ValueError:
        raise StorageKeyError("encoding") from None
    if base64.urlsafe_b64encode(raw).rstrip(b"=").decode() != body:
        raise StorageKeyError("encoding")  # non-canonical encoding
    if not MIN_KEY_BYTES <= len(raw) <= MAX_KEY_BYTES:
        raise StorageKeyError("length")
    if len(set(raw)) < 8:
        raise StorageKeyError("weak")  # obviously non-random material (e.g. repeated bytes)
    return raw


def generate_master_key() -> str:
    """A new 256-bit key from the OS CSPRNG, for the operator to store securely."""
    return KEY_PREFIX + base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()


@dataclass(frozen=True)
class Principal:
    """An opaque storage principal; build it only from an already authenticated identity."""

    digest: bytes = field(repr=False)
    key_id: str


@dataclass(frozen=True)
class Fingerprint:
    category: str
    digest: bytes = field(repr=False)
    key_id: str
    version: int = FINGERPRINT_VERSION


class StorageKeys:
    """Derived subkeys for one master key. ``repr`` reveals only the key identifier."""

    def __init__(self, master: bytes):
        if not isinstance(master, bytes) or not MIN_KEY_BYTES <= len(master) <= MAX_KEY_BYTES:
            raise StorageKeyError("length")
        self._aead_root = _derive(master, "aead-root/v1")
        self._key_check = _derive(master, "key-check/hmac-sha256/v1")
        self._principal = _derive(master, "principal/hmac-sha256/v1")
        self._fingerprint = {c: _derive(master, f"fingerprint/{c}/v1") for c in CATEGORIES}
        # Non-secret identifier for detecting a changed key; not usable to recover the key.
        self.key_id = _derive(master, "key-id/v1")[:8].hex()

    @classmethod
    def from_setting(cls, secret) -> "StorageKeys":
        value = secret.get_secret_value() if secret is not None else None
        return cls(parse_master_key(value))

    def __repr__(self):
        return f"StorageKeys(key_id={self.key_id!r})"

    def principal_for_authenticated_bearer(self, bearer: str) -> Principal:
        """Map an *already authenticated* gateway bearer to a stable opaque principal.

        The raw bearer is never stored: only a keyed HMAC of it. All clients sharing one
        gateway key are one principal (one trust domain).
        """
        if not isinstance(bearer, str) or not bearer:
            raise StorageFormatError("principal")
        digest = hmac.digest(
            self._principal, _encode(b"zerocost-principal-v1", bearer.encode()), "sha256"
        )
        return Principal(digest, self.key_id)

    def fingerprint(self, principal: Principal, category: str, canonical: bytes) -> Fingerprint:
        """Keyed, versioned fingerprint of caller-defined canonical bytes.

        No request normalization happens here: callers (M07.4) must supply an exact,
        documented canonical encoding. Only ``bytes`` are accepted (a ``str`` would be an
        ambiguous encoding), and the size is bounded before hashing.
        """
        self._check_principal(principal)
        if category not in CATEGORIES:
            raise StorageFormatError("category")
        if type(canonical) is not bytes or not 0 < len(canonical) <= MAX_FINGERPRINT_INPUT_BYTES:
            raise StorageFormatError("fingerprint_input")
        message = _encode(
            b"zerocost-fingerprint",
            str(FINGERPRINT_VERSION).encode(),
            category.encode(),
            principal.digest,
            canonical,
        )
        digest = hmac.digest(self._fingerprint[category], message, "sha256")
        return Fingerprint(category, digest, self.key_id)

    def check_principal(self, principal) -> None:
        """Refuse anything but a principal derived under this master key."""
        self._check_principal(principal)

    def _check_principal(self, principal):
        if not isinstance(principal, Principal) or len(principal.digest) != 32:
            raise StorageFormatError("principal")
        if principal.key_id != self.key_id:
            raise StorageKeyError("key_mismatch")

    def check_fingerprint(self, principal, fingerprint, category):
        self._check_principal(principal)
        if (
            not isinstance(fingerprint, Fingerprint)
            or fingerprint.category != category
            or fingerprint.version != FINGERPRINT_VERSION
            or len(fingerprint.digest) != 32
        ):
            raise StorageFormatError("category")
        if fingerprint.key_id != self.key_id:
            raise StorageKeyError("key_mismatch")

    def key_verifier(self, database_id: bytes) -> bytes:
        """Authenticated proof that a database was created under this master key."""
        _check_database_id(database_id)
        message = _encode(b"zerocost-storage-key-check", b"1", database_id)
        return hmac.digest(self._key_check, message, "sha256")

    def for_database(self, database_id: bytes) -> "DatabaseCipher":
        """The AES-256-GCM key of one database: never shared with another database."""
        _check_database_id(database_id)
        key = _derive(self._aead_root, "aead/aes-256-gcm/v1", database_id)
        return DatabaseCipher(AESGCM(key), self.key_id)


def _check_database_id(database_id):
    if type(database_id) is not bytes or len(database_id) != DATABASE_ID_BYTES:
        raise StorageFormatError("unspecified")


class DatabaseCipher:
    """AES-256-GCM sealing for one database; ``repr`` reveals only the key identifier."""

    def __init__(self, aead: AESGCM, key_id: str):
        self._aead, self.key_id = aead, key_id

    def __repr__(self):
        return f"DatabaseCipher(key_id={self.key_id!r})"

    @staticmethod
    def associated_data(meta: dict) -> bytes:
        """Every security-relevant field of a row, bound into the authentication tag."""
        return _encode(
            b"zerocost-envelope",
            str(meta["format"]).encode(),
            meta["key_id"].encode(),
            meta["id"].encode(),
            meta["category"].encode(),
            meta["principal"],
            str(meta["fingerprint_version"]).encode(),
            meta["fingerprint"],
            meta["alias"].encode(),
            str(meta["created"]).encode(),
            str(meta["expires"]).encode(),
            str(meta["payload_version"]).encode(),
        )

    def seal(self, plaintext: bytes, meta: dict) -> tuple[bytes, bytes]:
        if meta["format"] != ENVELOPE_VERSION or meta["key_id"] != self.key_id:
            raise StorageFormatError("envelope_version")
        nonce = os.urandom(NONCE_BYTES)  # fresh random nonce for every encryption
        return nonce, self._aead.encrypt(nonce, plaintext, self.associated_data(meta))

    def open(self, nonce: bytes, ciphertext: bytes, meta: dict) -> bytes:
        if meta["format"] != ENVELOPE_VERSION:
            raise StorageFormatError("envelope_version")
        if meta["key_id"] != self.key_id:
            raise StorageKeyError("key_mismatch")
        if (
            not isinstance(nonce, bytes)
            or len(nonce) != NONCE_BYTES
            or not isinstance(ciphertext, bytes)
            or len(ciphertext) < TAG_BYTES
        ):
            raise StorageIntegrityError()
        try:
            # All or nothing: GCM verifies the tag before releasing any plaintext.
            return self._aead.decrypt(nonce, ciphertext, self.associated_data(meta))
        except InvalidTag:
            raise StorageIntegrityError() from None
