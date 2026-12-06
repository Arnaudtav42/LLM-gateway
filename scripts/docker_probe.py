"""In-container checks for scripts/validate_docker.sh; never run against real configuration.

The driver pipes this file into ``python -`` inside a container started with
``--network none``. It uses only a synthetic in-memory registry, a synthetic
credential string and the injected FakeProvider, so no provider can be reached.
The ``mock`` command (M07.1) drives the image's default MOCK mode over HTTP with only
the synthetic gateway key.
"""

import asyncio
import glob
import importlib.util
import json
import os
import socket
import sqlite3
import stat
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

DATABASE = "/app/data/quotas.sqlite3"
BASE = "http://127.0.0.1:8000"
ALIAS = "docker-validation"


def fail(message):
    print(f"FAIL: {message}", file=sys.stderr)
    sys.exit(1)


def http(path, token=None):
    request = urllib.request.Request(BASE + path)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=3) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, None


def post(path, token, payload):
    request = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=3) as response:
            return response.status, response.headers, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.headers, error.read()


MOCK_TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_weather",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}


def mock(gateway_key):
    """M07.1: the default image serves deterministic synthetic responses offline."""

    def message(alias, **extra):
        return {"model": alias, "messages": [{"role": "user", "content": "x"}], **extra}

    def call(payload, token=gateway_key):
        status, headers, raw = post("/v1/chat/completions", token, payload)
        if headers.get("X-ZeroCost-Synthetic") != "mock":
            fail("mock response is not marked synthetic")
        return status, headers, json.loads(raw)

    request = urllib.request.Request(BASE + "/v1/models")
    request.add_header("Authorization", f"Bearer {gateway_key}")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=3) as response:
        models = [m["id"] for m in json.loads(response.read())["data"]]
        if response.headers.get("X-ZeroCost-Synthetic") != "mock" or "mock-text" not in models:
            fail("default image is not serving the mock catalog")
    first, second = call(message("mock-text")), call(message("mock-text"))
    if first[0] != 200 or first[2] != second[2] or first[2]["usage"] is not None:
        fail("mock-text is not a deterministic synthetic 200")
    if first[2].get("system_fingerprint") != "zerocost-mock-v1":
        fail("mock completion lacks the synthetic fingerprint")
    status, _, agent = call(message("mock-agent", tools=[MOCK_TOOL], tool_choice="required"))
    tool_call = agent["choices"][0]["message"]["tool_calls"][0]
    history = [
        {"role": "user", "content": "x"},
        agent["choices"][0]["message"],
        {"role": "tool", "tool_call_id": tool_call["id"], "content": "sunny"},
    ]
    final = call({"model": "mock-agent", "messages": history, "tools": [MOCK_TOOL]})
    if status != 200 or final[0] != 200 or final[2]["choices"][0]["finish_reason"] != "stop":
        fail("mock-agent two-turn flow")
    status, _, data = call(message("mock-json", response_format={"type": "json_object"}))
    if status != 200 or json.loads(data["choices"][0]["message"]["content"]) != {
        "result": "synthetic"
    }:
        fail("mock-json")
    expected = {
        "mock-rate-limit": 429,
        "mock-unavailable": 503,
        "mock-timeout": 504,
        "mock-invalid": 502,
        "unknown-live-alias": 404,
    }
    for alias, code in expected.items():
        status, headers, data = call(message(alias))
        if status != code or set(data) != {"error"}:
            fail(f"{alias} did not return a sanitized {code}")
        if alias == "mock-rate-limit" and headers.get("Retry-After") != "1":
            fail("mock rate limit lacks Retry-After")
    if call(message("mock-text", stream=True))[0] != 400:
        fail("synthetic streaming was not rejected")
    if call(message("mock-text"), token=None)[0] != 401:
        fail("mock mode served an unauthenticated client")
    if os.path.exists(DATABASE):
        fail("mock mode created the quota database")
    print("mock: catalog, deterministic text, two-turn tools, json, 429/503/504/502/404, ", end="")
    print("stream=400, auth=401, synthetic header, no quota database, network none")


