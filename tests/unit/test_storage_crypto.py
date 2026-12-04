"""M07.2: keys, principals, fingerprints and the AES-256-GCM envelope (synthetic keys only)."""

import base64
import logging

import pytest
from pydantic import SecretStr

from zerocost_gateway.settings import Settings
from zerocost_gateway.storage import keygen
from zerocost_gateway.storage.crypto import (
    ENVELOPE_VERSION,
    MAX_FINGERPRINT_INPUT_BYTES,
    StorageKeys,
    generate_master_key,
    parse_master_key,
)
from zerocost_gateway.storage.errors import (
    StorageFormatError,
    StorageIntegrityError,
    StorageKeyError,
)

RAW_A = bytes(range(32))
RAW_B = bytes(range(100, 132))


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


KEY_A, KEY_B = encode(RAW_A), encode(RAW_B)


def keys(text=KEY_A):
    return StorageKeys(parse_master_key(text))


DB_ID, OTHER_DB_ID = b"\x01" * 16, b"\x02" * 16


def cipher(text=KEY_A, db=DB_ID):
    return keys(text).for_database(db)


def meta(k, **changes):
    base = {
        "format": ENVELOPE_VERSION,
        "key_id": k.key_id,
        "id": "a" * 32,
        "category": "recording",
        "principal": b"p" * 32,
        "fingerprint_version": 1,
        "fingerprint": b"f" * 32,
        "alias": "smoke-groq",
        "created": 100,
        "expires": 200,
        "payload_version": 1,
    }
    return {**base, **changes}


# --- key handling ---------------------------------------------------------------------


def test_generated_keys_are_valid_random_and_256_bit():
    first, second = generate_master_key(), generate_master_key()
    assert first != second
    assert len(parse_master_key(first)) == 32


def test_keygen_command_prints_one_valid_key(capsys):
    keygen.main()
    printed = capsys.readouterr().out.strip()
    assert len(parse_master_key(printed)) == 32 and "\n" not in printed


@pytest.mark.parametrize(
    "value, reason",
    [
        (None, "missing"),
        ("", "missing"),
        ("zgk1_", "encoding"),
        (RAW_A.hex(), "encoding"),  # hex, no prefix
        (base64.b64encode(RAW_A).decode(), "encoding"),  # no prefix
        ("zgk1_" + base64.b64encode(RAW_A).decode(), "encoding"),  # padded / standard alphabet
        (" " + KEY_A, "encoding"),
        (KEY_A + "\n", "encoding"),
        ("zgk2_" + KEY_A[5:], "encoding"),
        (encode(bytes(range(31))), "encoding"),  # 248 bits: pattern requires 43+ characters
        (encode(bytes(range(65))), "encoding"),
        (encode(bytes(range(31)) + b"\x00")[:-1] + "B", "encoding"),  # non-canonical tail
        (encode(b"\x00" * 32), "weak"),
        (encode(b"ab" * 16), "weak"),
    ],
)
def test_invalid_keys_are_rejected_without_echo(value, reason):
    with pytest.raises(StorageKeyError) as error:
        parse_master_key(value)
    assert error.value.reason == reason
    assert str(value) not in str(error.value) or value in ("", None)
    assert error.value.message == "The protected storage key is missing or invalid."


def test_key_length_bounds():
    assert len(parse_master_key(encode(bytes(range(64))))) == 64
    with pytest.raises(StorageKeyError):
        StorageKeys(bytes(range(16)))


def test_key_material_absent_from_repr_errors_and_logs(caplog):
    caplog.set_level(logging.DEBUG)
    settings = Settings(_env_file=None, storage_enabled=True, storage_key=SecretStr(KEY_A))
    k = StorageKeys.from_setting(settings.storage_key)
    body = KEY_A[5:]
    for text in (repr(settings), str(settings), repr(k), settings.model_dump_json()):
        assert body not in text and RAW_A.hex() not in text
    with pytest.raises(StorageKeyError) as error:
        StorageKeys.from_setting(SecretStr(KEY_A + "!"))
    assert body not in repr(error.value) and body not in str(error.value)
    assert body not in caplog.text


