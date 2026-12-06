"""M09.1 security audit: regression tests for the narrow corrections.

Synthetic data only: temporary databases, synthetic storage keys and bearers, and
``httpx.MockTransport`` upstreams. No socket, DNS, provider or owner data is used.

* M09.1-F01: an unsupported (future) quota-ledger schema is refused before any persistent
  change, so its main database file (including the header's journal mode) is untouched.
* M09.1-F02: the protected-storage logical budget is derived from the stored blobs, never
  from the unauthenticated ``size`` column.
* M09.1-F03: buffered (non-streaming) upstream bodies are bounded in every adapter.
"""

import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
from zerocost_gateway.domain.errors import ProviderResponseError, QuotaPersistenceError
from zerocost_gateway.providers.bounded import MAX_RESPONSE_BYTES
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.storage.crypto import StorageKeys, parse_master_key
from zerocost_gateway.storage.errors import StorageBudgetExhausted
from zerocost_gateway.storage.payload import StoredCompletion
from zerocost_gateway.storage.repository import ProtectedStore

SYNTHETIC_KEY = "zgk1_" + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
T0 = 1_800_000_000


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


# --- M09.1-F01: refuse unsupported ledger schemas before any persistent change ----------


def sidecars(path):
    return sorted(p.name for p in path.parent.iterdir() if p.name.startswith(path.name + "-"))


@pytest.mark.parametrize("future", [outbox.AUDIT_SCHEMA_VERSION + 1, 99, 2**31 - 1])
def test_future_schema_ledger_is_refused_without_rewriting_its_header(base, future):
    path = base / "ledger.sqlite3"
    with closing(sqlite3.connect(path)) as db:  # rollback-journal (DELETE) mode file
        db.execute("CREATE TABLE reservations (id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO reservations VALUES ('synthetic-row')")
        db.execute(f"PRAGMA user_version={future}")
        db.commit()
    before = hashlib.sha256(path.read_bytes()).digest()
    with pytest.raises(QuotaPersistenceError):
        QuotaRepository(path)
    with pytest.raises(QuotaPersistenceError):
        QuotaRepository(path, audit=True)
    assert hashlib.sha256(path.read_bytes()).digest() == before  # header included
    assert sidecars(path) == []  # no -wal, -shm or -journal left behind
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        assert db.execute("PRAGMA user_version").fetchone()[0] == future


def test_supported_rollback_journal_ledger_still_opens_and_moves_to_wal(base):
    path = base / "ledger.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=0")
    QuotaRepository(path)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert db.execute("PRAGMA user_version").fetchone()[0] in range(
            outbox.AUDIT_SCHEMA_VERSION + 1
        )


# --- M09.1-F02: the storage budget never trusts the size column -------------------------


