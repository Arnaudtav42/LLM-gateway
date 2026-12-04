"""M07.2: the protected storage repository, end to end on temporary SQLite files.

Synthetic keys, principals and payloads only. The store is not wired into requests.
These tests pin isolation, integrity, bounds, filesystem safety and the unchanged
mock, replay, record and live behaviour.
"""

import base64
import hashlib
import os
import sqlite3
import stat
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from zerocost_gateway.core.service import build_service
from zerocost_gateway.main import create_app
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage import repository as repo_module
from zerocost_gateway.storage.config import open_protected_store, validate_storage_settings
from zerocost_gateway.storage.crypto import StorageKeys, parse_master_key
from zerocost_gateway.storage.errors import (
    StorageBudgetExhausted,
    StorageConflictError,
    StorageDisabledError,
    StorageEntryExpired,
    StorageEntryNotFound,
    StorageFormatError,
    StorageIntegrityError,
    StorageKeyError,
    StoragePayloadTooLarge,
    StorageUnavailableError,
)
from zerocost_gateway.storage.payload import StoredCompletion
from zerocost_gateway.storage.repository import MAX_ENCRYPTIONS_PER_KEY, ProtectedStore


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


KEY_A, KEY_B = encode(bytes(range(32))), encode(bytes(range(100, 132)))
BEARER_A, BEARER_B = "synthetic-bearer-secret-alpha", "synthetic-bearer-secret-bravo"
MARKER = "SYNTHETIC-PLAINTEXT-MARKER-7f3a"
CANONICAL = b"SYNTHETIC-CANONICAL-INPUT-91c2"
T0 = 1_800_000_000


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


@pytest.fixture
def clock():
    return Clock()


def keys(text=KEY_A):
    return StorageKeys(parse_master_key(text))


def make_store(base, clock, key=KEY_A, **options):
    return ProtectedStore(base / "store" / "protected.sqlite3", keys(key), clock=clock, **options)


def payload(content=MARKER, finish="stop"):
    return StoredCompletion(
        content=content,
        finish_reason=finish,
        usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    )


def entry(store, bearer=BEARER_A, category="exact_cache", canonical=CANONICAL):
    principal = store.keys.principal_for_authenticated_bearer(bearer)
    return principal, store.keys.fingerprint(principal, category, canonical)


def raw_files(path):
    data = b""
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(path) + suffix)
        if candidate.exists():
            data += candidate.read_bytes()
    return data


def rows(store, sql="SELECT count(*) FROM entries"):
    with sqlite3.connect(store.path) as db:
        return db.execute(sql).fetchall()


# --- protection ---------------------------------------------------------------------