def test_distinct_keys_have_distinct_identifiers_and_subkeys():
    a, b = keys(KEY_A), keys(KEY_B)
    assert a.key_id != b.key_id and len(a.key_id) == 16
    assert keys(KEY_A).key_id == a.key_id  # stable for the same key


# --- envelope -------------------------------------------------------------------------


def test_round_trip_and_fresh_nonces():
    k = cipher()
    m = meta(k)
    first = k.seal(b"synthetic payload", m)
    second = k.seal(b"synthetic payload", m)
    assert first[0] != second[0] and first[1] != second[1]
    assert b"synthetic payload" not in first[1]
    assert k.open(*first, m) == b"synthetic payload" == k.open(*second, m)


def test_wrong_key_is_rejected():
    a, b = cipher(KEY_A), cipher(KEY_B)
    nonce, ciphertext = a.seal(b"synthetic", meta(a))
    with pytest.raises(StorageKeyError):
        b.open(nonce, ciphertext, meta(a))  # row says another key
    with pytest.raises(StorageIntegrityError):
        b.open(nonce, ciphertext, meta(b))  # metadata claims this key: tag fails


@pytest.mark.parametrize("position", [0, 5, -17, -1])  # ciphertext body and tag bytes
def test_modified_ciphertext_or_tag_is_rejected(position):
    k = cipher()
    nonce, ciphertext = k.seal(b"synthetic payload", meta(k))
    tampered = bytearray(ciphertext)
    tampered[position] ^= 0x01
    with pytest.raises(StorageIntegrityError):
        k.open(nonce, bytes(tampered), meta(k))


def test_modified_nonce_and_truncation_are_rejected():
    k = cipher()
    nonce, ciphertext = k.seal(b"synthetic", meta(k))
    with pytest.raises(StorageIntegrityError):
        k.open(bytes([nonce[0] ^ 1]) + nonce[1:], ciphertext, meta(k))
    for bad in (ciphertext[:-1], ciphertext[:15], b""):
        with pytest.raises(StorageIntegrityError):
            k.open(nonce, bad, meta(k))


@pytest.mark.parametrize(
    "field, value",
    [
        ("id", "b" * 32),
        ("category", "exact_cache"),
        ("principal", b"q" * 32),
        ("fingerprint_version", 2),
        ("fingerprint", b"g" * 32),
        ("alias", "smoke-gemini"),
        ("created", 101),
        ("expires", 10**9),
        ("payload_version", 2),
    ],
)
def test_modified_bound_metadata_is_rejected(field, value):
    k = cipher()
    nonce, ciphertext = k.seal(b"synthetic", meta(k))
    with pytest.raises(StorageIntegrityError):
        k.open(nonce, ciphertext, meta(k, **{field: value}))


def test_unsupported_envelope_version_is_rejected():
    k = cipher()
    nonce, ciphertext = k.seal(b"synthetic", meta(k))
    with pytest.raises(StorageFormatError) as error:
        k.open(nonce, ciphertext, meta(k, format=2))
    assert error.value.reason == "envelope_version"
    with pytest.raises(StorageFormatError):
        k.seal(b"synthetic", meta(k, format=0))


def test_each_database_has_its_own_encryption_key():
    """Same master key, two databases: a row copied across databases never decrypts."""
    a, b = cipher(db=DB_ID), cipher(db=OTHER_DB_ID)
    assert a.key_id == b.key_id  # one master key ...
    nonce, ciphertext = a.seal(b"synthetic", meta(a))
    with pytest.raises(StorageIntegrityError):
        b.open(nonce, ciphertext, meta(b))  # ... but distinct AES-256-GCM keys
    assert cipher(db=DB_ID).open(nonce, ciphertext, meta(a)) == b"synthetic"  # stable


