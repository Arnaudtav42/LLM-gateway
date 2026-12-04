"""M07.3: secure RECORD and offline REPLAY, end to end (synthetic data, mocked upstream).

RECORD runs the unchanged live pipeline with an injected synthetic provider and a
temporary quota database, then persists eligible COMMITTED results in a temporary
protected store. REPLAY restarts offline: no provider, credential, quota, routing or
network access is possible (the live constructors and lookups raise if reached).
"""

import asyncio
import base64
import json
import os
import sqlite3
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core import recording
from zerocost_gateway.core.recording import (
    REPLAY_FINGERPRINT,
    canonical_request,
    check_recordable_request,
)
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, TokenUsage
from zerocost_gateway.domain.errors import (
    ProviderUnavailableError,
    RecordingUnsupportedError,
    ZeroCostPolicyError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage.config import open_protected_store
from zerocost_gateway.storage.errors import StorageKeyError, StorageUnavailableError


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


STORAGE_KEY, OTHER_STORAGE_KEY = encode(bytes(range(32))), encode(bytes(range(100, 132)))
GATEWAY_KEY = "gateway-test-secret"  # the verified_settings gateway key
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
PROMPT = "SYNTHETIC-PROMPT-MARKER-5d1e: say something recordable."
ANSWER = "SYNTHETIC-ANSWER-MARKER-a83c: recorded text."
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
    ):
        self.content, self.finish, self.usage = content, finish, usage
        self.tool_calls, self.error, self.delay = tool_calls, error, delay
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
            tool_calls=self.tool_calls,
        )


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))  # canonical (no /var symlink on macOS)


def storage(base, key=STORAGE_KEY):
    return {
        "storage_enabled": True,
        "storage_database": str(base / "store" / "protected.sqlite3"),
        "storage_key": SecretStr(key),
    }


def record_settings(verified_settings, base, **changes):
    values = {"execution_mode": "record", "recording_consent": True, **storage(base)}
    return verified_settings.model_copy(update={**values, **changes})


def replay_settings(base, aliases=("example-model",), key=STORAGE_KEY, **changes):
    values = {
        "execution_mode": "replay",
        "gateway_api_key": SecretStr(GATEWAY_KEY),
        "replay_aliases": aliases,
        "quota_database": str(base / "replay-never-created.sqlite3"),
        **storage(base, key),
        **changes,
    }
    return Settings(_env_file=None, **values)


def record_service(settings, upstream=None, **options):
    upstream = upstream or Upstream()
    store = open_protected_store(settings, **options)
    service = CompletionService(settings, upstream, lambda ref: "synthetic-secret", store=store)
    return service, upstream


def body(model="example-model", prompt=PROMPT, **extra):
    return {"model": model, "messages": [{"role": "user", "content": prompt}], **extra}


def ledger(settings):
    path = Path(settings.quota_database)
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='reservations'").fetchone():
            return []
        return [state for (state,) in db.execute("SELECT state FROM reservations")]


def recordings(settings):
    path = settings.storage_database
    if not Path(path).exists():
        return 0
    with sqlite3.connect(path) as db:
        return db.execute("SELECT count(*) FROM entries WHERE category='recording'").fetchone()[0]


def raw_files(settings):
    data = b""
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(settings.storage_database + suffix)
        if candidate.exists():
            data += candidate.read_bytes()
    return data