def test_round_trip_and_restart(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    entry_id = store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    assert len(entry_id) == 32 and set(entry_id) <= set("0123456789abcdef")
    assert store.get(principal, "exact_cache", fp) == ("smoke-groq", payload())
    restarted = make_store(base, clock)  # new process: same path and key
    principal2, fp2 = entry(restarted)
    assert restarted.get(principal2, "exact_cache", fp2) == ("smoke-groq", payload())


def test_no_plaintext_or_secret_in_database_wal_or_shm(base, clock):
    store = make_store(base, clock)
    holder = sqlite3.connect(store.path)  # keeps the WAL from being checkpointed away
    holder.execute("SELECT count(*) FROM entries").fetchall()
    try:
        for category in ("exact_cache", "recording"):
            principal, fp = entry(store, category=category)
            store.put(principal, category, fp, "smoke-groq", payload())
        assert Path(store.path + "-wal").stat().st_size > 0
        data = raw_files(store.path)
        forbidden = [
            MARKER.encode(),
            BEARER_A.encode(),
            hashlib.sha256(BEARER_A.encode()).digest(),
            CANONICAL,
            KEY_A.encode(),
            KEY_A[5:].encode(),
            bytes(range(32)),
        ]
        assert not [item for item in forbidden if item in data]
        assert b"smoke-groq" in data  # the alias is documented as plaintext metadata
    finally:
        holder.close()


def test_identical_plaintext_is_stored_as_different_ciphertext(base, clock):
    store = make_store(base, clock)
    for canonical in (b"one", b"two"):
        principal, fp = entry(store, canonical=canonical)
        store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    (a, na), (b, nb) = rows(store, "SELECT ciphertext, nonce FROM entries")
    assert a != b and na != nb


@pytest.mark.parametrize(
    "column, value",
    [
        ("ciphertext", None),  # one flipped byte (set below)
        ("alias", "smoke-gemini"),
        ("expires", T0 + 10**6),
        ("created", T0 - 1),
        ("payload_version", 1),  # unchanged control: still valid
        ("id", "b" * 32),
        ("key_id", None),
    ],
)
def test_tampered_rows_are_rejected(base, clock, column, value):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    with sqlite3.connect(store.path) as db:
        if column == "ciphertext":
            (blob,) = db.execute("SELECT ciphertext FROM entries").fetchone()
            value = bytes([blob[0] ^ 1]) + blob[1:]
        if column == "key_id":
            value = "0" * 16
        db.execute(f"UPDATE entries SET {column}=?", (value,))
    if column == "payload_version":
        assert store.get(principal, "exact_cache", fp)[1] == payload()
        return
    expected = StorageKeyError if column == "key_id" else StorageIntegrityError
    with pytest.raises(expected):
        store.get(principal, "exact_cache", fp)


def test_ciphertext_swapped_between_records_is_rejected(base, clock):
    store = make_store(base, clock)
    entries = []
    for canonical in (b"first", b"second"):
        principal, fp = entry(store, canonical=canonical)
        store.put(principal, "exact_cache", fp, "smoke-groq", payload(canonical.decode()))
        entries.append((principal, fp))
    with sqlite3.connect(store.path) as db:
        (i1, n1, c1), (i2, n2, c2) = db.execute(
            "SELECT id, nonce, ciphertext FROM entries ORDER BY rowid"
        ).fetchall()
        db.execute("UPDATE entries SET nonce=?, ciphertext=? WHERE id=?", (n2, c2, i1))
        db.execute("UPDATE entries SET nonce=?, ciphertext=? WHERE id=?", (n1, c1, i2))
    for principal, fp in entries:
        with pytest.raises(StorageIntegrityError):
            store.get(principal, "exact_cache", fp)


def test_unsupported_envelope_version_in_a_row_is_rejected(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE entries SET format=2")
    with pytest.raises(StorageFormatError) as error:
        store.get(principal, "exact_cache", fp)
    assert error.value.reason == "envelope_version"


# --- isolation ----------------------------------------------------------------------


def test_principals_cannot_read_or_delete_each_others_entries(base, clock):
    store = make_store(base, clock)
    a, fa = entry(store, BEARER_A)
    b, fb = entry(store, BEARER_B)
    assert fa.digest != fb.digest  # same canonical bytes, distinct principals
    store.put(a, "exact_cache", fa, "smoke-groq", payload("alpha"))
    store.put(b, "exact_cache", fb, "smoke-groq", payload("bravo"))
    # B presenting A's fingerprint: indistinguishable from a missing entry.
    with pytest.raises(StorageEntryNotFound) as foreign:
        store.get(b, "exact_cache", fa)
    with pytest.raises(StorageEntryNotFound) as missing:
        store.get(b, "exact_cache", store.keys.fingerprint(b, "exact_cache", b"absent"))
    assert (foreign.value.code, foreign.value.message, foreign.value.status) == (
        missing.value.code,
        missing.value.message,
        missing.value.status,
    )
    with pytest.raises(StorageEntryNotFound):
        store.delete(b, "exact_cache", fa)
    assert store.get(a, "exact_cache", fa)[1].content == "alpha"
    store.delete(a, "exact_cache", fa)
    with pytest.raises(StorageEntryNotFound):
        store.get(a, "exact_cache", fa)
    assert store.get(b, "exact_cache", fb)[1].content == "bravo"


def test_recording_and_cache_namespaces_are_distinct(base, clock):
    store = make_store(base, clock)
    principal, cache_fp = entry(store, category="exact_cache")
    _, record_fp = entry(store, category="recording")
    assert cache_fp.digest != record_fp.digest
    with pytest.raises(StorageFormatError):
        store.put(principal, "recording", cache_fp, "smoke-groq", payload())
    with pytest.raises(StorageFormatError):
        store.get(principal, "exact_cache", record_fp)
    store.put(principal, "exact_cache", cache_fp, "smoke-groq", payload("cache"))
    store.put(principal, "recording", record_fp, "smoke-groq", payload("record"))
    assert store.get(principal, "recording", record_fp)[1].content == "record"


def test_principal_rows_hold_only_keyed_digests(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    ((stored,),) = rows(store, "SELECT principal FROM entries")
    assert stored == principal.digest
    assert stored != hashlib.sha256(BEARER_A.encode()).digest()


def test_duplicate_entry_conflicts_but_expired_one_is_replaced(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload("first"))
    with pytest.raises(StorageConflictError):
        store.put(principal, "exact_cache", fp, "smoke-groq", payload("second"))
    clock.now += 3600
    store.put(principal, "exact_cache", fp, "smoke-groq", payload("third"))
    assert store.get(principal, "exact_cache", fp)[1].content == "third"


# --- key handling -------------------------------------------------------------------


def storage_settings(base, **changes):
    values = {
        "storage_enabled": True,
        "storage_database": str(base / "store" / "protected.sqlite3"),
        "storage_key": SecretStr(KEY_A),
        "quota_database": str(base / "quota.sqlite3"),
    }
    values.update(changes)
    return Settings(_env_file=None, **values)


@pytest.mark.parametrize(
    "key, reason",
    [(None, "missing"), ("not-a-key", "encoding"), (encode(bytes(range(16))), "encoding")],
)
def test_enabled_storage_fails_closed_on_missing_or_invalid_key(base, key, reason):
    settings = storage_settings(base, storage_key=SecretStr(key) if key else None)
    for action in (build_service, open_protected_store, create_app):
        with pytest.raises(StorageKeyError) as error:
            action(settings)
        assert error.value.reason == reason
    assert not (base / "store").exists()


def test_invalid_key_length_is_rejected(base):
    with pytest.raises(StorageKeyError):
        StorageKeys(bytes(range(31)))


def test_disabled_storage_needs_no_key_and_creates_nothing(base):
    settings = storage_settings(base, storage_enabled=False, storage_key=None)
    assert validate_storage_settings(settings) is None
    build_service(settings)
    with pytest.raises(StorageDisabledError):
        open_protected_store(settings)
    assert not (base / "store").exists() and list(base.iterdir()) == []


def test_enabled_storage_is_validated_at_startup_without_creating_files(base):
    service = build_service(storage_settings(base))
    assert service is not None and not (base / "store").exists()


def test_wrong_master_key_fails_closed_before_any_read_write_or_cleanup(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "recording", *entry(store, category="recording")[1:], "a", payload())
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    path = Path(store.path)
    before_rows = rows(store, "SELECT * FROM entries ORDER BY id")
    before_meta = rows(store, "SELECT * FROM store_meta")
    with pytest.raises(StorageKeyError) as error:
        make_store(base, clock, key=KEY_B)  # refused at open: no store object exists
    assert error.value.reason == "key_mismatch"
    assert str(error.value) == "key_mismatch" and KEY_B not in repr(error.value)
    clock.now += 10**7  # even long after expiry, the wrong key deletes nothing
    for _ in range(2):
        with pytest.raises(StorageKeyError):
            make_store(base, clock, key=KEY_B)
    # Nothing erased, overwritten or re-keyed; no second key namespace was created.
    assert rows(store, "SELECT * FROM entries ORDER BY id") == before_rows
    assert rows(store, "SELECT * FROM store_meta") == before_meta
    assert rows(store, "SELECT key_id, encryptions FROM key_usage") == [(store.keys.key_id, 2)]
    assert path.exists()
    # The right key still opens it and reads its entries (after the clock rollback).
    clock.now = T0
    assert make_store(base, clock).get(principal, "exact_cache", fp)[1] == payload()


def test_key_binding_is_authenticated_not_just_an_identifier(base, clock):
    """Forging the stored key identifier cannot make another key acceptable."""
    store = make_store(base, clock)
    other = keys(KEY_B)
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE store_meta SET key_id=?", (other.key_id,))
    with pytest.raises(StorageKeyError):
        make_store(base, clock, key=KEY_B)  # the verifier is an HMAC under key A
    with pytest.raises(StorageKeyError):
        make_store(base, clock, key=KEY_A)  # tampered binding: refused for the right key too
    with sqlite3.connect(store.path) as db:
        db.execute("UPDATE store_meta SET key_id=?", (store.keys.key_id,))
        db.execute("UPDATE store_meta SET key_verifier=?", (b"\x00" * 32,))
    with pytest.raises(StorageKeyError):
        make_store(base, clock)
    with sqlite3.connect(store.path) as db:
        db.execute("DELETE FROM store_meta")
    with pytest.raises(StorageUnavailableError) as error:
        make_store(base, clock)  # a missing binding is never recreated
    assert error.value.reason == "unsupported_schema"


def test_key_change_while_open_is_detected_per_transaction(base, clock):
    """An open store refuses work once the file is bound to another key (substitution)."""
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    elsewhere = base / "other"
    foreign = ProtectedStore(elsewhere / "protected.sqlite3", keys(KEY_B), clock=clock)
    Path(foreign.path).replace(store.path)  # another key's database at the same path
    recording_fp = entry(store, category="recording")[1]
    for operation in (
        lambda: store.get(principal, "exact_cache", fp),
        lambda: store.put(principal, "recording", recording_fp, "smoke-groq", payload()),
        lambda: store.delete(principal, "exact_cache", fp),
        store.cleanup,
        store.stats,
    ):
        with pytest.raises(StorageKeyError):
            operation()
    assert rows(store, "SELECT count(*), (SELECT count(*) FROM key_usage) FROM entries") == [
        (0, 0)
    ]  # the refused put reserved nothing in the substituted database


def test_same_key_database_substitution_is_detected(base, clock):
    """Another database created under the same key is a different database: refused."""
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    twin = ProtectedStore(base / "twin" / "protected.sqlite3", keys(KEY_A), clock=clock)
    assert twin.database_id != store.database_id
    Path(twin.path).replace(store.path)
    with pytest.raises(StorageUnavailableError) as error:
        store.get(principal, "exact_cache", fp)
    assert error.value.reason == "database_substituted"


def test_changed_gateway_key_cannot_reach_an_old_principals_entries(base, clock):
    """Principals depend on the master key and the bearer only: stable across restarts."""
    store = make_store(base, clock)
    principal, fp = entry(store, bearer=BEARER_A)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    restarted = make_store(base, clock)  # a restart re-derives the same principal
    assert restarted.keys.principal_for_authenticated_bearer(BEARER_A) == principal
    assert restarted.get(*entry(restarted, bearer=BEARER_A)[:1], "exact_cache", fp)
    rotated, rotated_fp = entry(restarted, bearer=BEARER_B)  # a new gateway key
    assert rotated != principal
    with pytest.raises(StorageEntryNotFound):
        restarted.get(rotated, "exact_cache", rotated_fp)
    with pytest.raises(StorageEntryNotFound):
        restarted.delete(rotated, "exact_cache", rotated_fp)
    with pytest.raises(StorageEntryNotFound):
        restarted.get(rotated, "exact_cache", fp)  # even holding the old fingerprint
    assert rows(store) == [(1,)]  # the old entry is untouched until its expiry


def test_principal_of_another_master_key_is_refused(base, clock):
    store = make_store(base, clock)
    foreign = keys(KEY_B).principal_for_authenticated_bearer(BEARER_A)
    foreign_fp = keys(KEY_B).fingerprint(foreign, "exact_cache", CANONICAL)
    with pytest.raises(StorageKeyError):
        store.get(foreign, "exact_cache", foreign_fp)


# --- encryption lifetime ------------------------------------------------------------


def test_databases_sharing_a_master_key_have_independent_keys_and_counters(base, clock):
    first = make_store(base, clock)
    second = ProtectedStore(base / "second" / "protected.sqlite3", keys(KEY_A), clock=clock)
    assert first.database_id != second.database_id
    principal, fp = entry(first)
    first.put(principal, "exact_cache", fp, "smoke-groq", payload())
    assert first.stats()["encryptions_used"] == 1 and second.stats()["encryptions_used"] == 0
    # A row copied into the other database does not decrypt there (distinct AEAD keys).
    with sqlite3.connect(first.path) as db:
        row = db.execute("SELECT * FROM entries").fetchone()
    with sqlite3.connect(second.path) as db:
        db.execute(f"INSERT INTO entries VALUES ({','.join('?' * len(row))})", row)
    with pytest.raises(StorageIntegrityError):
        second.get(principal, "exact_cache", fp)


def test_encryption_counter_persists_across_restarts_and_store_instances(base, clock):
    store = make_store(base, clock)
    principal = store.keys.principal_for_authenticated_bearer(BEARER_A)
    for index, instance in enumerate([store, make_store(base, clock), make_store(base, clock)]):
        fp = instance.keys.fingerprint(principal, "exact_cache", b"%d" % index)
        instance.put(principal, "exact_cache", fp, "smoke-groq", payload())
    clock.now += 10**7
    assert store.cleanup() == 3  # deleting entries never gives encryptions back
    assert make_store(base, clock).stats()["encryptions_used"] == 3


def test_every_encryption_attempt_is_counted_even_when_the_write_fails(base, clock):
    store = make_store(base, clock, budget_bytes=200)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    with pytest.raises(StorageConflictError):
        store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    other = store.keys.fingerprint(principal, "exact_cache", b"other")
    with pytest.raises(StorageBudgetExhausted):
        store.put(principal, "exact_cache", other, "smoke-groq", payload("y" * 300))
    assert rows(store) == [(1,)] and store.stats()["encryptions_used"] == 3


def test_concurrent_writers_never_under_count_encryptions(base, clock):
    make_store(base, clock)
    errors = []

    def writer(worker):
        store = make_store(base, clock)
        principal = store.keys.principal_for_authenticated_bearer(f"bearer-{worker}")
        for index in range(10):
            fp = store.keys.fingerprint(principal, "exact_cache", b"%d" % index)
            try:
                store.put(principal, "exact_cache", fp, "smoke-groq", payload())
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(type(exc).__name__)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    store = make_store(base, clock)
    assert rows(store) == [(60,)] and store.stats()["encryptions_used"] == 60


# --- retention and bounds -----------------------------------------------------------


def test_expiry_cleanup_and_category_retention(base, clock):
    store = make_store(base, clock)
    principal, cache_fp = entry(store, category="exact_cache")
    _, record_fp = entry(store, category="recording")
    store.put(principal, "exact_cache", cache_fp, "smoke-groq", payload())
    store.put(principal, "recording", record_fp, "smoke-groq", payload())
    clock.now = T0 + 3599
    assert store.get(principal, "exact_cache", cache_fp)[1] == payload()
    clock.now = T0 + 3600
    with pytest.raises(StorageEntryExpired):
        store.get(principal, "exact_cache", cache_fp)
    assert store.stats()["expired_pending_cleanup"] == 1
    assert store.cleanup() == 1
    with pytest.raises(StorageEntryNotFound):
        store.get(principal, "exact_cache", cache_fp)
    assert store.get(principal, "recording", record_fp)[1] == payload()
    clock.now = T0 + 604800
    with pytest.raises(StorageEntryExpired):
        store.get(principal, "recording", record_fp)
    assert store.cleanup() == 1 and store.stats()["entries"] == {"recording": 0, "exact_cache": 0}


def test_maximum_entry_size(base, clock):
    store = make_store(base, clock, max_entry_bytes=1024)
    principal, fp = entry(store)
    with pytest.raises(StoragePayloadTooLarge):
        store.put(principal, "exact_cache", fp, "smoke-groq", payload("x" * 1024))
    store.put(principal, "exact_cache", fp, "smoke-groq", payload("x" * 900))
    assert rows(store) == [(1,)]


def test_global_budget_rejects_writes_and_never_evicts_unexpired_entries(base, clock):
    store = make_store(base, clock, budget_bytes=600)
    principal = store.keys.principal_for_authenticated_bearer(BEARER_A)
    stored = 0
    with pytest.raises(StorageBudgetExhausted):
        for index in range(100):
            fp = store.keys.fingerprint(principal, "recording", b"r%d" % index)
            store.put(principal, "recording", fp, "smoke-groq", payload("y" * 100))
            stored += 1
    stats = store.stats()
    assert stored >= 1 and stats["entries"]["recording"] == stored
    assert stats["logical_bytes"] <= 600
    clock.now = T0 + 604800  # once expired, the space is reclaimed inside the write
    fp = store.keys.fingerprint(principal, "recording", b"after-expiry")
    store.put(principal, "recording", fp, "smoke-groq", payload("y" * 100))
    assert store.stats()["entries"]["recording"] == 1


def test_concurrent_writers_cannot_exceed_the_budget(base, clock):
    make_store(base, clock)  # initialize once
    budget = 2000
    sizes, errors = [], []

    def writer(worker):
        store = make_store(base, clock, budget_bytes=budget)
        principal = store.keys.principal_for_authenticated_bearer(f"bearer-{worker}")
        for index in range(15):
            fp = store.keys.fingerprint(principal, "exact_cache", b"%d-%d" % (worker, index))
            try:
                store.put(principal, "exact_cache", fp, "smoke-groq", payload("z" * 60))
                sizes.append(1)
            except StorageBudgetExhausted:
                pass
            except Exception as exc:  # pragma: no cover - reported below
                errors.append(type(exc).__name__)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    ((count, used),) = rows(make_store(base, clock), "SELECT count(*), sum(size) FROM entries")
    assert count == len(sizes) and 0 < used <= budget


def test_failed_write_leaves_no_partial_record(base, clock, monkeypatch):
    store = make_store(base, clock)
    principal, fp = entry(store)
    first = store.put(principal, "exact_cache", fp, "smoke-groq", payload())

    class Collide:
        hex = first  # the primary key collides after key_usage was already updated

    monkeypatch.setattr(repo_module.uuid, "uuid4", lambda: Collide)
    other = store.keys.fingerprint(principal, "exact_cache", b"other")
    with pytest.raises(StorageUnavailableError):
        store.put(principal, "exact_cache", other, "smoke-groq", payload())
    # The failed write reserved (and so counted) its encryption before sealing.
    assert rows(store, "SELECT count(*), (SELECT encryptions FROM key_usage) FROM entries") == [
        (1, 2)
    ]


def test_nonce_budget_per_key_is_enforced(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    with sqlite3.connect(store.path) as db:
        db.execute(
            "INSERT INTO key_usage VALUES (?, ?)", (store.keys.key_id, MAX_ENCRYPTIONS_PER_KEY)
        )
    with pytest.raises(StorageUnavailableError) as error:
        store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    assert error.value.reason == "nonce_budget" and rows(store) == [(0,)]


@pytest.mark.parametrize("alias", ["", "../escape", "a/b", "mock-text", "MOCK-x", "-x", "x" * 129])
def test_aliases_are_validated_and_never_mock(base, clock, alias):
    store = make_store(base, clock)
    principal, fp = entry(store)
    with pytest.raises(StorageFormatError):
        store.put(principal, "exact_cache", fp, alias, payload())


def test_payload_contract_is_narrow():
    with pytest.raises(Exception):
        StoredCompletion(content="x", finish_reason="tool_calls")
    with pytest.raises(Exception):
        StoredCompletion.model_validate(
            {"content": "x", "finish_reason": "stop", "tool_calls": [{"id": "c"}]}
        )
    with pytest.raises(Exception):
        StoredCompletion.model_validate(
            {"content": "x", "finish_reason": "stop", "thought_signature": "s"}
        )
    with pytest.raises(StorageFormatError):
        StoredCompletion.from_bytes(b'{"version":2,"content":"x","finish_reason":"stop"}')
    with pytest.raises(StorageFormatError):
        StoredCompletion.from_bytes(b"\xff")


def test_stats_are_sanitized(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    stats = store.stats()
    assert set(stats) == {
        "schema_version",
        "entries",
        "expired_pending_cleanup",
        "logical_bytes",
        "budget_bytes",
        "max_entry_bytes",
        "encryptions_used",
        "encryption_limit",
    }
    assert stats["encryptions_used"] == 1 and stats["encryption_limit"] == MAX_ENCRYPTIONS_PER_KEY
    assert "smoke-groq" not in repr(stats) and principal.digest.hex() not in repr(stats)


# --- filesystem and database ------------------------------------------------------


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


def test_created_files_are_owner_only_including_sidecars(base, clock):
    store = make_store(base, clock)
    holder = sqlite3.connect(store.path)
    holder.execute("SELECT count(*) FROM entries").fetchall()  # opens the file and WAL
    try:
        principal, fp = entry(store)
        store.put(principal, "exact_cache", fp, "smoke-groq", payload())
        assert mode(base / "store") == 0o700
        for suffix in ("", "-wal", "-shm"):
            path = store.path + suffix
            assert os.path.exists(path) and mode(path) & 0o077 == 0, suffix
    finally:
        holder.close()


@pytest.mark.parametrize(
    "path",
    ["relative/protected.sqlite3", "/x/../y/protected.sqlite3", "/tmp/protected.db", "", "a\x00b"],
)
def test_unsafe_paths_are_rejected(path, clock):
    with pytest.raises(StorageUnavailableError) as error:
        ProtectedStore(path, keys(), clock=clock)
    assert error.value.reason == "unsafe_path"


def test_symlinks_are_refused_and_never_followed(base, clock):
    real = base / "real"
    real.mkdir(mode=0o700)
    (base / "link").symlink_to(real)
    with pytest.raises(StorageUnavailableError):
        ProtectedStore(base / "link" / "protected.sqlite3", keys(), clock=clock)
    store_dir = base / "store"
    store_dir.mkdir(mode=0o700)
    target = base / "victim.sqlite3"
    target.write_bytes(b"untouched")
    (store_dir / "protected.sqlite3").symlink_to(target)
    with pytest.raises(StorageUnavailableError):
        make_store(base, clock)
    assert target.read_bytes() == b"untouched"


def test_symlinked_sidecar_is_refused(base, clock):
    store = make_store(base, clock)
    Path(store.path + "-wal").unlink(missing_ok=True)
    Path(store.path + "-wal").symlink_to(base / "elsewhere")
    with pytest.raises(StorageUnavailableError):
        make_store(base, clock)


@pytest.mark.parametrize("target", ["directory", "database", "sidecar"])
def test_permissive_permissions_are_refused_not_repaired(base, clock, target):
    store = make_store(base, clock)
    path = {
        "directory": base / "store",
        "database": Path(store.path),
        "sidecar": Path(store.path + "-journal"),
    }[target]
    if target == "sidecar":
        path.write_bytes(b"")
    loose = 0o755 if target == "directory" else 0o644
    os.chmod(path, loose)
    with pytest.raises(StorageUnavailableError) as error:
        make_store(base, clock)
    assert error.value.reason == "unsafe_permissions"
    assert mode(path) == loose  # never silently relaxed or fixed


@pytest.mark.parametrize("loose", [0o777, 0o775, 0o757])
def test_group_or_world_writable_ancestor_is_refused(base, clock, loose):
    """Another user could rename or replace the storage directory: refuse, never repair."""
    shared = base / "shared"
    shared.mkdir()
    os.chmod(shared, loose)
    target = shared / "store" / "protected.sqlite3"
    with pytest.raises(StorageUnavailableError) as error:
        ProtectedStore(target, keys(), clock=clock)
    assert error.value.reason == "unsafe_permissions"
    assert not (shared / "store").exists() and mode(shared) == loose
    os.chmod(shared, 0o700)
    store = ProtectedStore(target, keys(), clock=clock)  # an existing store is refused too
    os.chmod(shared, loose)
    with pytest.raises(StorageUnavailableError):
        ProtectedStore(store.path, keys(), clock=clock)


def test_sticky_world_writable_ancestor_is_accepted(base, clock):
    """Like /tmp: others may create entries but cannot rename or remove ours."""
    shared = base / "sticky"
    shared.mkdir()
    os.chmod(shared, 0o1777)
    store = ProtectedStore(shared / "store" / "protected.sqlite3", keys(), clock=clock)
    assert mode(base / "sticky" / "store") == 0o700 and store.stats()["entries"]


def test_quota_database_collisions_are_rejected(base, clock):
    quota = base / "quota.sqlite3"
    for candidate in (quota, Path(str(quota) + "-wal")):
        with pytest.raises(StorageUnavailableError) as error:
            ProtectedStore(candidate, keys(), clock=clock, quota_database=str(quota))
        assert error.value.reason in {"path_collision", "unsafe_path"}
    settings = storage_settings(base, storage_database=str(quota), quota_database=str(quota))
    with pytest.raises(StorageUnavailableError):
        build_service(settings)


def test_a_quota_database_is_never_adopted_as_protected_storage(base, clock):
    store_dir = base / "store"
    store_dir.mkdir(mode=0o700)
    quota_path = store_dir / "protected.sqlite3"
    QuotaRepository(quota_path)  # a real quota schema v4 database
    os.chmod(quota_path, 0o600)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(str(quota_path) + suffix):
            os.chmod(str(quota_path) + suffix, 0o600)
    before = quota_path.read_bytes()
    with pytest.raises(StorageUnavailableError) as error:
        make_store(base, clock)
    assert error.value.reason == "foreign_database"
    with sqlite3.connect(quota_path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert quota_path.read_bytes() == before


def test_unsupported_schema_is_rejected_without_reset(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    with sqlite3.connect(store.path) as db:
        db.execute("PRAGMA user_version=3")
    with pytest.raises(StorageUnavailableError) as error:
        make_store(base, clock)
    assert error.value.reason == "unsupported_schema"
    assert rows(store) == [(1,)]
    with sqlite3.connect(store.path) as db:
        db.execute("PRAGMA user_version=1")  # the unreleased unbound development schema
    with pytest.raises(StorageUnavailableError) as error:
        make_store(base, clock)
    assert error.value.reason == "unsupported_schema"
    assert rows(store) == [(1,)]


def test_initialization_failure_is_atomic(base, clock, monkeypatch):
    monkeypatch.setattr(
        repo_module, "SCHEMA", (repo_module.SCHEMA[0], "CREATE TABLE broken (x INTEGER,)")
    )
    with pytest.raises(StorageUnavailableError):
        make_store(base, clock)
    path = base / "store" / "protected.sqlite3"
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert db.execute("PRAGMA application_id").fetchone()[0] == 0
    monkeypatch.undo()
    store = make_store(base, clock)  # a later start initializes cleanly
    assert store.stats()["schema_version"] == 2


def test_database_errors_never_fall_back_to_plaintext(base, clock):
    store = make_store(base, clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    for suffix in ("-wal", "-shm"):
        Path(store.path + suffix).unlink(missing_ok=True)
    Path(store.path).write_bytes(b"not a database" * 100)
    for action in (
        lambda: store.get(principal, "exact_cache", fp),
        lambda: store.put(principal, "exact_cache", fp, "smoke-groq", payload()),
        store.cleanup,
        store.stats,
    ):
        with pytest.raises(StorageUnavailableError) as error:
            action()
        assert MARKER not in str(error.value)
    leaked = [p for p in base.rglob("*") if p.is_file() and MARKER.encode() in p.read_bytes()]
    assert leaked == []


# --- existing invariants ------------------------------------------------------------


def test_mock_is_unchanged_and_never_opens_storage_when_enabled(base, monkeypatch):
    """M07.3 replaced the former REPLAY/RECORD 501 expectations here: those modes now open
    the store and are tested in test_record_replay_m07.py. MOCK still never touches it."""

    def forbidden(*args, **kwargs):
        raise AssertionError("storage settings reached a live path")

    from zerocost_gateway.providers import http_adapter, litellm_adapter

    monkeypatch.setattr(http_adapter.HTTPProvider, "__init__", forbidden)
    monkeypatch.setattr(litellm_adapter.LiteLLMProvider, "__init__", forbidden)
    monkeypatch.setattr("zerocost_gateway.core.service.resolve_secret", forbidden)
    auth = {"Authorization": "Bearer k"}
    body = {"model": "mock-text", "messages": [{"role": "user", "content": "hi"}]}
    settings = storage_settings(base, execution_mode="mock", gateway_api_key=SecretStr("k"))
    with TestClient(create_app(settings)) as client:
        assert client.post("/v1/chat/completions", headers=auth, json=body).status_code == 200
    for mode in ("replay", "record"):  # without their own required settings: refused
        with pytest.raises(ExecutionModeConfigurationError):
            create_app(storage_settings(base, execution_mode=mode, gateway_api_key=SecretStr("k")))
    assert not (base / "store").exists() and not (base / "quota.sqlite3").exists()


def test_storage_operations_touch_no_quota_database_or_provider(base, clock, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("storage reached a live dependency")

    monkeypatch.setattr("zerocost_gateway.quotas.manager.manager_for", forbidden)
    monkeypatch.setattr("zerocost_gateway.security.credentials.resolve_secret", forbidden)
    store = open_protected_store(storage_settings(base), clock=clock)
    principal, fp = entry(store)
    store.put(principal, "exact_cache", fp, "smoke-groq", payload())
    store.get(principal, "exact_cache", fp)
    store.cleanup()
    assert not (base / "quota.sqlite3").exists()


@pytest.mark.parametrize(
    "relative",
    [
        "data/storage/protected.sqlite3",
        "ops/protected.sqlite3",
        "ops/protected.sqlite3-wal",
        "ops/protected.sqlite3-shm",
        "ops/protected.sqlite3-journal",
        "secrets/storage.key",
        "storage.key",
    ],
)
def test_storage_files_and_keys_are_git_ignored(relative):
    import shutil
    import subprocess

    git = shutil.which("git") or "/usr/bin/git"
    if not os.path.exists(git):
        pytest.skip("git unavailable")
    root = Path(__file__).parents[2]
    result = subprocess.run(
        [git, "check-ignore", "-q", "--no-index", relative], cwd=root, check=False, timeout=10
    )
    assert result.returncode == 0, relative
