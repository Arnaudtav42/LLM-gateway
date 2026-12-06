"""M07.4: opt-in exact completion cache in LIVE mode (synthetic data, mocked upstream).

Every test uses a synthetic gateway key, a synthetic storage key, a temporary quota
database, a temporary protected store and an in-process counting provider (or an
``httpx.MockTransport``). Sockets and DNS are blocked by the test configuration.
"""

import asyncio
import base64
import copy
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from zerocost_gateway.config.registry import GatewayConfig, Model, Registry, Target
from zerocost_gateway.core import cache
from zerocost_gateway.core.cache import (
    CACHE_CATEGORY,
    CACHE_FINGERPRINT,
    FIELD_CLASSIFICATION,
    target_cacheable,
    target_identity,
)
from zerocost_gateway.core.recording import RECORDING_CATEGORY, canonical_request
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, TokenUsage
from zerocost_gateway.domain.errors import ProviderUnavailableError
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.storage.config import open_protected_store
from zerocost_gateway.storage.errors import StorageKeyError, StorageUnavailableError
from zerocost_gateway.storage.payload import StoredCompletion


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


STORAGE_KEY, OTHER_STORAGE_KEY = encode(bytes(range(32))), encode(bytes(range(100, 132)))
GATEWAY_KEY = "gateway-test-secret"  # the verified_settings gateway key
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
PROMPT = "SYNTHETIC-CACHE-PROMPT-7f2a: say something cacheable."
ANSWER = "SYNTHETIC-CACHE-ANSWER-0c9d: cached text."
SCHEMA_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
    },
}
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_weather",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


class Upstream:
    """Synthetic provider: counts calls, returns a fixed result or raises."""

    def __init__(
        self,
        content=ANSWER,
        finish="stop",
        usage=TokenUsage(5, 4, 9),
        tool_calls=(),
        error=None,
        delay=0.0,
        cooldown=None,
    ):
        self.content, self.finish, self.usage = content, finish, usage
        self.tool_calls, self.error, self.delay, self.cooldown = tool_calls, error, delay, cooldown
        self.calls = 0

    async def complete(self, request, target, credential):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return CompletionResult(
            "chatcmpl-upstream",
            1,
            self.content,
            self.finish,
            self.usage,
            cooldown_seconds=self.cooldown,
            tool_calls=self.tool_calls,
        )


@pytest.fixture
def base(tmp_path):
    import os

    return Path(os.path.realpath(tmp_path))  # canonical (no /var symlink on macOS)


def storage(base, key=STORAGE_KEY):
    return {
        "storage_enabled": True,
        "storage_database": str(base / "store" / "protected.sqlite3"),
        "storage_key": SecretStr(key),
    }


def cache_settings(verified_settings, base, **changes):
    values = {"cache_enabled": True, "cache_consent": True, **storage(base)}
    return verified_settings.model_copy(update={**values, **changes})


def cache_service(settings, upstream=None, resolver=None, **options):
    upstream = upstream or Upstream()
    store = open_protected_store(settings, **options)
    service = CompletionService(
        settings, upstream, resolver or (lambda ref: "synthetic-secret"), store=store
    )
    return service, upstream


def body(model="example-model", prompt=PROMPT, **extra):
    return {"model": model, "messages": [{"role": "user", "content": prompt}], **extra}


def post(client, payload, auth=AUTH):
    return client.post("/v1/chat/completions", headers=auth, json=payload)


def ledger(settings):
    path = Path(settings.quota_database)
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='reservations'").fetchone():
            return []
        return [state for (state,) in db.execute("SELECT state FROM reservations")]


def entries(settings, category=CACHE_CATEGORY):
    path = settings.storage_database
    if not Path(path).exists():
        return 0
    with sqlite3.connect(path) as db:
        return db.execute("SELECT count(*) FROM entries WHERE category=?", (category,)).fetchone()[
            0
        ]


def raw_files(settings):
    data = b""
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(settings.storage_database + suffix)
        if candidate.exists():
            data += candidate.read_bytes()
    return data


def run(settings, payloads, upstream=None, service=None, auth=AUTH):
    if service is None:
        service, upstream = cache_service(settings, upstream)
    with TestClient(create_app(settings, service)) as client:
        responses = [post(client, p, auth) for p in payloads]
    return responses, upstream, service