def forbid_live(monkeypatch):
    """From here on, any provider, HTTP client, credential or quota access fails loudly."""

    def forbidden(*args, **kwargs):
        raise AssertionError("REPLAY reached a live dependency")

    from zerocost_gateway.providers import gemini_native, http_adapter, litellm_adapter, streaming
    from zerocost_gateway.quotas import manager

    for cls in (
        http_adapter.HTTPProvider,
        litellm_adapter.LiteLLMProvider,
        streaming.StreamingProvider,
        gemini_native.GeminiNativeProvider,
        httpx.AsyncClient,
        httpx.AsyncHTTPTransport,
    ):
        monkeypatch.setattr(cls, "__init__", forbidden)
    monkeypatch.setattr(manager, "manager_for", forbidden)
    monkeypatch.setattr("zerocost_gateway.core.service.manager_for", forbidden)
    monkeypatch.setattr("zerocost_gateway.security.credentials.resolve_secret", forbidden)
    monkeypatch.setattr("zerocost_gateway.core.service.resolve_secret", forbidden)
    monkeypatch.setattr("zerocost_gateway.credentials.manager.CredentialManager.resolve", forbidden)
    monkeypatch.setattr("zerocost_gateway.routing.scoring.RoutingStats.observe", forbidden)


def record(settings, payloads, upstream=None):
    service, upstream = record_service(settings, upstream)
    with TestClient(create_app(settings, service)) as client:
        responses = [client.post("/v1/chat/completions", headers=AUTH, json=p) for p in payloads]
    return responses, upstream, service


def replay_client(settings):
    return TestClient(create_app(settings))


# --- startup and mode isolation -----------------------------------------------------


@pytest.mark.parametrize(
    "changes",
    [
        {"recording_consent": False},
        {"live_inference_enabled": False},
        {"storage_enabled": False},
        {"paid_fallback_enabled": True},
    ],
)
def test_record_requires_consent_live_authorization_and_storage(verified_settings, base, changes):
    settings = record_settings(verified_settings, base, **changes)
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(settings)
    assert not (base / "store").exists() and ledger(settings) == []


@pytest.mark.parametrize(
    "changes",
    [
        {"storage_enabled": False},
        {"replay_aliases": ()},
        {"replay_aliases": ("mock-text",)},
        {"replay_aliases": ("MOCK-x",)},
        {"replay_aliases": ("a", "a")},
        {"live_inference_enabled": True},
        {"registry_file": "config/gateway.example.yaml"},
        {"quota_policy_file": "config/quotas.example.yaml"},
        {"paid_fallback_enabled": True},
        {"recording_consent": True},
    ],
)
def test_replay_requires_storage_and_explicit_offline_alias_authorization(base, changes):
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(replay_settings(base, **changes))
    assert not (base / "store").exists()


@pytest.mark.parametrize("mode", ["live", "mock"])
def test_record_and_replay_settings_are_refused_in_other_modes(verified_settings, mode):
    for changes in ({"recording_consent": True}, {"replay_aliases": ("example-model",)}):
        update = {"execution_mode": mode, **changes}
        if mode == "mock":
            update.update(live_inference_enabled=False, quota_policy_file=None)
        with pytest.raises(ExecutionModeConfigurationError):
            build_service(verified_settings.model_copy(update=update))
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(
            verified_settings.model_copy(
                update={"execution_mode": "record", "replay_aliases": ("x",)}
            )
        )


def test_live_never_records_even_with_storage_enabled(verified_settings, base):
    settings = verified_settings.model_copy(update=storage(base))
    service = build_service(settings)
    assert service.store is None  # LIVE never opens protected storage
    upstream = Upstream()
    service = CompletionService(settings, upstream, lambda ref: "synthetic-secret")
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.status_code == 200 and upstream.calls == 1
    assert "x-zerocost-recording" not in response.headers
    assert "x-zerocost-synthetic" not in response.headers
    assert not (base / "store").exists()


def test_build_service_opens_the_store_for_record_and_replay(verified_settings, base):
    record_service_ = build_service(record_settings(verified_settings, base))
    assert record_service_.store is not None and record_service_.provider is not None
    replay = build_service(replay_settings(base))
    assert replay.store is not None and replay.provider is None and replay.registry is None
    assert replay.store.database_id == record_service_.store.database_id