def test_key_verifier_is_keyed_database_bound_and_never_the_key():
    a, b = keys(KEY_A), keys(KEY_B)
    verifier = a.key_verifier(DB_ID)
    assert len(verifier) == 32 and verifier == keys(KEY_A).key_verifier(DB_ID)
    assert verifier != b.key_verifier(DB_ID)  # another master key cannot reproduce it
    assert verifier != a.key_verifier(OTHER_DB_ID)  # bound to the database identifier
    assert RAW_A not in verifier and verifier[:8].hex() != a.key_id
    for bad in (b"", b"x" * 15, b"x" * 17, "x" * 16, None):
        with pytest.raises(StorageFormatError):
            a.key_verifier(bad)
        with pytest.raises(StorageFormatError):
            a.for_database(bad)


def test_cipher_repr_reveals_only_the_key_identifier():
    c = cipher()
    assert repr(c) == f"DatabaseCipher(key_id={c.key_id!r})"


# --- principals and fingerprints -------------------------------------------------------


def test_principals_are_keyed_and_never_the_raw_bearer():
    k = keys()
    a = k.principal_for_authenticated_bearer("synthetic-bearer-a")
    b = k.principal_for_authenticated_bearer("synthetic-bearer-b")
    assert a != b and len(a.digest) == 32
    assert b"synthetic-bearer-a" not in a.digest and "synthetic-bearer-a" not in repr(a)
    assert keys(KEY_B).principal_for_authenticated_bearer("synthetic-bearer-a") != a
    for bad in ("", None, b"bytes"):
        with pytest.raises(StorageFormatError):
            k.principal_for_authenticated_bearer(bad)


def test_fingerprints_are_principal_and_category_bound():
    k = keys()
    a = k.principal_for_authenticated_bearer("synthetic-bearer-a")
    b = k.principal_for_authenticated_bearer("synthetic-bearer-b")
    canonical = b"synthetic canonical request v1"
    fa = k.fingerprint(a, "exact_cache", canonical)
    assert fa == k.fingerprint(a, "exact_cache", canonical)  # deterministic
    assert fa.digest != k.fingerprint(b, "exact_cache", canonical).digest
    assert fa.digest != k.fingerprint(a, "recording", canonical).digest
    assert fa.digest != k.fingerprint(a, "exact_cache", canonical + b"\x00").digest
    other = keys(KEY_B)
    assert (
        other.fingerprint(
            other.principal_for_authenticated_bearer("synthetic-bearer-a"), "exact_cache", canonical
        ).digest
        != fa.digest
    )
    assert canonical not in fa.digest and "synthetic canonical" not in repr(fa)


def test_fingerprint_framing_is_unambiguous():
    k = keys()
    p = k.principal_for_authenticated_bearer("x")
    assert k.fingerprint(p, "recording", b"ab").digest != k.fingerprint(p, "recording", b"a").digest
    assert k.principal_for_authenticated_bearer("ab") != k.principal_for_authenticated_bearer("a")


@pytest.mark.parametrize(
    "canonical",
    ["text is ambiguous", bytearray(b"x"), b"", b"x" * (MAX_FINGERPRINT_INPUT_BYTES + 1), None],
)
def test_fingerprint_rejects_ambiguous_or_oversized_input(canonical):
    k = keys()
    p = k.principal_for_authenticated_bearer("x")
    with pytest.raises(StorageFormatError) as error:
        k.fingerprint(p, "recording", canonical)
    assert error.value.reason == "fingerprint_input"


def test_fingerprint_rejects_unknown_category_and_foreign_principal():
    k, other = keys(KEY_A), keys(KEY_B)
    p = k.principal_for_authenticated_bearer("x")
    with pytest.raises(StorageFormatError):
        k.fingerprint(p, "semantic_cache", b"x")
    with pytest.raises(StorageKeyError):
        other.fingerprint(p, "recording", b"x")