def metrics(gateway_key):
    """M08.1: authenticated Prometheus metrics of the running MOCK server (after ``mock``)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def scrape(token):
        request = urllib.request.Request(BASE + "/metrics")
        if token is not None:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with opener.open(request, timeout=3) as response:
                return response.status, response.headers, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, ""

    if scrape(None)[0] != 401 or scrape("wrong-synthetic-key")[0] != 401:
        fail("metrics endpoint served an unauthenticated client")
    status, headers, text = scrape(gateway_key)
    if status != 200 or not headers.get("Content-Type", "").startswith("text/plain; version=0.0.4"):
        fail("metrics endpoint did not return the Prometheus text format")
    samples = {}
    for line in text.splitlines():
        if line and not line.startswith("#"):
            name_labels, _, value = line.rpartition(" ")
            samples[name_labels] = float(value)

    def total(prefix):
        return sum(v for k, v in samples.items() if k.startswith(prefix))

    if samples.get('zerocost_mock_completions_total{outcome="success"}', 0) < 1:
        fail("mock completions were not counted")
    if samples.get('zerocost_mock_completions_total{outcome="scenario_error"}', 0) < 1:
        fail("synthetic scenario errors were not counted")
    if total("zerocost_provider_") or total("zerocost_quota_"):
        fail("MOCK reported provider or quota activity")
    if samples.get('zerocost_gateway_requests_in_flight{mode="mock"}', 0) != 0:
        fail("in-flight requests did not return to zero")
    if samples.get('zerocost_authentication_failures_total{endpoint="metrics"}', 0) != 2:
        fail("metrics authentication failures were not counted")
    if gateway_key in text or "x-zerocost" in text.lower() or os.path.exists(DATABASE):
        fail("metrics exposed a key or MOCK created the quota database")
    print(
        "metrics: 401 without the key, Prometheus text with it; synthetic counters only, no "
        "provider or quota activity, in-flight 0, no key in the exposition"
    )


def storage():
    """M07.2: protected storage primitives in the image, on tmpfs, with a synthetic key."""
    import stat as stat_module

    from cryptography import __version__ as crypto_version
    from cryptography.hazmat.backends.openssl import backend

    from zerocost_gateway.storage.crypto import StorageKeys, generate_master_key, parse_master_key
    from zerocost_gateway.storage.errors import (
        StorageEntryNotFound,
        StorageIntegrityError,
        StorageKeyError,
    )
    from zerocost_gateway.storage.payload import StoredCompletion
    from zerocost_gateway.storage.repository import ProtectedStore

    marker = "SYNTHETIC-DOCKER-STORAGE-MARKER"
    path = "/tmp/zcgw-storage/protected.sqlite3"
    keys = StorageKeys(parse_master_key(generate_master_key()))
    store = ProtectedStore(path, keys)
    holder = sqlite3.connect(path)
    holder.execute("SELECT count(*) FROM entries").fetchall()
    alpha = keys.principal_for_authenticated_bearer("synthetic-docker-alpha")
    bravo = keys.principal_for_authenticated_bearer("synthetic-docker-bravo")
    fingerprint = keys.fingerprint(alpha, "exact_cache", b"synthetic-docker-canonical")
    payload = StoredCompletion(content=marker, finish_reason="stop")
    store.put(alpha, "exact_cache", fingerprint, "docker-validation", payload)
    if store.get(alpha, "exact_cache", fingerprint) != ("docker-validation", payload):
        fail("protected storage round trip")
    try:
        store.get(bravo, "exact_cache", fingerprint)
        fail("cross-principal read succeeded")
    except StorageEntryNotFound:
        pass
    data = b"".join(
        open(path + suffix, "rb").read()
        for suffix in ("", "-wal", "-shm")
        if os.path.exists(path + suffix)
    )
    if marker.encode() in data or b"synthetic-docker-alpha" in data:
        fail("plaintext reached the protected storage files")
    for suffix in ("", "-wal", "-shm"):
        if stat_module.S_IMODE(os.stat(path + suffix).st_mode) & 0o077:
            fail("protected storage file is not owner-only")
    with sqlite3.connect(path) as db:
        db.execute("UPDATE entries SET alias='tampered'")
    try:
        store.get(alpha, "exact_cache", fingerprint)
        fail("tampered metadata was accepted")
    except StorageIntegrityError:
        pass
    holder.close()
    with sqlite3.connect(path) as db:
        before = db.execute("SELECT * FROM entries").fetchall()
    try:
        ProtectedStore(path, StorageKeys(parse_master_key(generate_master_key())))
        fail("a wrong storage key opened the database")
    except StorageKeyError:
        pass
    with sqlite3.connect(path) as db:
        if db.execute("SELECT * FROM entries").fetchall() != before:
            fail("a wrong storage key changed stored entries")
    print(
        f"storage: cryptography={crypto_version} openssl={backend.openssl_version_text()!r} "
        f"sqlite={sqlite3.sqlite_version} round-trip, principal isolation, no plaintext, "
        "owner-only files, tamper rejected, wrong key refused"
    )


def runtime(gateway_key):
    if os.getuid() != 10001 or os.getuid() == 0:
        fail("container is not running as UID 10001")
    status, body = http("/health")
    if status != 200 or body != {"status": "ok", "service": "zerocost-gateway"}:
        fail("health endpoint")
    from importlib.metadata import version

    status, body = http("/version")
    if status != 200 or body != {"version": version("zerocost-gateway")}:
        fail("version endpoint")
    for token in (None, "wrong-synthetic-key"):
        if http("/v1/models", token)[0] != 401:
            fail("protected endpoint did not deny an unauthenticated client")
    if http("/v1/models", gateway_key)[0] != 200:
        fail("protected endpoint rejected the configured synthetic gateway key")
    for probe in (
        lambda: socket.create_connection(("1.1.1.1", 443), timeout=2),
        lambda: socket.getaddrinfo("generativelanguage.googleapis.com", 443),
    ):
        try:
            result = probe()
        except OSError:
            continue
        if hasattr(result, "close"):
            result.close()
        fail("external network is reachable; refusing to continue")
    if importlib.util.find_spec("langchain_openai") is not None:
        fail("optional LangChain example dependency is present in the production image")
    from importlib.metadata import distribution

    shipped = {path.name for path in distribution("zerocost-gateway").files or ()}
    if not {"LICENSE", "NOTICE"} <= shipped:
        fail("installed package does not include LICENSE and NOTICE")
    # M09.2 packaging: notices shipped, no pip anywhere, owner-only data directory.
    for notice in (
        "/app/LICENSE",
        "/app/NOTICE",
        "/app/licenses/THIRD_PARTY_NOTICES.txt",
        "/app/licenses/DEBIAN_PACKAGES.tsv",
        "/app/licenses/SOURCES.txt",
    ):
        if not os.path.isfile(notice) or os.path.getsize(notice) == 0:
            fail(f"missing distribution notice {notice}")
    leftovers = [
        path
        for root in ("/usr", "/app", "/opt")
        for pattern in ("**/bin/pip*", "**/pip/__init__.py", "**/pip-*")
        for path in glob.glob(f"{root}/{pattern}", recursive=True)
    ]
    if importlib.util.find_spec("pip") is not None or leftovers:
        fail("pip is present in the runtime image")
    if stat.S_IMODE(os.stat("/app/data").st_mode) & 0o077:
        fail("/app/data is accessible to group or others")
    print(
        "runtime: uid=10001 health=200 version=200 auth-deny=401 egress=blocked license=shipped"
        " notices=shipped pip=absent data=0700"
    )


def synthetic_registry():
    from zerocost_gateway.config.registry import GatewayConfig, Registry

    now = datetime.now(timezone.utc)
    limit = {
        "scope_id": "validation-scope",
        "window": {"type": "rolling", "duration_seconds": 3600},
        "accounting_basis": "actual",
        "source": "local",
        "enabled": True,
    }
    data = {
        "providers": [
            {"id": "gemini", "display_name": "synthetic", "adapter_type": "httpx", "enabled": True}
        ],
        "accounts": [
            {
                "id": "validation-account",
                "provider_id": "gemini",
                "enabled": True,
                "billing_policy": "free_only",
                "authorization_status": "authorized",
            }
        ],
        "credentials": [
            {
                "id": "validation-credential",
                "account_id": "validation-account",
                "secret_reference": "SYNTHETIC_VALIDATION_KEY",
                "enabled": True,
            }
        ],
        "models": [
            {
                "id": "validation-model",
                "provider_id": "gemini",
                "external_model_id": "gemini-synthetic-validation",
                "display_name": "synthetic",
                "enabled": True,
                "context_window": 4096,
                "maximum_output_tokens": 16,
                "upstream_capabilities": {"text_generation": True},
                "prompt_price": 0,
                "completion_price": 0,
                "request_price": 0,
                "pricing_verified_at": (now - timedelta(minutes=5)).isoformat(),
            }
        ],
        "quota_scopes": [
            {
                "id": "validation-scope",
                "provider_id": "gemini",
                "scope_type": "account",
                "entity_ids": ["validation-account"],
            }
        ],
        "quota_limits": [
            {**limit, "id": "validation-requests", "metric": "REQUESTS", "capacity": 2},
            {
                **limit,
                "id": "validation-tokens",
                "metric": "TOKENS",
                "capacity": 100000,
                "allow_estimates": True,
            },
        ],
        "verification_evidence": [
            {
                "id": "validation-evidence",
                "provider_id": "gemini",
                "account_id": "validation-account",
                "credential_id": "validation-credential",
                "model_id": "validation-model",
                "source": "provider_verified",
                "free_tier_verified": True,
                "billing_protection_verified": True,
                "no_charge_confirmed": True,
                "account_plan": "free",
                "evidence_reference": "synthetic-docker-validation-only",
                "documentation_reference": "https://ai.google.dev/gemini-api/docs/pricing",
                "verified_at": (now - timedelta(minutes=5)).isoformat(),
                "expires_at": (now + timedelta(hours=1)).isoformat(),
            }
        ],
        "targets": [
            {
                "id": "validation-target",
                "provider_id": "gemini",
                "model_id": "validation-model",
                "account_id": "validation-account",
                "credential_id": "validation-credential",
                "quota_scope_ids": ["validation-scope"],
                "quota_scopes_verified": True,
                "public_model_alias": ALIAS,
                "enabled": True,
                "verification_evidence_id": "validation-evidence",
            }
        ],
        "policies": {"free_only": True, "live_enabled": True, "paid_fallback_enabled": False},
    }
    return Registry(GatewayConfig.model_validate(data))


def service():
    from pydantic import SecretStr

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.providers.fake import FakeProvider
    from zerocost_gateway.settings import Settings

    settings = Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        gateway_api_key=SecretStr("synthetic-in-process-key"),
        quota_database=DATABASE,
    )
    fake = FakeProvider()
    instance = CompletionService(
        settings,
        None,
        lambda _: "synthetic-provider-credential",
        synthetic_registry(),
        lambda target, model: fake,
    )
    return instance, fake


def record_replay():
    """M07.3: RECORD through the fake provider, then a fresh offline REPLAY service.

    Everything lives on tmpfs (a separate quota database too), so the volume checks of the
    later steps are unaffected. Synthetic key, bearer, registry and provider only.
    """
    from pydantic import SecretStr

    from zerocost_gateway.core.service import CompletionService, build_service
    from zerocost_gateway.domain.contracts import CompletionRequest
    from zerocost_gateway.domain.errors import ReplayNotFoundError
    from zerocost_gateway.providers.fake import FakeProvider
    from zerocost_gateway.settings import Settings
    from zerocost_gateway.storage.config import open_protected_store
    from zerocost_gateway.storage.crypto import generate_master_key

    marker, bearer = "SYNTHETIC-DOCKER-RECORDED-TEXT", "synthetic-in-process-key"
    common = {
        "_env_file": None,
        "gateway_api_key": SecretStr(bearer),
        "storage_enabled": True,
        "storage_database": "/tmp/zcgw-record/protected.sqlite3",
        "storage_key": SecretStr(generate_master_key()),
    }
    recorder = Settings(
        execution_mode="record",
        live_inference_enabled=True,
        recording_consent=True,
        quota_database="/tmp/zcgw-record-quotas.sqlite3",
        **common,
    )
    fake = FakeProvider(marker)
    instance = CompletionService(
        recorder,
        None,
        lambda _: "synthetic-provider-credential",
        synthetic_registry(),
        lambda target, model: fake,
        store=open_protected_store(recorder),
    )
    request = CompletionRequest(
        model=ALIAS, messages=[{"role": "user", "content": "synthetic record"}], max_tokens=4
    )
    headers = {}
    asyncio.run(
        instance.complete(
            request, storage_principal=instance.storage_principal(bearer), response_headers=headers
        )
    )
    if fake.calls != 1 or headers.get("X-ZeroCost-Recording") != "recorded":
        fail("RECORD did not record exactly one live execution")
    replayer = Settings(
        execution_mode="replay",
        replay_aliases=(ALIAS,),
        quota_database="/tmp/zcgw-replay-quotas.sqlite3",
        **common,
    )
    replay = build_service(replayer)
    principal = replay.storage_principal(bearer)
    response = asyncio.run(replay.complete(request, storage_principal=principal))
    if (
        response["choices"][0]["message"]["content"] != marker
        or response["usage"] is not None
        or response["system_fingerprint"] != "zerocost-replay-v1"
        or response["model"] != ALIAS
    ):
        fail("REPLAY did not return the recorded response")
    miss = request.model_copy(update={"max_tokens": 5})
    try:
        asyncio.run(replay.complete(miss, storage_principal=principal))
        fail("a modified request was replayed")
    except ReplayNotFoundError:
        pass
    if fake.calls != 1 or os.path.exists(replayer.quota_database):
        fail("REPLAY reached the provider or the quota database")
    with open(recorder.storage_database, "rb") as handle:
        if marker.encode() in handle.read():
            fail("recorded text is stored in plaintext")
    print(
        "record_replay: one recorded live execution; replay served it offline with usage=null, "
        "zero provider calls and no quota database; modified request missed"
    )


def exact_cache():
    """M07.4: LIVE exact cache miss and hit, then the storage CLI lists and deletes.

    On tmpfs with a separate quota database, like ``record_replay``. Synthetic key,
    bearer, registry and fake provider only; the CLI runs as a child process configured
    through its environment.
    """
    import subprocess

    from pydantic import SecretStr

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.domain.contracts import CompletionRequest
    from zerocost_gateway.providers.fake import FakeProvider
    from zerocost_gateway.settings import Settings
    from zerocost_gateway.storage.config import open_protected_store
    from zerocost_gateway.storage.crypto import generate_master_key

    marker, bearer = "SYNTHETIC-DOCKER-CACHED-TEXT", "synthetic-cache-key"
    key = generate_master_key()  # throw-away; passed only to the child's environment
    settings = Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        cache_enabled=True,
        cache_consent=True,
        gateway_api_key=SecretStr(bearer),
        storage_enabled=True,
        storage_database="/tmp/zcgw-cache/protected.sqlite3",
        storage_key=SecretStr(key),
        quota_database="/tmp/zcgw-cache-quotas.sqlite3",
    )
    fake = FakeProvider(marker)
    instance = CompletionService(
        settings,
        None,
        lambda _: "synthetic-provider-credential",
        synthetic_registry(),
        lambda target, model: fake,
        store=open_protected_store(settings),
    )
    principal = instance.storage_principal(bearer)
    request = CompletionRequest(
        model=ALIAS, messages=[{"role": "user", "content": "synthetic cache"}], max_tokens=4
    )

    def ask():
        headers = {}
        response = asyncio.run(
            instance.complete(request, storage_principal=principal, response_headers=headers)
        )
        return response, headers

    _, miss = ask()
    if fake.calls != 1 or miss != {"X-ZeroCost-Cache": "miss", "X-ZeroCost-Cache-Write": "stored"}:
        fail("the first cached request was not a stored miss")
    hit, headers = ask()
    if (
        fake.calls != 1
        or headers != {"X-ZeroCost-Cache": "hit"}
        or hit["usage"] is not None
        or hit["system_fingerprint"] != "zerocost-cache-v1"
        or hit["choices"][0]["message"]["content"] != marker
    ):
        fail("the identical request was not served from the cache")
    with sqlite3.connect(settings.quota_database) as db:
        if db.execute("SELECT count(*) FROM reservations").fetchone()[0] != 1:
            fail("a cache hit created a reservation")
    with open(settings.storage_database, "rb") as handle:
        if marker.encode() in handle.read():
            fail("cached text is stored in plaintext")
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "ZEROCOST_STORAGE_ENABLED": "true",
        "ZEROCOST_STORAGE_DATABASE": settings.storage_database,
        "ZEROCOST_STORAGE_KEY": key,
        "ZEROCOST_QUOTA_DATABASE": settings.quota_database,
        "ZEROCOST_GATEWAY_API_KEY": bearer,
    }

    def admin(*argv):
        result = subprocess.run(
            [sys.executable, "-m", "zerocost_gateway.storage.admin", *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0 or marker in result.stdout:
            fail("storage admin " + argv[0])
        return json.loads(result.stdout)

    listing = admin("list", "--category", "exact_cache")
    if listing["count"] != 1:
        fail("storage admin did not list exactly one cache entry")
    entry = listing["entries"][0]["entry_id"]
    admin("delete", "--category", "exact_cache", "--entry-id", entry)
    _, again = ask()
    if fake.calls != 2 or again.get("X-ZeroCost-Cache") != "miss":
        fail("a deleted cache entry was still served")
    print(
        "exact_cache: miss stored, identical request hit with usage=null and no new provider "
        "call or reservation; CLI listed metadata only and deleted the entry; lookup missed"
    )


def audit():
    """M08.2: one audited LIVE reservation, then the audit CLI drains and exports it.

    On tmpfs with its own quota database. Synthetic bearer, registry and fake provider
    only; the CLI runs as a child process configured through its environment.
    """
    import subprocess

    from pydantic import SecretStr

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.domain.contracts import CompletionRequest
    from zerocost_gateway.providers.fake import FakeProvider
    from zerocost_gateway.settings import Settings

    marker, prompt = "SYNTHETIC-DOCKER-AUDIT-TEXT", "SYNTHETIC-DOCKER-AUDIT-PROMPT"
    settings = Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        gateway_api_key=SecretStr("synthetic-audit-key"),
        quota_database="/tmp/zcgw-audit-quotas.sqlite3",
        audit_enabled=True,
        audit_database="/tmp/zcgw-audit/audit.sqlite3",
    )
    fake = FakeProvider(marker)
    instance = CompletionService(
        settings,
        None,
        lambda _: "synthetic-provider-credential",
        synthetic_registry(),
        lambda target, model: fake,
    )
    instance.audit.startup()
    request = CompletionRequest(
        model=ALIAS, messages=[{"role": "user", "content": prompt}], max_tokens=4
    )
    asyncio.run(instance.complete(request))
    with sqlite3.connect(settings.quota_database) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != 5:
            fail("the audited quota ledger is not at schema v5")
        if [s for (s,) in db.execute("SELECT state FROM reservations")] != ["COMMITTED"]:
            fail("the audited request was not COMMITTED")
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "ZEROCOST_QUOTA_DATABASE": settings.quota_database,
        "ZEROCOST_AUDIT_DATABASE": settings.audit_database,
    }

    def admin(*argv):
        result = subprocess.run(
            [sys.executable, "-m", "zerocost_gateway.audit.admin", *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0 or marker in result.stdout or prompt in result.stdout:
            fail("audit admin " + argv[0])
        return result.stdout

    before = json.loads(admin("status"))["ledger_outbox"]
    if not before["active"] or before["pending_events"] < 3:
        fail("the audit outbox did not capture the reservation")
    drained = json.loads(admin("drain"))
    if drained["failure"] is not None or drained["pending_events"] != 0:
        fail("the audit outbox was not delivered")
    header, *events = [json.loads(line) for line in admin("export").splitlines()]
    if header.get("record") != "coverage" or len(header.get("periods", ())) != 1:
        fail("the exported audit history does not state its coverage")
    kinds = [event["kind"] for event in events]
    if kinds[-3:] != ["reservation_created", "reservation_dispatched", "reservation_committed"]:
        fail("the exported audit history is incomplete")
    if json.loads(admin("drain"))["delivered"] != 0:
        fail("a repeated drain delivered events again")
    print(
        f"audit: ledger v5, {len(events)} sanitized events delivered once to a separate "
        "audit database and exported by the CLI; no prompt or completion text"
    )


def doctor():
    """M08.3: read-only doctor and UNKNOWN slot recovery, in child processes, on tmpfs.

    Synthetic ledger and policy only; no provider, credential or registry.
    """
    import hashlib
    import subprocess
    import uuid

    from zerocost_gateway.quotas.models import QuotaLimit
    from zerocost_gateway.quotas.repository import QuotaRepository

    work = "/tmp/zcgw-doctor"
    os.makedirs(work, mode=0o700, exist_ok=True)
    base_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "ZEROCOST_GATEWAY_API_KEY": "synthetic-doctor-key",
    }

    def run(module, *argv, env):
        result = subprocess.run(
            [sys.executable, "-m", module, *argv],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if "Traceback" in result.stderr or "synthetic-doctor-key" in result.stdout:
            fail(f"{module} output is not sanitized")
        return result

    mock = run(
        "zerocost_gateway.doctor",
        "--json",
        env={**base_env, "ZEROCOST_QUOTA_DATABASE": f"{work}/mock.sqlite3"},
    )
    if mock.returncode != 0 or json.loads(mock.stdout)["summary"]["status"] != "OK":
        fail("the MOCK doctor is not healthy")
    if os.path.exists(f"{work}/mock.sqlite3"):
        fail("the MOCK doctor created a quota database")
    limits = [
        {
            "id": f"doctor-{metric.lower()}",
            "scope_id": "doctor",
            "metric": metric,
            "capacity": 100,
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, window in (
            ("REQUESTS", {"type": "rolling", "duration_seconds": 3600}),
            ("TOKENS", {"type": "rolling", "duration_seconds": 3600}),
            ("CONCURRENT_REQUESTS", {"type": "concurrent"}),
        )
    ]
    policy = f"{work}/policy.yaml"
    with open(policy, "w") as handle:
        json.dump({"quota_limits": limits}, handle)
    parsed = [QuotaLimit.model_validate(item) for item in limits]
    ledger = f"{work}/quotas.sqlite3"
    repo = QuotaRepository(ledger)
    rid = repo.reserve(parsed, {item.id: 1 for item in parsed}, uuid.uuid4().hex)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, parsed, None, unknown=True, inflight=True)
    live_env = {
        **base_env,
        "ZEROCOST_EXECUTION_MODE": "live",
        "ZEROCOST_LIVE_INFERENCE_ENABLED": "true",
        "ZEROCOST_QUOTA_DATABASE": ledger,
        "ZEROCOST_QUOTA_POLICY_FILE": policy,
        "ZEROCOST_QUOTA_SCOPE_IDS": '["doctor"]',
        "ZEROCOST_QUOTA_SCOPES_VERIFIED": "true",
        "ZEROCOST_PUBLIC_MODEL": "doctor-model",
        "ZEROCOST_PROVIDER_ID": "groq",
    }

    def digest():
        with open(ledger, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()

    before = digest()
    live = run("zerocost_gateway.doctor", "--json", env=live_env)
    report = json.loads(live.stdout)
    checks = {item["id"]: item for item in report["checks"]}
    if live.returncode != 2 or checks["evidence.doctor-model"]["status"] != "ERROR":
        fail("the doctor did not refuse the unauthorized synthetic target")
    if checks["quota.reservations"]["details"]["unknown_with_concurrent_slot"] != 1:
        fail("the doctor did not report the UNKNOWN slot")
    if checks["evidence.provider_side"]["status"] != "NOT_VERIFIED" or digest() != before:
        fail("the doctor claimed provider facts or changed the ledger")
    preview = run("zerocost_gateway.quotas.admin", "preview", "--reservation", rid, env=live_env)
    if preview.returncode != 0 or not json.loads(preview.stdout)["permitted_now"]:
        fail("the recovery preview failed")
    if digest() != before:
        fail("the recovery preview changed the ledger")
    unconfirmed = run(
        "zerocost_gateway.quotas.admin",
        "release-slot",
        "--reservation",
        rid,
        "--confirm",
        "yes",
        env=live_env,
    )
    if unconfirmed.returncode != 2 or digest() != before:
        fail("an unconfirmed recovery was not refused")
    released = run(
        "zerocost_gateway.quotas.admin",
        "release-slot",
        "--reservation",
        rid,
        "--confirm",
        "CONFIRMED_TERMINAL_PROVIDER_REQUEST",
        env=live_env,
    )
    with sqlite3.connect(ledger) as db:
        state = db.execute("SELECT state,inflight FROM reservations").fetchone()
        reserved = db.execute("SELECT sum(reserved) FROM entries").fetchone()[0]
    if released.returncode != 0 or state != ("UNKNOWN", 0) or reserved != 3:
        fail("the recovery did not release only the concurrent slot")
    print(
        "doctor: MOCK healthy and creates nothing; LIVE diagnosis read-only (ledger bytes "
        "unchanged, provider facts NOT_VERIFIED); UNKNOWN slot released by the recovery CLI, "
        "amounts still charged"
    )


def reliability():
    """M08.4: a gateway worker killed after dispatch, conservative restart, safe recovery.

    Child processes on tmpfs with a synthetic ledger only; SIGKILL is real (no cleanup
    runs in the child). The backward clock uses an injected clock (never the system's).
    """
    import signal
    import subprocess
    import uuid
    from datetime import datetime, timedelta, timezone

    from zerocost_gateway.domain.errors import QuotaPersistenceError
    from zerocost_gateway.quotas.models import QuotaLimit
    from zerocost_gateway.quotas.repository import QuotaRepository

    work = "/tmp/zcgw-reliability"
    os.makedirs(work, mode=0o700, exist_ok=True)
    ledger = f"{work}/quotas.sqlite3"
    child = (
        "import sys, uuid\n"
        "from zerocost_gateway.quotas.models import QuotaLimit\n"
        "from zerocost_gateway.quotas.repository import QuotaRepository\n"
        "window = {'type': 'rolling', 'duration_seconds': 3600}\n"
        "limits = tuple(QuotaLimit.model_validate({'id': i, 'scope_id': 'rel', 'metric': m,"
        " 'capacity': 100, 'window': w, 'accounting_basis': 'actual', 'source': 'local',"
        " 'enabled': True, 'allow_estimates': m == 'TOKENS'}) for i, m, w in"
        " (('r', 'REQUESTS', window), ('t', 'TOKENS', window),"
        " ('c', 'CONCURRENT_REQUESTS', {'type': 'concurrent'})))\n"
        "repo = QuotaRepository(sys.argv[1])\n"
        "rid = repo.reserve(limits, {'r': 1, 't': 10, 'c': 1}, uuid.uuid4().hex)\n"
        "with repo.execution_lock(rid):\n"
        "    repo.dispatch(rid)\n"
        "    print('dispatched', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    worker = subprocess.Popen(
        [sys.executable, "-c", child, ledger],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env={"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")},
    )
    if worker.stdout.readline().strip() != b"dispatched":
        fail("the reliability worker did not dispatch")
    worker.send_signal(signal.SIGKILL)
    if worker.wait(60) != -signal.SIGKILL:
        fail("the reliability worker was not killed")
    with sqlite3.connect(ledger) as db:
        rid, state = db.execute("SELECT id,state FROM reservations").fetchone()
    if state != "DISPATCHED":
        fail("a killed dispatch was not left DISPATCHED")
    limits = [
        QuotaLimit.model_validate(
            {
                "id": i,
                "scope_id": "rel",
                "metric": m,
                "capacity": 100,
                "window": w,
                "accounting_basis": "actual",
                "source": "local",
                "enabled": True,
                "allow_estimates": m == "TOKENS",
            }
        )
        for i, m, w in (
            ("r", "REQUESTS", {"type": "rolling", "duration_seconds": 3600}),
            ("t", "TOKENS", {"type": "rolling", "duration_seconds": 3600}),
            ("c", "CONCURRENT_REQUESTS", {"type": "concurrent"}),
        )
    ]
    restarted = QuotaRepository(ledger)  # a new process after the crash
    restarted.recover()
    with sqlite3.connect(ledger) as db:
        state = db.execute("SELECT state,inflight FROM reservations").fetchone()
        charged = db.execute("SELECT limit_id,reserved,consumed FROM entries ORDER BY 1").fetchall()
    if state != ("UNKNOWN", 1) or any(c is not None or r <= 0 for _, r, c in charged):
        fail("the killed dispatch was not recovered as a conservative UNKNOWN charge")
    released = subprocess.run(
        [
            sys.executable,
            "-m",
            "zerocost_gateway.quotas.admin",
            "release-slot",
            "--reservation",
            rid,
            "--confirm",
            "CONFIRMED_TERMINAL_PROVIDER_REQUEST",
        ],
        env={
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "ZEROCOST_GATEWAY_API_KEY": "synthetic-reliability-key",
            "ZEROCOST_QUOTA_DATABASE": ledger,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    with sqlite3.connect(ledger) as db:
        state = db.execute("SELECT state,inflight FROM reservations").fetchone()
        after = db.execute("SELECT limit_id,reserved,consumed FROM entries ORDER BY 1").fetchall()
        (last,) = db.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
    if released.returncode != 0 or state != ("UNKNOWN", 0) or after != charged:
        fail("the recovery did not release only the slot of the UNKNOWN reservation")
    behind = datetime.fromtimestamp(last, timezone.utc) - timedelta(microseconds=55754)
    try:
        QuotaRepository(ledger, clock=lambda: behind).reserve(
            limits, {"r": 1, "t": 10, "c": 1}, uuid.uuid4().hex
        )
    except QuotaPersistenceError:
        pass
    else:
        fail("a backward clock step was accepted by the ledger")
    with sqlite3.connect(ledger) as db:
        if db.execute("SELECT count(*) FROM reservations").fetchone()[0] != 1:
            fail("a refused reservation changed the ledger")
    print(
        "reliability: SIGKILLed dispatch left DISPATCHED, recovered as UNKNOWN with its "
        "estimate charged; slot released by the CLI, charges unchanged; a 55.754 ms "
        "backward clock step refused without writing"
    )


def complete(instance):
    from zerocost_gateway.domain.contracts import CompletionRequest

    request = CompletionRequest(
        model=ALIAS, messages=[{"role": "user", "content": "synthetic"}], max_tokens=4
    )
    return asyncio.run(instance.complete(request))


def reservations():
    with sqlite3.connect(f"file:{DATABASE}?mode=ro", uri=True) as db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        rows = db.execute(
            "SELECT id,request_id,logical_request_id,target_id,target_fingerprint,state "
            "FROM reservations ORDER BY created"
        ).fetchall()
    return version, rows


def expected_fingerprint():
    from zerocost_gateway.quotas.scope_resolver import resolve_scopes
    from zerocost_gateway.security.dispatch import binding_for
    from zerocost_gateway.settings import Settings

    registry = synthetic_registry()
    target = registry.get_target("validation-target")
    binding = binding_for(
        Settings(_env_file=None), registry, target, resolve_scopes(registry, target), "x", "y"
    )
    return binding.target_fingerprint


def check_bound(row, fingerprint):
    _, request_id, logical, target_id, stored, state = row
    if state != "COMMITTED":
        fail(f"reservation state is {state}, expected COMMITTED")
    if not request_id or not logical or request_id == logical:
        fail("reservation is not bound to a distinct logical request and attempt")
    if target_id != "validation-target" or stored != fingerprint:
        fail("reservation is not bound to the synthetic target fingerprint")


def reserve():
    version, rows = reservations() if os.path.exists(DATABASE) else (0, [])
    if rows:
        fail("validation volume is not empty")
    instance, fake = service()
    response = complete(instance)
    if fake.calls != 1 or response["model"] != ALIAS:
        fail("synthetic completion did not execute exactly once")
    version, rows = reservations()
    if version != 4 or len(rows) != 1:  # schema v4 since M06.2 (renewable quota evidence)
        fail("expected one reservation in schema version 4")
    check_bound(rows[0], expected_fingerprint())
    print(f"reserve: one bound COMMITTED reservation {rows[0][0]}")
    print(f"RESERVATION_ID={rows[0][0]}")


def verify(reservation_id):
    version, rows = reservations()
    if version != 4 or [row[0] for row in rows] != [reservation_id]:
        fail("persisted reservation missing after container replacement")
    fingerprint = expected_fingerprint()
    check_bound(rows[0], fingerprint)
    instance, fake = service()
    complete(instance)
    from zerocost_gateway.domain.errors import LocalQuotaExhausted

    try:
        complete(instance)
    except LocalQuotaExhausted:
        pass
    else:
        fail("persisted usage did not count toward the synthetic request limit")
    if fake.calls != 1:
        fail("a denied request reached the provider")
    version, rows = reservations()
    if len(rows) != 2 or len({row[0] for row in rows}) != 2:
        fail("expected exactly two distinct reservations")
    for row in rows:
        check_bound(row, fingerprint)
    print(
        "verify: reservation persisted across replacement; persisted usage enforced the "
        "synthetic limit with zero provider calls on denial"
    )


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "runtime" and len(sys.argv) == 3:
        runtime(sys.argv[2])
    elif command == "mock" and len(sys.argv) == 3:
        mock(sys.argv[2])
    elif command == "metrics" and len(sys.argv) == 3:
        metrics(sys.argv[2])
    elif command == "storage":
        storage()
    elif command == "record_replay":
        record_replay()
    elif command == "exact_cache":
        exact_cache()
    elif command == "audit":
        audit()
    elif command == "doctor":
        doctor()
    elif command == "reliability":
        reliability()
    elif command == "reserve":
        reserve()
    elif command == "verify" and len(sys.argv) == 3:
        verify(sys.argv[2])
    else:
        fail(
            "usage: runtime <key> | mock <key> | metrics <key> | storage | record_replay"
            " | exact_cache | audit | doctor | reliability"
            " | reserve | verify <id>"
        )