def test_wrong_storage_key_fails_closed_at_startup_in_both_modes(verified_settings, base):
    record(record_settings(verified_settings, base), [body()])
    with pytest.raises(StorageKeyError):
        build_service(
            record_settings(verified_settings, base, storage_key=SecretStr(OTHER_STORAGE_KEY))
        )
    with pytest.raises(StorageKeyError):
        create_app(replay_settings(base, key=OTHER_STORAGE_KEY))


def test_client_input_cannot_change_the_execution_mode(base, monkeypatch, verified_settings):
    record(record_settings(verified_settings, base), [body()])
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base)) as client:
        headers = {**AUTH, "X-ZeroCost-Execution-Mode": "live", "X-ZeroCost-Synthetic": "no"}
        response = client.post("/v1/chat/completions", headers=headers, json=body())
        assert response.status_code == 200
        assert response.headers["x-zerocost-synthetic"] == "replay"
        smuggled = client.post(
            "/v1/chat/completions", headers=AUTH, json={**body(), "execution_mode": "live"}
        )
        assert smuggled.status_code == 400


# --- record then replay (the main workflow) -----------------------------------------


def test_record_then_restart_in_replay_returns_the_recorded_text(
    verified_settings, base, monkeypatch
):
    settings = record_settings(verified_settings, base)
    (recorded,), upstream, service = record(settings, [body()])
    assert recorded.status_code == 200 and upstream.calls == 1
    assert recorded.json()["choices"][0]["message"]["content"] == ANSWER
    assert recorded.json()["usage"] == {
        "prompt_tokens": 5,
        "completion_tokens": 4,
        "total_tokens": 9,
    }
    assert recorded.headers["x-zerocost-recording"] == "recorded"
    assert "x-zerocost-recording-reason" not in recorded.headers
    assert "x-zerocost-synthetic" not in recorded.headers  # RECORD output is live output
    assert "system_fingerprint" not in recorded.json()
    assert ledger(settings) == ["COMMITTED"] and recordings(settings) == 1

    forbid_live(monkeypatch)
    replay = replay_settings(base)
    with replay_client(replay) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        listed = client.get("/v1/models", headers=AUTH)
    payload = response.json()
    assert response.status_code == 200
    assert response.headers["x-zerocost-synthetic"] == "replay"
    assert payload["choices"][0]["message"] == {"role": "assistant", "content": ANSWER}
    assert payload["choices"][0]["finish_reason"] == "stop"
    assert payload["model"] == "example-model"
    assert payload["usage"] is None  # historical usage is never reported as new usage
    assert payload["system_fingerprint"] == REPLAY_FINGERPRINT
    assert payload["id"].startswith("chatcmpl-replay-")
    assert [m["id"] for m in listed.json()["data"]] == ["example-model"]
    assert listed.headers["x-zerocost-synthetic"] == "replay"
    assert ledger(settings) == ["COMMITTED"]  # no reservation during replay
    assert not Path(replay.quota_database).exists()


def test_structured_output_is_recorded_validated_and_replayed(
    verified_settings, base, registry_data, monkeypatch
):
    payload = body("smoke-groq", response_format=SCHEMA_FORMAT)
    (recorded,), calls, settings = registry_record(
        verified_settings, base, registry_data, [payload], content='{"answer":"synthetic"}'
    )
    assert recorded.status_code == 200 and len(calls) == 1
    assert recorded.headers["x-zerocost-recording"] == "recorded"
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base, aliases=("smoke-groq",))) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=payload)
        without_schema = client.post("/v1/chat/completions", headers=AUTH, json=body("smoke-groq"))
    assert response.status_code == 200
    assert json.loads(response.json()["choices"][0]["message"]["content"]) == {
        "answer": "synthetic"
    }
    assert without_schema.status_code == 404  # the schema is part of the identity


def test_invalid_structured_output_is_never_recorded(verified_settings, base, registry_data):
    payload = body("smoke-groq", response_format=SCHEMA_FORMAT)
    (response,), calls, settings = registry_record(
        verified_settings, base, registry_data, [payload], content='{"other":1}'
    )
    assert response.status_code == 502 and len(calls) == 1
    assert ledger(settings) == ["COMMITTED"] and recordings(settings) == 0