def payload(content):
    return StoredCompletion(
        content=content,
        finish_reason="stop",
        usage={"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    )


def test_understated_size_metadata_cannot_bypass_the_storage_budget(base):
    path = base / "store" / "protected.sqlite3"
    store = ProtectedStore(
        path, StorageKeys(parse_master_key(SYNTHETIC_KEY)), clock=lambda: T0, budget_bytes=600
    )
    principal = store.keys.principal_for_authenticated_bearer("synthetic-bearer")
    first = store.keys.fingerprint(principal, "recording", b"first")
    store.put(principal, "recording", first, "smoke-groq", payload("y" * 200))
    with closing(sqlite3.connect(path)) as db:
        real = db.execute("SELECT length(nonce) + length(ciphertext) FROM entries").fetchone()[0]
        db.execute("UPDATE entries SET size = 1")  # direct, unauthenticated modification
        db.commit()
    assert 300 < real <= 600
    stats = store.stats()
    assert stats["logical_bytes"] == real
    assert store.available_bytes() == 600 - real
    assert [item["size_bytes"] for item in store.list_entries(principal)] == [real]
    second = store.keys.fingerprint(principal, "recording", b"second")
    with pytest.raises(StorageBudgetExhausted):  # fits only if the size of 1 were trusted
        store.put(principal, "recording", second, "smoke-groq", payload("y" * 200))
    assert store.stats()["entries"]["recording"] == 1


# --- M09.1-F03: bounded non-streaming upstream bodies -----------------------------------


def completion_request():
    return CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
    )


def ok_body(content="hello"):
    return {
        "id": "chatcmpl-synthetic",
        "created": 123,
        "model": "synthetic",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
    }


def oversized_chunked(request):
    """No Content-Length: only the streaming byte count can stop it."""

    async def chunks():
        for _ in range(MAX_RESPONSE_BYTES // 65536 + 2):
            yield b" " * 65536

    return httpx.Response(200, headers={"content-type": "application/json"}, content=chunks())


def oversized_declared(request):
    return httpx.Response(
        200, headers={"content-length": str(MAX_RESPONSE_BYTES + 1)}, content=b"{}"
    )


def adapter(kind, transport):
    if kind == "groq":
        return LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, transport), RoutingTarget(
            "groq", "alias", "a", None, "c", (), "TEST_REF"
        )
    model, upstream = {
        "openrouter": ("example/model:free", "example/endpoint"),
        "gemini": ("gemini-test", None),
    }[kind]
    return HTTPProvider(kind, model, 3, upstream, transport), RoutingTarget(
        kind, "alias", "a", None, "c", (), "TEST_REF"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
@pytest.mark.parametrize("responder", [oversized_chunked, oversized_declared])
async def test_oversized_upstream_bodies_are_refused_in_every_adapter(kind, responder):
    calls = []

    def respond(request):
        calls.append(request)
        return responder(request)

    provider, target = adapter(kind, httpx.MockTransport(respond))
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(completion_request(), target, "synthetic-provider-secret")
    assert error.value.reason == "response_too_large"
    assert error.value.code == "provider_response"  # generic public error, no fallback
    assert len(calls) == 1  # one attempt only, never retried
    assert calls[0].headers["accept-encoding"] == "identity"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
async def test_largest_legitimate_upstream_bodies_still_pass(kind):
    # The normalizer's own content ceiling (65536 characters), each escaped as \uXXXX:
    # the largest legitimate text body stays well under the transport bound.
    content = "\u00e9" * 65536
    raw = json.dumps(ok_body(content), ensure_ascii=True).encode()
    assert 6 * 65536 < len(raw) < MAX_RESPONSE_BYTES // 2

    def respond(request):
        return httpx.Response(200, headers={"content-type": "application/json"}, content=raw)

    provider, target = adapter(kind, httpx.MockTransport(respond))
    result = await provider.complete(completion_request(), target, "synthetic-provider-secret")
    assert result.content == content


def test_gemini_native_endpoint_model_ids_are_constrained():
    from zerocost_gateway.domain.errors import UnsupportedCapabilityError
    from zerocost_gateway.providers.gemini_native import GeminiNativeProvider

    for model in ("gemini-x/../../v1", "gemini-x?key=1", "gemini-x#f", "other-model"):
        with pytest.raises(UnsupportedCapabilityError):
            GeminiNativeProvider(model, 3, None, None, b"p" * 32, None, "required", False)


class SlotOnlyStore:
    """A user-only native request needs no stored continuation, only a reserved slot."""

    def reserve_slot(self):
        return object()


@pytest.mark.asyncio
@pytest.mark.parametrize("responder", [oversized_chunked, oversized_declared])
async def test_gemini_native_oversized_bodies_are_refused(responder):
    from zerocost_gateway.providers.gemini_native import GeminiNativeProvider

    calls = []

    def respond(request):
        calls.append(request)
        return responder(request)

    provider = GeminiNativeProvider(
        "gemini-test",
        3,
        httpx.MockTransport(respond),
        SlotOnlyStore(),
        b"p" * 32,
        b"t" * 32,
        "required",
        False,
    )
    request = completion_request()
    provider.prepare(request)
    target = RoutingTarget("gemini", "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(request, target, "synthetic-provider-secret")
    assert error.value.reason == "response_too_large" and len(calls) == 1
    assert calls[0].headers["accept-encoding"] == "identity"
    assert calls[0].headers["x-goog-api-key"] == "synthetic-provider-secret"


SENTINEL = "M09-SYNTHETIC-DISCLOSURE-SENTINEL-4b1d"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
async def test_refused_oversized_bodies_never_disclose_content_or_credentials(kind, caplog):
    def respond(request):
        async def chunks():
            for _ in range(MAX_RESPONSE_BYTES // 4096 + 2):
                yield (SENTINEL * 128)[:4096].encode()

        return httpx.Response(200, content=chunks())

    caplog.set_level("DEBUG")
    provider, target = adapter(kind, httpx.MockTransport(respond))
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(completion_request(), target, "synthetic-provider-secret")
    exc = error.value
    rendered = " ".join(
        [str(exc), repr(exc), exc.message, str(exc.detail), str(exc.__cause__), caplog.text]
    )
    assert SENTINEL not in rendered and "synthetic-provider-secret" not in rendered
    assert exc.__cause__ is None and exc.__suppress_context__  # raised ``from None``


# --- M09.1 targeted review: F03 edge cases ----------------------------------------------


def stream_of(*chunks):
    async def body():
        for chunk in chunks:
            yield chunk

    return body()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
@pytest.mark.parametrize("encoding", ["gzip", "deflate", "zstd", "br", "gzip, identity", "x-z"])
async def test_encoded_bodies_are_refused_before_any_decompression(kind, encoding):
    import gzip

    bomb = gzip.compress(b"\x00" * (8 * MAX_RESPONSE_BYTES))  # ~8 KiB raw, 8 MiB decoded
    read = []

    def respond(request):
        async def body():
            read.append(True)
            yield bomb

        return httpx.Response(200, headers={"content-encoding": encoding}, content=body())

    provider, target = adapter(kind, httpx.MockTransport(respond))
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(completion_request(), target, "synthetic-provider-secret")
    assert error.value.reason == "unsupported_content_encoding"
    assert error.value.code == "provider_response" and read == []  # body never read


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
async def test_explicit_identity_encoding_is_accepted(kind):
    def respond(request):
        return httpx.Response(
            200,
            headers={"content-encoding": "identity", "content-type": "application/json"},
            content=json.dumps(ok_body()).encode(),
        )

    provider, target = adapter(kind, httpx.MockTransport(respond))
    result = await provider.complete(completion_request(), target, "synthetic-provider-secret")
    assert result.content == "hello"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["groq", "openrouter", "gemini"])
@pytest.mark.parametrize(
    "case",
    ["understated_length", "invalid_length", "single_huge_chunk", "error_status_429", "error_500"],
)
async def test_length_headers_chunking_and_error_statuses_cannot_bypass_the_bound(kind, case):
    big = b" " * (2 * MAX_RESPONSE_BYTES)

    def respond(request):
        if case == "understated_length":
            return httpx.Response(200, headers={"content-length": "10"}, content=stream_of(big))
        if case == "invalid_length":
            return httpx.Response(200, headers={"content-length": "1e9"}, content=stream_of(big))
        if case == "single_huge_chunk":
            return httpx.Response(200, content=stream_of(big))
        status = 429 if case == "error_status_429" else 500
        return httpx.Response(status, content=stream_of(*([b" " * 65536] * 40)))

    provider, target = adapter(kind, httpx.MockTransport(respond))
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(completion_request(), target, "synthetic-provider-secret")
    assert error.value.reason == "response_too_large"


@pytest.mark.asyncio
async def test_oversized_response_is_unknown_and_never_falls_back(registry_data, verified_settings):
    import copy

    from zerocost_gateway.config.registry import GatewayConfig, Registry
    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.providers.fake import FakeProvider

    data = copy.deepcopy(registry_data)
    for target, priority in zip(data["targets"], (10, 20, 90, 80), strict=True):
        target["priority"] = priority
    data["routing_profiles"] = [
        {
            "id": "balanced",
            "strategy": "balanced",
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["m-one", "o-one"]],
            "weights": {"priority": 1},
        }
    ]
    data["virtual_models"] = [
        {
            "id": "auto-free",
            "routing_profile_id": "balanced",
            "target_ids": ["m-one", "o-one"],
            "enabled": True,
        }
    ]
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return oversized_chunked(request)

    fallback = FakeProvider("fallback")
    providers = {
        "m-one": HTTPProvider("gemini", "gemini-test-model", 3, None, httpx.MockTransport(respond)),
        "o-one": fallback,
    }
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-secret",
        registry=Registry(GatewayConfig.model_validate(data)),
        provider_factory=lambda target, model: providers[target.id],
    )
    with pytest.raises(ProviderResponseError) as error:
        await service.complete(
            CompletionRequest(
                model="auto-free", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
            )
        )
    assert error.value.reason == "response_too_large"
    assert len(calls) == 1 and fallback.calls == 0  # one attempt, no retry, no fallback
    with closing(sqlite3.connect(verified_settings.quota_database)) as db:
        states = db.execute("SELECT state, inflight FROM reservations").fetchall()
        consumed = db.execute("SELECT consumed FROM entries").fetchall()
    assert states == [("UNKNOWN", 0)]  # conservatively accounted, slot released
    assert consumed and all(value is None for (value,) in consumed)  # estimate stays charged


@pytest.mark.asyncio
async def test_gemini_native_encoded_bodies_are_refused():
    from zerocost_gateway.providers.gemini_native import GeminiNativeProvider

    def respond(request):
        return httpx.Response(200, headers={"content-encoding": "gzip"}, content=b"\x1f\x8b")

    provider = GeminiNativeProvider(
        "gemini-test",
        3,
        httpx.MockTransport(respond),
        SlotOnlyStore(),
        b"p" * 32,
        b"t" * 32,
        "required",
        False,
    )
    request = completion_request()
    provider.prepare(request)
    target = RoutingTarget("gemini", "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderResponseError) as error:
        await provider.complete(request, target, "synthetic-provider-secret")
    assert error.value.reason == "unsupported_content_encoding"