def forbid_dispatch(service, monkeypatch):
    """From here on, any provider call, credential, reservation or stats update fails."""

    def forbidden(*args, **kwargs):
        raise AssertionError("a cache hit reached a live dependency")

    monkeypatch.setattr(service, "provider", None)
    monkeypatch.setattr(service, "resolver", forbidden)
    monkeypatch.setattr(service, "_execute", forbidden)
    monkeypatch.setattr(service.routing_stats, "observe", forbidden)
    manager = service._get_quota_manager()
    for name in ("reserve", "check_cooldowns", "dispatch", "finish", "release"):
        if hasattr(manager, name):
            monkeypatch.setattr(manager, name, forbidden)
        if hasattr(manager.repository, name):
            monkeypatch.setattr(manager.repository, name, forbidden)
    monkeypatch.setattr("zerocost_gateway.credentials.manager.CredentialManager.resolve", forbidden)


def policy(base, requests=1000, name="limited.yaml"):
    path = base / name
    limits = [
        {
            "id": "legacy-requests",
            "scope_id": "legacy",
            "metric": "REQUESTS",
            "capacity": requests,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
        },
        {
            "id": "legacy-tokens",
            "scope_id": "legacy",
            "metric": "TOKENS",
            "capacity": 1000000,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": True,
            "enabled": True,
        },
    ]
    path.write_text(yaml.safe_dump({"quota_limits": limits}))
    return str(path)


# --- activation -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"cache_consent": False},
        {"cache_enabled": False},
        {"storage_enabled": False},
        {"live_inference_enabled": False},
        {"paid_fallback_enabled": True},
    ],
)
def test_cache_requires_both_opt_ins_storage_live_and_zero_cost(verified_settings, base, changes):
    settings = cache_settings(verified_settings, base, **changes)
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(settings)
    assert not (base / "store").exists() and ledger(settings) == []


@pytest.mark.parametrize("mode", ["mock", "replay", "record"])
@pytest.mark.parametrize("switch", ["cache_enabled", "cache_consent"])
def test_cache_settings_are_refused_outside_live(verified_settings, base, mode, switch):
    update = {"execution_mode": mode, switch: True, **storage(base)}
    if mode == "record":
        update["recording_consent"] = True
    if mode == "replay":
        update["replay_aliases"] = ("example-model",)
    if mode in {"mock", "replay"}:
        update.update(live_inference_enabled=False, quota_policy_file=None)
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(verified_settings.model_copy(update=update))
    assert not (base / "store").exists()


def test_cache_is_disabled_by_default_and_live_without_it_is_unchanged(verified_settings, base):
    from zerocost_gateway.settings import Settings

    defaults = Settings(_env_file=None)
    assert defaults.cache_enabled is False and defaults.cache_consent is False
    settings = verified_settings.model_copy(update=storage(base))  # storage alone: no cache
    service = build_service(settings)
    assert service.store is None and not (base / "store").exists()
    upstream = Upstream()
    service.provider = upstream
    service.resolver = lambda ref: "synthetic-secret"
    (first, second), _, _ = run(settings, [body(), body()], service=service)
    assert upstream.calls == 2 and ledger(settings) == ["COMMITTED", "COMMITTED"]
    assert "x-zerocost-cache" not in first.headers and "x-zerocost-cache" not in second.headers