# --- recording eligibility ------------------------------------------------------------


def tool_history():
    return {
        "model": "example-model",
        "messages": [
            {"role": "user", "content": PROMPT},
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {"name": "lookup_weather", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call-1", "content": "synthetic"},
        ],
    }


@pytest.mark.parametrize(
    "payload",
    [
        body(tools=[TOOL]),
        body(tools=[TOOL], tool_choice="none"),
        tool_history(),
        body(stream=True),
        body(stream=True, stream_options={"include_usage": True}),
    ],
    ids=["tools", "tool-choice-none", "tool-history", "stream", "stream-usage"],
)
def test_unsupported_requests_are_refused_before_dispatch(verified_settings, base, payload):
    settings = record_settings(verified_settings, base)
    (response,), upstream, _ = record(settings, [payload])
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "recording_unsupported"
    assert upstream.calls == 0 and ledger(settings) == [] and recordings(settings) == 0


@pytest.mark.parametrize(
    "upstream, reason",
    [
        (Upstream(finish="length"), "response_ineligible"),
        (Upstream(finish="content_filter"), "response_ineligible"),
        (Upstream(content=""), "response_ineligible"),
        (Upstream(usage=None), "accounting_unconfirmed"),
    ],
    ids=["truncated", "content-filter", "empty", "no-usage-unknown"],
)
def test_ineligible_live_results_are_returned_but_never_recorded(
    verified_settings, base, upstream, reason
):
    settings = record_settings(verified_settings, base)
    (response,), upstream, _ = record(settings, [body()], upstream)
    assert response.status_code == 200 and upstream.calls == 1
    assert response.headers["x-zerocost-recording"] == "not_recorded"
    assert response.headers["x-zerocost-recording-reason"] == reason
    assert recordings(settings) == 0
    expected = ["UNKNOWN"] if reason == "accounting_unconfirmed" else ["COMMITTED"]
    assert ledger(settings) == expected  # the real accounting outcome is kept


def test_failed_or_tool_call_responses_are_never_recorded(verified_settings, base):
    from zerocost_gateway.domain.contracts import ToolCall

    call = ToolCall.model_validate(
        {"id": "c", "type": "function", "function": {"name": "x", "arguments": "{}"}}
    )
    for upstream, status in (
        (Upstream(error=ProviderUnavailableError()), 503),
        (Upstream(content=None, tool_calls=(call,)), 502),  # no tool declared: rejected
    ):
        settings = record_settings(verified_settings, base)
        (response,), upstream, _ = record(settings, [body()], upstream)
        assert response.status_code == status and upstream.calls == 1
        assert "x-zerocost-recording" not in response.headers
        assert recordings(settings) == 0


def test_only_the_keyed_digest_and_ciphertext_are_persisted(verified_settings, base):
    settings = record_settings(verified_settings, base)
    record(settings, [body(), body(prompt="second " + PROMPT)])
    data = raw_files(settings)
    canonical = canonical_request(CompletionRequest.model_validate(body()))
    for secret in (PROMPT, ANSWER, GATEWAY_KEY, STORAGE_KEY, "synthetic-secret"):
        assert secret.encode() not in data
    assert canonical not in data and b"SYNTHETIC" not in data
    with sqlite3.connect(settings.storage_database) as db:
        columns = [row[1] for row in db.execute("PRAGMA table_info(entries)")]
        index_sql = " ".join(sql or "" for (sql,) in db.execute("SELECT sql FROM sqlite_master"))
    assert "prompt" not in " ".join(columns) and "request" not in index_sql


def test_stored_payload_holds_only_text_and_finish_reason(verified_settings, base):
    settings = record_settings(verified_settings, base)
    _, _, service = record(settings, [body()])
    principal = service.storage_principal(GATEWAY_KEY)
    fingerprint = service._recording_fingerprint(
        CompletionRequest.model_validate(body()), principal
    )
    alias, payload = service.store.get(principal, "recording", fingerprint)
    assert alias == "example-model"
    assert json.loads(payload.to_bytes()) == {
        "version": 1,
        "content": ANSWER,
        "finish_reason": "stop",
        "usage": None,  # no historical usage, provider metadata or thought signature
    }


# --- fingerprints ---------------------------------------------------------------------


VARIANTS = {
    "prompt": body(prompt=PROMPT + " "),
    "message-order": {
        "model": "example-model",
        "messages": [{"role": "user", "content": "b"}, {"role": "user", "content": "a"}],
    },
    "role": {"model": "example-model", "messages": [{"role": "system", "content": PROMPT}]},
    "temperature": body(temperature=0.5),
    "top-p": body(top_p=0.5),
    "max-tokens": body(max_tokens=64),
    "stop": body(stop="END"),
    "schema": body(response_format={"type": "json_object"}),
    "explicit-text-format": body(response_format={"type": "text"}),
    "requested-alias": body(model="second-alias"),
}


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_any_change_to_the_request_is_a_replay_miss(verified_settings, base, monkeypatch, variant):
    order = {
        "model": "example-model",
        "messages": [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}],
    }
    record(record_settings(verified_settings, base), [body(), order])
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base, aliases=("example-model", "second-alias"))) as c:
        hit = c.post("/v1/chat/completions", headers=AUTH, json=body())
        miss = c.post("/v1/chat/completions", headers=AUTH, json=VARIANTS[variant])
    assert hit.status_code == 200
    assert miss.status_code == 404 and miss.json()["error"]["code"] == "replay_not_found"


def test_temperature_omitted_and_explicit_values_are_distinct_but_numeric_forms_match():
    def digest(**extra):
        return canonical_request(CompletionRequest.model_validate(body(**extra)))

    assert digest() != digest(temperature=1.0)
    assert digest(temperature=1) == digest(temperature=1.0)
    assert digest() == digest(max_tokens=128)  # the gateway always sends max_tokens
    assert digest(stop="x") != digest(stop=["x"])


def test_canonical_encoding_is_unambiguous():
    def digest(messages):
        return canonical_request(
            CompletionRequest.model_validate({"model": "m", "messages": messages})
        )

    split = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    joined = [{"role": "user", "content": 'a"},{"role":"user","content":"b'}]
    assert digest(split) != digest(joined)
    assert digest([{"role": "user", "content": "café"}]) != digest(
        [{"role": "user", "content": "café"}]
    )  # no Unicode normalization
    with pytest.raises(ValidationError):  # lone surrogates never pass the request contract
        digest([{"role": "user", "content": "\ud800"}])


def test_an_unclassified_request_field_makes_recording_fail_closed(monkeypatch):
    request = CompletionRequest.model_validate(body())
    monkeypatch.setattr(recording, "REQUEST_FIELDS", recording.REQUEST_FIELDS - {"top_p"})
    with pytest.raises(RecordingUnsupportedError):
        check_recordable_request(request)


def test_another_principal_sees_exactly_a_missing_recording(verified_settings, base, monkeypatch):
    record(record_settings(verified_settings, base), [body()])
    forbid_live(monkeypatch)
    rotated = replay_settings(base, gateway_api_key=SecretStr("rotated-gateway-key"))
    with replay_client(rotated) as client:
        auth = {"Authorization": "Bearer rotated-gateway-key"}
        foreign = client.post("/v1/chat/completions", headers=auth, json=body())
        missing = client.post(
            "/v1/chat/completions", headers=auth, json=body(prompt="never recorded")
        )
    assert foreign.status_code == missing.status_code == 404
    assert foreign.json() == missing.json()
    assert dict(foreign.headers) == dict(missing.headers) | {
        "content-length": foreign.headers["content-length"]
    }
    with replay_client(replay_settings(base)) as client:  # the original key still matches
        assert client.post("/v1/chat/completions", headers=AUTH, json=body()).status_code == 200