def test_build_service_opens_the_store_and_wrong_key_fails_at_startup(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    assert build_service(settings).store is not None
    with pytest.raises(StorageKeyError):
        build_service(
            cache_settings(verified_settings, base, storage_key=SecretStr(OTHER_STORAGE_KEY))
        )


# --- hit and miss correctness -----------------------------------------------------------


def test_miss_then_hit_serves_the_stored_text_without_any_dispatch(
    verified_settings, base, monkeypatch
):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    with TestClient(create_app(settings, service)) as client:
        miss = post(client, body())
        assert miss.status_code == 200 and upstream.calls == 1
        assert miss.headers["x-zerocost-cache"] == "miss"
        assert miss.headers["x-zerocost-cache-write"] == "stored"
        assert "x-zerocost-cache-reason" not in miss.headers
        assert miss.json()["usage"] == {
            "prompt_tokens": 5,
            "completion_tokens": 4,
            "total_tokens": 9,
        }
        assert ledger(settings) == ["COMMITTED"] and entries(settings) == 1
        forbid_dispatch(service, monkeypatch)
        hit = post(client, body())
    assert hit.status_code == 200 and hit.headers["x-zerocost-cache"] == "hit"
    assert "x-zerocost-cache-write" not in hit.headers
    payload = hit.json()
    assert payload["choices"][0]["message"]["content"] == ANSWER
    assert payload["choices"][0]["finish_reason"] == "stop"
    assert payload["model"] == "example-model" and payload["usage"] is None
    assert payload["system_fingerprint"] == CACHE_FINGERPRINT
    assert payload["id"].startswith("chatcmpl-cache-") and payload["id"] != miss.json()["id"]
    assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"]  # no new reservation
    assert entries(settings) == 1 and "x-zerocost-synthetic" not in hit.headers
    for text in (hit.text, json.dumps(dict(hit.headers))):
        for forbidden in ("legacy:", "gpt-oss", "example-account", "exact_cache", "recording"):
            assert forbidden not in text  # no internal identifier in the output


def test_openai_sdk_reads_hits_and_misses(verified_settings, base):
    from openai import OpenAI

    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    client = OpenAI(
        api_key=GATEWAY_KEY,
        base_url="http://testserver/v1",
        http_client=TestClient(create_app(settings, service)),
        max_retries=0,
    )
    messages = [{"role": "user", "content": PROMPT}]
    for expected in ("miss", "hit"):
        raw = client.chat.completions.with_raw_response.create(
            model="example-model", messages=messages
        )
        assert raw.headers["x-zerocost-cache"] == expected
        assert raw.parse().choices[0].message.content == ANSWER
    assert upstream.calls == 1


@pytest.mark.parametrize(
    "variant",
    [
        body(prompt=PROMPT + " "),
        body(temperature=0.5),
        body(top_p=0.9),
        body(max_tokens=17),
        body(stop="END"),
        body(stop=["END"]),
        body(response_format={"type": "text"}),
        {
            "model": "example-model",
            "messages": [
                {"role": "system", "content": "s"},
                {"role": "user", "content": PROMPT},
            ],
        },
    ],
)
def test_any_change_to_the_request_is_a_miss(verified_settings, base, variant):
    settings = cache_settings(verified_settings, base)
    (first, second), upstream, _ = run(settings, [body(), variant])
    assert first.headers["x-zerocost-cache"] == "miss"
    assert second.headers["x-zerocost-cache"] == "miss"
    assert upstream.calls == 2 and entries(settings) == 2


def test_another_principal_never_sees_the_entry(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    run(settings, [body()], service=service)
    other = settings.model_copy(update={"gateway_api_key": SecretStr("other-gateway-secret")})
    other_service = CompletionService(
        other, upstream, lambda ref: "synthetic-secret", store=service.store
    )
    (response,), _, _ = run(
        other,
        [body()],
        service=other_service,
        auth={"Authorization": "Bearer other-gateway-secret"},
    )
    assert response.headers["x-zerocost-cache"] == "miss" and upstream.calls == 2
    assert entries(settings) == 2  # one entry per principal


def tool_history():
    return {
        "model": "smoke-groq",
        "messages": [
            {"role": "user", "content": "weather?"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "lookup_weather", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "sunny"},
        ],
        "tools": [TOOL],
    }


@pytest.mark.parametrize(
    "payload",
    [
        body("smoke-groq", tools=[TOOL]),
        body("smoke-groq", tools=[TOOL], tool_choice="none"),
        body("smoke-groq", tools=[TOOL], tool_choice="auto"),
    ],
)
def test_tool_requests_bypass_the_cache_and_follow_the_live_path(
    verified_settings, base, registry_data, payload
):
    registry = configure(registry_data, tools=True)
    settings, service, transport = registry_service(verified_settings, base, registry)
    responses, _, _ = run(settings, [payload, payload], service=service)
    for response in responses:
        assert response.status_code == 200, response.text
        assert response.headers["x-zerocost-cache"] == "bypass"
        assert response.headers["x-zerocost-cache-reason"] == "request_ineligible"
    assert transport.calls == 2 and entries(settings) == 0 and len(ledger(settings)) == 2


@pytest.mark.parametrize("payload", [body("smoke-groq", tools=[TOOL]), tool_history()])
def test_errors_of_the_live_path_are_unchanged_for_bypassed_requests(
    verified_settings, base, registry_data, payload
):
    registry = configure(registry_data)  # no gateway tool capability
    settings, service, transport = registry_service(verified_settings, base, registry)
    (response,), _, _ = run(settings, [payload], service=service)
    assert response.status_code == 400 and transport.calls == 0 and entries(settings) == 0
    legacy = cache_settings(verified_settings, base)
    (response,), upstream, _ = run(legacy, [body(tools=[TOOL])])  # legacy refuses tools
    assert response.status_code == 400 and upstream.calls == 0 and ledger(legacy) == []


def test_streaming_requests_bypass_the_cache(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    with TestClient(create_app(settings, service)) as client:
        response = post(client, body(stream=True))
    # Streaming bypasses the cache before any lookup; the live path decides as usual.
    assert "x-zerocost-cache" not in response.headers and entries(settings) == 0


@pytest.mark.parametrize(
    "upstream, reason",
    [
        (Upstream(finish="length"), "response_ineligible"),
        (Upstream(content=""), "response_ineligible"),
        (Upstream(usage=None), "accounting_unconfirmed"),
    ],
)
def test_ineligible_live_results_are_returned_but_never_stored(
    verified_settings, base, upstream, reason
):
    settings = cache_settings(verified_settings, base)
    responses, upstream, _ = run(settings, [body(), body()], upstream)
    for response in responses:
        assert response.status_code == 200
        assert response.headers["x-zerocost-cache"] == "miss"
        assert response.headers["x-zerocost-cache-write"] == "not_stored"
        assert response.headers["x-zerocost-cache-reason"] == reason
    assert upstream.calls == 2 and entries(settings) == 0


def test_provider_errors_are_never_stored(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    responses, upstream, _ = run(
        settings, [body(), body()], Upstream(error=ProviderUnavailableError())
    )
    assert [r.status_code for r in responses] == [503, 503] and upstream.calls == 2
    assert entries(settings) == 0 and "x-zerocost-cache" not in responses[0].headers


def configure(registry_data, structured=False, tools=False):
    aliases = {"g-one": "smoke-groq", "g-two": "smoke-groq-2", "m-one": "smoke-gemini"}
    aliases["o-one"] = "smoke-openrouter"
    for target in registry_data["targets"]:
        target["public_model_alias"] = aliases[target["id"]]
        target["priority"] = 100 if target["id"] == "g-one" else 1
    if structured:
        for model in registry_data["models"]:
            if model["provider_id"] == "groq":
                model["gateway_capabilities"] = {
                    "text_generation": True,
                    "json_schema_output": True,
                }
                model["upstream_capabilities"]["json_schema_output"] = True
    if tools:
        for model in registry_data["models"]:
            if model["provider_id"] == "groq":
                model["gateway_capabilities"] = {"text_generation": True, "tool_calling": True}
    registry_data["routing_profiles"] = [
        {
            "id": "smoke-balanced",
            "strategy": "balanced",
            "max_provider_attempts": 1,
            "weights": {"priority": 1},
        }
    ]
    registry_data["virtual_models"] = [
        {
            "id": "smoke-auto",
            "routing_profile_id": "smoke-balanced",
            "target_ids": ["g-one", "m-one", "o-one"],
            "enabled": True,
        }
    ]
    return Registry(GatewayConfig.model_validate(registry_data))


class Transport:
    def __init__(self, content=ANSWER):
        self.content, self.calls = content, 0

    def __call__(self, request):
        self.calls += 1
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": self.content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
            },
        )


def registry_service(verified_settings, base, registry, content=ANSWER, **changes):
    settings = cache_settings(verified_settings, base, **changes)
    transport = Transport(content)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: LiteLLMProvider(
            model.external_model_id, 3, httpx.MockTransport(transport)
        ),
        store=open_protected_store(settings),
    )
    return settings, service, transport


def test_structured_output_is_cached_and_revalidated(verified_settings, base, registry_data):
    registry = configure(registry_data, structured=True)
    content = json.dumps({"answer": "synthetic"})
    settings, service, transport = registry_service(verified_settings, base, registry, content)
    payload = body("smoke-groq", response_format=SCHEMA_FORMAT)
    (miss, hit), _, _ = run(settings, [payload, payload], service=service)
    assert miss.headers["x-zerocost-cache"] == "miss" and hit.headers["x-zerocost-cache"] == "hit"
    assert json.loads(hit.json()["choices"][0]["message"]["content"]) == {"answer": "synthetic"}
    assert transport.calls == 1


def test_invalid_structured_output_is_never_stored(verified_settings, base, registry_data):
    registry = configure(registry_data, structured=True)
    settings, service, transport = registry_service(verified_settings, base, registry, "not json")
    payload = body("smoke-groq", response_format=SCHEMA_FORMAT)
    responses, _, _ = run(settings, [payload, payload], service=service)
    assert [r.status_code for r in responses] == [502, 502]
    assert {r.json()["error"]["code"] for r in responses} == {"provider_response"}
    assert ledger(settings) == ["COMMITTED", "COMMITTED"]  # accounted, never stored
    assert transport.calls == 2 and entries(settings) == 0


def test_virtual_alias_hits_the_selected_physical_alias_and_keys_are_separate(
    verified_settings, base, registry_data, monkeypatch
):
    registry = configure(registry_data)
    settings, service, transport = registry_service(verified_settings, base, registry)
    with TestClient(create_app(settings, service)) as client:
        virtual_miss = post(client, body("smoke-auto"))
        physical_miss = post(client, body("smoke-groq"))  # another requested alias: own key
        assert transport.calls == 2 and entries(settings) == 2
        forbid_dispatch(service, monkeypatch)
        virtual_hit = post(client, body("smoke-auto"))
        physical_hit = post(client, body("smoke-groq"))
    assert virtual_miss.headers["x-zerocost-cache"] == "miss"
    assert physical_miss.headers["x-zerocost-cache"] == "miss"
    assert virtual_hit.headers["x-zerocost-cache"] == "hit"
    assert physical_hit.headers["x-zerocost-cache"] == "hit"
    assert virtual_hit.json()["model"] == "smoke-groq" == physical_hit.json()["model"]
    for response in (virtual_hit, physical_hit):
        assert "g-one" not in response.text and "gpt-oss" not in response.text


def test_target_configuration_change_is_a_miss(verified_settings, base, registry_data):
    registry = configure(registry_data)
    settings, service, transport = registry_service(verified_settings, base, registry)
    run(settings, [body("smoke-groq")], service=service)
    for model in registry_data["models"]:
        if model["id"] == "g-model":
            model["external_model_id"] = "groq/openai/gpt-oss-120b"
    changed = configure(registry_data)
    # A separate ledger: the M05 binding check refuses a changed target on old reservations.
    other_ledger = str(base / "other-quota.sqlite3")
    settings, service, transport = registry_service(
        verified_settings, base, changed, quota_database=other_ledger
    )
    (response,), _, _ = run(settings, [body("smoke-groq")], service=service)
    assert response.headers.get("x-zerocost-cache") == "miss", response.text
    assert transport.calls == 1


# --- identity ---------------------------------------------------------------------------


def identity_of(registry_data, settings, mutate=None):
    if mutate:
        mutate(registry_data)
    registry = configure(registry_data)
    return target_identity(settings, registry, registry.resolve_public_model("smoke-groq"))


def _set(collection, ident, field, value):
    def mutate(data):
        for item in data[collection]:
            if item["id"] == ident:
                item[field] = value

    return mutate


def _switch_credential(data):
    """Same alias, another (consistently configured) credential of the same account."""
    for collection, key in (("targets", "id"), ("verification_evidence", "id")):
        for item in data[collection]:
            if item[key] in {"g-one", "g-one-evidence"}:
                item["credential_id"], item["project_id"] = "g-key-2", None


@pytest.mark.parametrize(
    "mutate",
    [
        _set("models", "g-model", "external_model_id", "groq/other-model"),
        lambda data: _switch_credential(data),
        _set("credentials", "g-key-1", "secret_reference", "GROQ_TEST_OTHER"),
    ],
)
def test_target_identity_covers_response_affecting_configuration(
    verified_settings, registry_data, mutate
):
    import copy

    original = identity_of(copy.deepcopy(registry_data), verified_settings)
    changed = identity_of(copy.deepcopy(registry_data), verified_settings, mutate)
    assert changed != original


def test_target_identity_covers_openrouter_reasoning_and_adapter(verified_settings, registry_data):
    registry = configure(registry_data)
    target = registry.resolve_public_model("smoke-openrouter")
    before = target_identity(verified_settings, registry, target)
    for model in registry_data["models"]:
        if model["id"] == "o-model":
            model["openrouter_reasoning"] = "exclude"
    changed = configure(registry_data)
    after = target_identity(
        verified_settings, changed, changed.resolve_public_model("smoke-openrouter")
    )
    assert before != after


def test_renewed_evidence_timestamps_do_not_change_the_identity(verified_settings, registry_data):
    import copy

    original = identity_of(copy.deepcopy(registry_data), verified_settings)

    def renew(data):
        now = datetime.now(timezone.utc)
        for evidence in data["verification_evidence"]:
            evidence["verified_at"] = (now - timedelta(seconds=5)).isoformat()
            evidence["expires_at"] = (now + timedelta(days=2)).isoformat()
        for model in data["models"]:
            model["pricing_verified_at"] = now.isoformat()

    assert identity_of(copy.deepcopy(registry_data), verified_settings, renew) == original
    renewed = verified_settings.model_copy(
        update={"verified_at": datetime.now(timezone.utc) - timedelta(seconds=1)}
    )
    legacy = CompletionService(renewed, None).target
    assert target_identity(renewed, None, legacy) == target_identity(
        verified_settings, None, legacy
    )


def test_legacy_identity_covers_the_upstream_model(verified_settings):
    target = CompletionService(verified_settings, None).target
    other = verified_settings.model_copy(update={"provider_model": "groq/llama-test"})
    assert target_identity(verified_settings, None, target) != target_identity(other, None, target)


def test_every_registry_field_is_classified():
    for cls, groups in FIELD_CLASSIFICATION.items():
        assert set(cls.model_fields) == set().union(*groups.values()), cls.__name__
    from zerocost_gateway.config.registry import Account, Credential, Provider

    assert set(FIELD_CLASSIFICATION) == {Target, Model, Provider, Credential, Account}


@pytest.mark.parametrize("drift", ["registry", "request"])
def test_unclassified_fields_fail_closed_before_dispatch(
    verified_settings, base, monkeypatch, drift
):
    if drift == "registry":
        groups = {
            **FIELD_CLASSIFICATION[Target],
            "identity": FIELD_CLASSIFICATION[Target]["identity"] - {"openrouter_provider"},
        }
        monkeypatch.setitem(FIELD_CLASSIFICATION, Target, groups)
    else:
        from zerocost_gateway.core import recording

        monkeypatch.setattr(recording, "REQUEST_FIELDS", recording.REQUEST_FIELDS - {"top_p"})
    settings = cache_settings(verified_settings, base)
    (response,), upstream, _ = run(settings, [body()])
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "cache_unavailable"
    assert upstream.calls == 0 and ledger(settings) == [] and entries(settings) == 0


def test_cache_and_recording_namespaces_are_separate(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    principal = service.storage_principal(GATEWAY_KEY)
    request = CompletionRequest.model_validate(body())
    canonical = canonical_request(request)
    as_recording = service.store.keys.fingerprint(principal, RECORDING_CATEGORY, canonical)
    as_cache = service.store.keys.fingerprint(principal, CACHE_CATEGORY, canonical)
    assert as_recording.digest != as_cache.digest
    # A recording of the same request never serves a cache hit.
    service.store.put(
        principal,
        RECORDING_CATEGORY,
        as_recording,
        "example-model",
        StoredCompletion(content="RECORDED-ONLY", finish_reason="stop"),
    )
    (response,), _, _ = run(settings, [body()], service=service)
    assert response.headers["x-zerocost-cache"] == "miss" and upstream.calls == 1
    assert response.json()["choices"][0]["message"]["content"] == ANSWER


@pytest.mark.parametrize("policy", ["required", "optional"])
def test_native_gemini_targets_are_never_cacheable(registry_data, policy):
    # M09.2 (F16): deterministic. The synthetic registry must accept the policy; a
    # refusal fails the test instead of skipping it.
    control = configure(copy.deepcopy(registry_data))
    gemini = control.resolve_public_model("smoke-gemini")
    assert gemini.provider_id == "gemini"
    assert control.get_model(gemini.model_id).gemini_signature_policy is None
    assert target_cacheable(control, gemini)

    (model,) = [m for m in registry_data["models"] if m["provider_id"] == "gemini"]
    model["gemini_signature_policy"] = policy
    registry = configure(registry_data)
    target = registry.resolve_public_model("smoke-gemini")
    assert registry.get_model(target.model_id).gemini_signature_policy == policy
    assert not target_cacheable(registry, target)
    for alias in ("smoke-groq", "smoke-groq-2", "smoke-openrouter"):
        assert target_cacheable(registry, registry.resolve_public_model(alias))


# --- authorization before every hit -----------------------------------------------------


@pytest.mark.parametrize(
    "revoke",
    [
        {"target_authorized": False},
        {"model_approved": False},
        {"legacy_pricing_verified": False},
        {"billing_policy": "unknown"},
        {"billing_protection": "unknown"},
        {"account_eligibility": "unknown"},
        {"quota_scopes_verified": False},
        {"verification_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
    ],
)
def test_a_hit_requires_the_current_authorization(verified_settings, base, monkeypatch, revoke):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    run(settings, [body()], service=service)
    assert entries(settings) == 1
    revoked = settings.model_copy(update=revoke)
    later = CompletionService(
        revoked, upstream, lambda ref: "synthetic-secret", store=service.store
    )
    looked_up = []
    monkeypatch.setattr(
        later.store,
        "get",
        lambda *a, **k: looked_up.append(1) or (_ for _ in ()).throw(AssertionError),
    )
    (response,), _, _ = run(revoked, [body()], service=later)
    assert response.status_code in {400, 403, 503}
    assert "x-zerocost-cache" not in response.headers
    assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"] and looked_up == []


def test_a_request_over_current_limits_is_refused_not_served(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    run(settings, [body(max_tokens=200)], service=service)
    tightened = settings.model_copy(update={"max_output_tokens": 100})
    later = CompletionService(tightened, upstream, lambda ref: "x", store=service.store)
    (response,), _, _ = run(tightened, [body(max_tokens=200)], service=later)
    assert response.status_code != 200 and upstream.calls == 1


def test_unknown_or_mock_aliases_never_reach_the_cache(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    (unknown, mock), upstream, _ = run(settings, [body("not-configured"), body("mock-text")])
    assert unknown.status_code == 404 and mock.status_code == 404 and upstream.calls == 0


# --- accounting, quota and cooldown ----------------------------------------------------


def test_a_hit_is_served_while_quota_is_exhausted(verified_settings, base, monkeypatch):
    settings = cache_settings(verified_settings, base, quota_policy_file=policy(base, requests=1))
    service, upstream = cache_service(settings)
    with TestClient(create_app(settings, service)) as client:
        miss = post(client, body())
        refused = post(client, body(prompt="another prompt"))  # quota exhausted for a miss
        hit = post(client, body())
    assert miss.status_code == 200 and refused.status_code == 429
    assert hit.status_code == 200 and hit.headers["x-zerocost-cache"] == "hit"
    assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"]


def test_a_hit_is_served_during_a_cooldown_and_leaves_it_unchanged(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings, Upstream(cooldown=600))
    with TestClient(create_app(settings, service)) as client:
        miss = post(client, body())
        with sqlite3.connect(settings.quota_database) as db:
            before = db.execute("SELECT * FROM cooldowns").fetchall()
        refused = post(client, body(prompt="another prompt"))
        hit = post(client, body())
        with sqlite3.connect(settings.quota_database) as db:
            after = db.execute("SELECT * FROM cooldowns").fetchall()
    assert miss.status_code == 200 and refused.status_code == 429
    assert hit.headers["x-zerocost-cache"] == "hit" and before == after and before
    assert upstream.calls == 1


# --- storage failures -----------------------------------------------------------------


def test_storage_write_failure_returns_the_live_response_without_retry(
    verified_settings, base, monkeypatch
):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)

    def broken(*args, **kwargs):
        raise StorageUnavailableError("database")

    monkeypatch.setattr(service.store, "put", broken)
    (first, second), _, _ = run(settings, [body(), body()], service=service)
    for response in (first, second):
        assert response.status_code == 200
        assert response.json()["choices"][0]["message"]["content"] == ANSWER
        assert response.headers["x-zerocost-cache-write"] == "not_stored"
        assert response.headers["x-zerocost-cache-reason"] == "storage_unavailable"
    assert upstream.calls == 2 and ledger(settings) == ["COMMITTED", "COMMITTED"]


@pytest.mark.parametrize(
    "error, code, status",
    [
        (StorageUnavailableError("database"), "cache_unavailable", 503),
        (StorageUnavailableError("database_substituted"), "cache_integrity", 500),
        (StorageKeyError("key_mismatch"), "cache_integrity", 500),
    ],
)
def test_lookup_failures_fail_closed_without_dispatch(
    verified_settings, base, monkeypatch, error, code, status
):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)

    def broken(*args, **kwargs):
        raise error

    monkeypatch.setattr(service.store, "get", broken)
    (response,), _, _ = run(settings, [body()], service=service)
    assert response.status_code == status and response.json()["error"]["code"] == code
    assert upstream.calls == 0 and ledger(settings) == []


@pytest.mark.parametrize("column", ["ciphertext", "alias", "principal"])
def test_tampered_entries_fail_closed_without_dispatch(verified_settings, base, column):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    run(settings, [body()], service=service)
    with sqlite3.connect(settings.storage_database) as db:
        if column == "ciphertext":
            db.execute("UPDATE entries SET ciphertext = zeroblob(length(ciphertext))")
        elif column == "alias":
            db.execute("UPDATE entries SET alias = 'other-alias'")
        else:  # moved to another principal: simply invisible to this one
            db.execute("UPDATE entries SET principal = zeroblob(32)")
    (response,), _, _ = run(settings, [body()], service=service)
    if column == "principal":
        assert response.status_code == 200 and response.headers["x-zerocost-cache"] == "miss"
        assert upstream.calls == 2
    else:
        assert response.status_code == 500
        assert response.json()["error"]["code"] == "cache_integrity"
        assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"]


def test_a_stored_entry_with_usage_or_wrong_alias_is_refused(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    principal = service.storage_principal(GATEWAY_KEY)
    request = CompletionRequest.model_validate(body())
    fingerprint = service._cache_fingerprint(request, principal, "example-model", service.target)
    service.store.put(
        principal,
        CACHE_CATEGORY,
        fingerprint,
        "example-model",
        StoredCompletion(
            content=ANSWER,
            finish_reason="stop",
            usage={"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        ),
    )
    (response,), _, _ = run(settings, [body()], service=service)
    assert response.status_code == 500 and upstream.calls == 0


def test_budget_too_small_serves_live_and_stores_nothing(verified_settings, base):
    settings = cache_settings(
        verified_settings, base, storage_budget_bytes=1048576, storage_max_entry_bytes=1048576
    )
    (response,), upstream, _ = run(settings, [body()])
    assert response.status_code == 200 and upstream.calls == 1
    assert response.headers["x-zerocost-cache-write"] == "not_stored"
    assert response.headers["x-zerocost-cache-reason"] == "storage_budget_exhausted"
    assert ledger(settings) == ["COMMITTED"] and entries(settings) == 0


def test_payload_too_large_is_not_stored(verified_settings, base):
    settings = cache_settings(verified_settings, base, storage_max_entry_bytes=1024)
    (response,), upstream, _ = run(settings, [body()], Upstream(content="x" * 2048))
    assert response.status_code == 200
    assert response.headers["x-zerocost-cache-reason"] == "payload_too_large"
    assert entries(settings) == 0


def test_cache_writes_never_evict_recordings(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings)
    principal = service.storage_principal(GATEWAY_KEY)
    canonical = canonical_request(CompletionRequest.model_validate(body(prompt="recorded")))
    service.store.put(
        principal,
        RECORDING_CATEGORY,
        service.store.keys.fingerprint(principal, RECORDING_CATEGORY, canonical),
        "example-model",
        StoredCompletion(content="RECORDED", finish_reason="stop"),
    )
    service.store.budget_bytes = service.store.stats()["logical_bytes"] + 10  # now full
    (response,), _, _ = run(settings, [body()], service=service)
    assert response.status_code == 200
    assert response.headers["x-zerocost-cache-reason"] == "storage_budget_exhausted"
    assert entries(settings, RECORDING_CATEGORY) == 1 and entries(settings) == 0


# --- retention and concurrency -----------------------------------------------------------


def test_expired_entry_is_a_miss_and_is_replaced_atomically(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    now = [int(time.time())]
    service, upstream = cache_service(settings, clock=lambda: now[0])
    run(settings, [body()], service=service)
    with sqlite3.connect(settings.storage_database) as db:
        ((first_id, first_expires),) = db.execute("SELECT id, expires FROM entries").fetchall()
    assert first_expires == now[0] + 3600
    now[0] += 3599
    (hit,), _, _ = run(settings, [body()], service=service)
    assert hit.headers["x-zerocost-cache"] == "hit"
    with sqlite3.connect(settings.storage_database) as db:  # a hit never extends the TTL
        assert db.execute("SELECT expires FROM entries").fetchone()[0] == first_expires
    now[0] += 1
    (miss,), _, _ = run(settings, [body()], service=service)
    assert miss.headers["x-zerocost-cache"] == "miss"
    assert miss.headers["x-zerocost-cache-write"] == "stored" and upstream.calls == 2
    with sqlite3.connect(settings.storage_database) as db:
        rows = db.execute("SELECT id, expires FROM entries").fetchall()
    assert len(rows) == 1 and rows[0][0] != first_id and rows[0][1] == now[0] + 3600


@pytest.mark.asyncio
async def test_concurrent_misses_are_each_accounted_and_one_entry_is_kept(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    service, upstream = cache_service(settings, Upstream(delay=0.2))
    principal = service.storage_principal(GATEWAY_KEY)
    request = CompletionRequest.model_validate(body())
    headers = [{}, {}]
    await asyncio.gather(
        *(
            service.complete(request, storage_principal=principal, response_headers=h)
            for h in headers
        )
    )
    assert upstream.calls == 2 and ledger(settings) == ["COMMITTED", "COMMITTED"]
    writes = sorted(h["X-ZeroCost-Cache-Write"] for h in headers)
    assert writes == ["not_stored", "stored"]
    assert {h.get("X-ZeroCost-Cache-Reason") for h in headers} == {None, "cache_entry_exists"}
    assert entries(settings) == 1


def test_only_the_keyed_digest_and_ciphertext_are_persisted(verified_settings, base):
    settings = cache_settings(verified_settings, base)
    run(settings, [body()])
    data = raw_files(settings)
    assert data and PROMPT.encode() not in data and ANSWER.encode() not in data
    assert b"SYNTHETIC-CACHE" not in data and GATEWAY_KEY.encode() not in data


def test_stochastic_reuse_and_scope_are_documented():
    doc = cache.__doc__
    assert "Stochastic output" in doc and "temperature" in doc
    assert "MOCK, REPLAY and RECORD never" in doc


# --- offline example ---------------------------------------------------------------------

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "exact_cache_offline.py"


def run_example(tmp_path, extra_env=None):
    import subprocess
    import sys

    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **(extra_env or {})}
    return subprocess.run(
        [sys.executable, str(EXAMPLE)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_offline_example_demonstrates_the_full_workflow(tmp_path):
    import os

    result = run_example(tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "exact_cache_offline: PASS" in result.stdout
    for step in range(1, 15):
        assert f"  ok  {step}. " in result.stdout
    assert sorted(os.listdir(tmp_path)) == []  # the temporary work directory was removed


def test_offline_example_refuses_any_zerocost_environment(tmp_path):
    result = run_example(tmp_path, {"ZEROCOST_STORAGE_KEY": "zgk1_not-a-real-key"})
    assert result.returncode != 0 and "Unset every ZEROCOST_" in result.stderr
    assert "PASS" not in result.stdout