# --- replay authorization, aliases and failures --------------------------------------


def configure(registry_data):
    aliases = {"g-one": "smoke-groq", "g-two": "smoke-groq-2", "m-one": "smoke-gemini"}
    aliases["o-one"] = "smoke-openrouter"
    for target in registry_data["targets"]:
        target["public_model_alias"] = aliases[target["id"]]
        target["priority"] = 100 if target["id"] == "g-one" else 1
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


def registry_record(verified_settings, base, registry_data, payloads, content=ANSWER):
    settings = record_settings(verified_settings, base)
    for model in registry_data["models"]:
        if model["provider_id"] == "groq":  # as in the M06 structured-output tests
            model["gateway_capabilities"] = {"text_generation": True, "json_schema_output": True}
            model["upstream_capabilities"]["json_schema_output"] = True
    registry = configure(registry_data)
    calls = []

    def reply(request):
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": content},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
        store=open_protected_store(settings),
    )
    with TestClient(create_app(settings, service)) as client:
        responses = [
            client.post(
                "/v1/chat/completions",
                headers=AUTH,
                json=body(model=p) if isinstance(p, str) else p,
            )
            for p in payloads
        ]
    return responses, calls, settings


def test_physical_and_virtual_response_aliases_are_preserved(
    verified_settings, base, registry_data, monkeypatch
):
    responses, calls, settings = registry_record(
        verified_settings, base, registry_data, ["smoke-groq", "smoke-auto"]
    )
    assert [r.json()["model"] for r in responses] == ["smoke-groq", "smoke-groq"]
    assert all(r.headers["x-zerocost-recording"] == "recorded" for r in responses)
    assert len(calls) == 2 and ledger(settings) == ["COMMITTED", "COMMITTED"]
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base, aliases=("smoke-auto", "smoke-groq"))) as client:
        physical = client.post("/v1/chat/completions", headers=AUTH, json=body("smoke-groq"))
        virtual = client.post("/v1/chat/completions", headers=AUTH, json=body("smoke-auto"))
    assert physical.json()["model"] == "smoke-groq"
    assert virtual.json()["model"] == "smoke-groq"  # the selected physical public alias
    for response in (physical, virtual):
        text = response.text
        assert "g-one" not in text and "gpt-oss" not in text  # no target or provider ID


def test_unauthorized_resolved_alias_is_refused(
    verified_settings, base, registry_data, monkeypatch
):
    registry_record(verified_settings, base, registry_data, ["smoke-auto"])
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base, aliases=("smoke-auto",))) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body("smoke-auto"))
        unknown = client.post("/v1/chat/completions", headers=AUTH, json=body("smoke-groq"))
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "replay_alias_unauthorized"
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "model_not_found"


def test_expired_recording_is_refused(verified_settings, base, monkeypatch):
    record(record_settings(verified_settings, base), [body()])
    forbid_live(monkeypatch)
    settings = replay_settings(base)
    later = int(time.time()) + settings.storage_recording_retention_seconds + 1
    service = CompletionService(
        settings, None, store=open_protected_store(settings, clock=lambda: later)
    )
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.status_code == 404 and response.json()["error"]["code"] == "replay_expired"


@pytest.mark.parametrize("column", ["ciphertext", "alias"])
def test_corrupt_recording_is_refused(verified_settings, base, monkeypatch, column):
    settings = record_settings(verified_settings, base)
    record(settings, [body()])
    with sqlite3.connect(settings.storage_database) as db:
        if column == "ciphertext":
            db.execute("UPDATE entries SET ciphertext = zeroblob(length(ciphertext))")
        else:
            db.execute("UPDATE entries SET alias = 'second-alias'")
    forbid_live(monkeypatch)
    aliases = ("example-model", "second-alias")
    with replay_client(replay_settings(base, aliases=aliases)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "recording_integrity"
    assert ANSWER not in response.text


def test_replay_never_falls_back_on_miss_or_error(base, monkeypatch, verified_settings):
    record(record_settings(verified_settings, base), [body()])
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base)) as client:
        cases = {
            "miss": client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="unknown")),
            "mock-alias": client.post("/v1/chat/completions", headers=AUTH, json=body("mock-text")),
            "unauthorized-alias": client.post(
                "/v1/chat/completions", headers=AUTH, json=body("other-alias")
            ),
            "stream": client.post("/v1/chat/completions", headers=AUTH, json=body(stream=True)),
            "tools": client.post("/v1/chat/completions", headers=AUTH, json=body(tools=[TOOL])),
            "no-auth": client.post("/v1/chat/completions", json=body()),
        }
    expected = {
        "miss": (404, "replay_not_found"),
        "mock-alias": (404, "model_not_found"),
        "unauthorized-alias": (404, "model_not_found"),
        "stream": (400, "recording_unsupported"),
        "tools": (400, "recording_unsupported"),
        "no-auth": (401, "authentication_error"),
    }
    for name, response in cases.items():
        assert (response.status_code, response.json()["error"]["code"]) == expected[name], name
        assert response.headers["x-zerocost-synthetic"] == "replay"
    assert not Path(replay_settings(base).quota_database).exists()


@pytest.mark.asyncio
async def test_replay_touches_no_quota_cooldown_routing_or_credential(
    verified_settings, base, monkeypatch
):
    record(record_settings(verified_settings, base), [body()])
    forbid_live(monkeypatch)
    settings = replay_settings(base)
    service = build_service(settings)
    principal = service.storage_principal(GATEWAY_KEY)
    for payload in (body(), body(prompt="miss"), body("mock-text")):
        try:
            await service.complete(
                CompletionRequest.model_validate(payload), storage_principal=principal
            )
        except Exception as exc:
            assert getattr(exc, "status", None) in {404}
    assert service._quota_manager is None and service.routing_stats._data == {}
    assert not Path(settings.quota_database).exists()
    with pytest.raises(ZeroCostPolicyError):  # the live boundary still refuses REPLAY
        await service._execute(
            CompletionRequest.model_validate(body()),
            "r",
            service.target,
            Upstream(),
            lambda: "x",
            lambda: None,
        )


# --- accounting, failures and duplicates ----------------------------------------------


def test_storage_failure_after_completion_keeps_accounting_and_never_retries(
    verified_settings, base, monkeypatch
):
    settings = record_settings(verified_settings, base)
    service, upstream = record_service(settings)

    def broken(*args, **kwargs):
        raise StorageUnavailableError("database")

    monkeypatch.setattr(service.store, "put", broken)
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.status_code == 200 and upstream.calls == 1
    assert response.json()["choices"][0]["message"]["content"] == ANSWER
    assert response.headers["x-zerocost-recording"] == "not_recorded"
    assert response.headers["x-zerocost-recording-reason"] == "storage_unavailable"
    assert ledger(settings) == ["COMMITTED"] and recordings(settings) == 0


def test_storage_refusal_before_dispatch_spends_nothing(verified_settings, base, monkeypatch):
    settings = record_settings(verified_settings, base)
    service, upstream = record_service(settings)

    def broken(*args, **kwargs):
        raise StorageUnavailableError("database")

    monkeypatch.setattr(service.store, "exists", broken)
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "recording_unavailable"
    assert upstream.calls == 0 and ledger(settings) == []


def test_storage_budget_too_small_for_a_recording_is_refused_before_dispatch(
    verified_settings, base
):
    settings = record_settings(
        verified_settings, base, storage_budget_bytes=1048576, storage_max_entry_bytes=1048576
    )
    (response,), upstream, _ = record(settings, [body()])
    assert response.status_code == 507
    assert response.json()["error"]["code"] == "storage_budget_exhausted"
    assert upstream.calls == 0 and ledger(settings) == []


def test_duplicate_recording_is_refused_before_dispatch_and_preserved(
    verified_settings, base, monkeypatch
):
    settings = record_settings(verified_settings, base)
    (first, second), upstream, _ = record(settings, [body(), body()])
    assert first.headers["x-zerocost-recording"] == "recorded"
    assert second.status_code == 409 and second.json()["error"]["code"] == "recording_exists"
    assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"]  # no quota wasted
    (third,), _, _ = record(settings, [body()], Upstream(content="different text"))
    assert third.status_code == 409 and recordings(settings) == 1
    forbid_live(monkeypatch)
    with replay_client(replay_settings(base)) as client:
        replayed = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert replayed.json()["choices"][0]["message"]["content"] == ANSWER  # never overwritten


def test_expired_recording_may_be_recorded_again(verified_settings, base):
    settings = record_settings(verified_settings, base)
    record(settings, [body()])
    later = int(time.time()) + settings.storage_recording_retention_seconds + 1
    service, upstream = record_service(settings, Upstream(content="refreshed"), clock=lambda: later)
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert response.headers["x-zerocost-recording"] == "recorded" and upstream.calls == 1
    assert recordings(settings) == 1


@pytest.mark.asyncio
async def test_concurrent_duplicate_requests_dispatch_once(verified_settings, base):
    settings = record_settings(verified_settings, base)
    service, upstream = record_service(settings, Upstream(delay=0.2))
    principal = service.storage_principal(GATEWAY_KEY)

    async def one():
        headers = {}
        try:
            await service.complete(
                CompletionRequest.model_validate(body()),
                storage_principal=principal,
                response_headers=headers,
            )
            return headers["X-ZeroCost-Recording"]
        except Exception as exc:
            return exc.code

    results = sorted(await asyncio.gather(one(), one()))
    assert results == ["recorded", "recording_in_progress"]
    assert upstream.calls == 1 and ledger(settings) == ["COMMITTED"]


@pytest.mark.asyncio
async def test_a_recording_written_elsewhere_meanwhile_is_preserved(verified_settings, base):
    """Another gateway process records the same request while ours is in flight."""
    settings = record_settings(verified_settings, base)
    service, _ = record_service(settings, Upstream(delay=0.2))
    other, _ = record_service(settings, Upstream(content="other process text"))
    principal = service.storage_principal(GATEWAY_KEY)

    async def ours():
        headers = {}
        await service.complete(
            CompletionRequest.model_validate(body()),
            storage_principal=principal,
            response_headers=headers,
        )
        return headers

    async def theirs():
        await asyncio.sleep(0.05)
        await other.complete(CompletionRequest.model_validate(body()), storage_principal=principal)

    headers, _ = await asyncio.gather(ours(), theirs())
    assert headers == {
        "X-ZeroCost-Recording": "not_recorded",
        "X-ZeroCost-Recording-Reason": "recording_exists",
    }
    fingerprint = service._recording_fingerprint(
        CompletionRequest.model_validate(body()), principal
    )
    assert service.store.get(principal, "recording", fingerprint)[1].content == (
        "other process text"
    )
    assert ledger(settings) == ["COMMITTED", "COMMITTED"]  # both real executions accounted


# --- examples/record_replay_offline.py ----------------------------------------------

EXAMPLE = Path(__file__).parents[2] / "examples" / "record_replay_offline.py"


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
    result = run_example(tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "record_replay_offline: PASS" in result.stdout
    for step in range(1, 11):
        assert f"  ok  {step}. " in result.stdout
    assert sorted(os.listdir(tmp_path)) == []  # the temporary work directory was removed


def test_offline_example_refuses_any_zerocost_environment(tmp_path):
    result = run_example(tmp_path, {"ZEROCOST_STORAGE_KEY": "zgk1_not-a-real-key"})
    assert result.returncode != 0 and "Unset every ZEROCOST_" in result.stderr
    assert "PASS" not in result.stdout
