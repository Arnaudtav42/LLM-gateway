"""Adversarial checks for the common authorization and dispatch boundary."""

import copy
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    InvalidReservationError,
    UnsupportedCapabilityError,
    ZeroCostPolicyError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.quotas.manager import QuotaManager
from zerocost_gateway.quotas.models import DispatchBinding, QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository


class Clock:
    def __init__(self):
        self.now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


def quotas():
    return tuple(
        QuotaLimit.model_validate(
            {
                "id": metric.lower(),
                "scope_id": "shared",
                "metric": metric,
                "capacity": 1000,
                "window": {"type": "rolling", "duration_seconds": 60},
                "accounting_basis": "actual",
                "source": "local",
                "enabled": True,
                "allow_estimates": metric == "TOKENS",
            }
        )
        for metric in ("REQUESTS", "TOKENS")
    )


def request(alias="example-model"):
    return CompletionRequest(
        model=alias, messages=[{"role": "user", "content": "Hi"}], max_tokens=16
    )


@pytest.fixture
def bound(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "bound.db", clock=clock)
    limits = quotas()
    manager = QuotaManager(repo, limits)
    binding = DispatchBinding(
        "logical-one", "attempt-one", "target-one", "fingerprint", ("shared",)
    )
    reservation, _ = manager.reserve(("shared",), True, request(), "attempt-one", binding=binding)
    demand = manager.demand(limits, request())
    return clock, repo, manager, limits, binding, reservation, demand


@pytest.mark.parametrize(
    "modification",
    [
        {"logical_request_id": "other-logical"},
        {"attempt_id": "other-attempt"},
        {"target_id": "other-target"},
        {"target_fingerprint": "other-fingerprint"},
        {"scope_ids": ("other-scope",)},
    ],
)
def test_bound_reservation_rejects_wrong_identity(bound, modification):
    _, repo, _, limits, binding, reservation, demand = bound
    with pytest.raises(InvalidReservationError):
        repo.dispatch(
            reservation,
            binding.target_id,
            binding=replace(binding, **modification),
            limits=limits,
            demand=demand,
        )
    with repo._connect() as conn:
        assert (
            conn.execute("SELECT state FROM reservations WHERE id=?", (reservation,)).fetchone()[0]
            == "RESERVED"
        )


def test_missing_reused_and_wrong_demand_reservation_rejected(bound):
    _, repo, _, limits, binding, reservation, demand = bound
    with pytest.raises(InvalidReservationError):
        repo.dispatch("missing", binding.target_id, binding=binding, limits=limits, demand=demand)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(reservation, binding.target_id)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(
            reservation,
            binding.target_id,
            binding=binding,
            limits=limits,
            demand={**demand, "tokens": demand["tokens"] + 1},
        )
    repo.dispatch(reservation, binding.target_id, binding=binding, limits=limits, demand=demand)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(reservation, binding.target_id, binding=binding, limits=limits, demand=demand)


def test_expired_released_and_incomplete_reservations_rejected(bound):
    clock, repo, _, limits, binding, reservation, demand = bound
    with repo._connect() as conn:
        conn.execute(
            "DELETE FROM entries WHERE reservation_id=? AND limit_id=?", (reservation, "tokens")
        )
    with pytest.raises(InvalidReservationError):
        repo.dispatch(reservation, binding.target_id, binding=binding, limits=limits, demand=demand)
    repo.release(reservation)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(reservation, binding.target_id, binding=binding, limits=limits, demand=demand)
    second_binding = replace(binding, attempt_id="attempt-two")
    second = repo.reserve(limits, demand, "attempt-two", binding=second_binding)
    clock.now += timedelta(seconds=301)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(
            second, second_binding.target_id, binding=second_binding, limits=limits, demand=demand
        )


def test_old_unbound_reservation_cannot_authorize_bound_dispatch(bound):
    _, repo, _, limits, binding, _, demand = bound
    unbound = repo.reserve(limits, demand, "historical-unbound")
    with pytest.raises(InvalidReservationError):
        repo.dispatch(unbound, binding.target_id, binding=binding, limits=limits, demand=demand)
    with pytest.raises(InvalidReservationError):
        repo.dispatch(unbound, binding.target_id)


@pytest.mark.asyncio
async def test_common_boundary_rejects_wrong_target_with_zero_provider_calls(
    verified_settings, monkeypatch
):
    fake = FakeProvider()
    service = CompletionService(verified_settings, fake, lambda _: "synthetic")
    repo = service._get_quota_manager().repository
    original = repo.dispatch

    def mismatch(reservation, target_id=None, **kwargs):
        kwargs["binding"] = replace(kwargs["binding"], target_id="other-target")
        return original(reservation, target_id, **kwargs)

    monkeypatch.setattr(repo, "dispatch", mismatch)
    with pytest.raises(InvalidReservationError):
        await service.complete(request())
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_mutated_request_after_reservation_cannot_dispatch(verified_settings, monkeypatch):
    fake = FakeProvider()
    captured = []

    def resolve(_):
        captured[0].messages[0].content = "changed after reservation"
        return "synthetic"

    service = CompletionService(verified_settings, fake, resolve)
    manager = service._get_quota_manager()
    original = manager.reserve

    def capture(scopes, verified, req, request_id, **kwargs):
        captured.append(req)
        return original(scopes, verified, req, request_id, **kwargs)

    monkeypatch.setattr(manager, "reserve", capture)
    with pytest.raises(InvalidReservationError):
        await service.complete(request())
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_unverified_legacy_source_and_missing_context_fail_closed(verified_settings):
    fake = FakeProvider()
    settings = verified_settings.model_copy(update={"verification_source": "legacy"})
    with pytest.raises(ZeroCostPolicyError):
        await CompletionService(settings, fake, lambda _: "synthetic").complete(request())
    settings = verified_settings.model_copy(update={"legacy_context_window": None})
    with pytest.raises(UnsupportedCapabilityError):
        await CompletionService(settings, fake, lambda _: "synthetic").complete(request())
    settings = verified_settings.model_copy(update={"legacy_pricing_verified": False})
    with pytest.raises(ZeroCostPolicyError):
        await CompletionService(settings, fake, lambda _: "synthetic").complete(request())
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_physical_model_capability_and_openrouter_request_price(
    verified_settings, registry_data
):
    fake = FakeProvider()
    data = copy.deepcopy(registry_data)
    data["models"][0]["supported_parameters"] = ["max_tokens"]
    registry = Registry(GatewayConfig.model_validate(data))
    service = CompletionService(verified_settings, fake, lambda _: "synthetic", registry=registry)
    req = CompletionRequest(
        model="g-one", messages=[{"role": "user", "content": "Hi"}], temperature=0.2
    )
    with pytest.raises(UnsupportedCapabilityError):
        await service.complete(req)
    data["models"][3]["request_price"] = None
    registry = Registry(GatewayConfig.model_validate(data))
    service = CompletionService(verified_settings, fake, lambda _: "synthetic", registry=registry)
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request("o-one"))
    assert fake.calls == 0


def test_public_parameter_injection_rejected_with_zero_dispatch(verified_settings):
    fake = FakeProvider()
    app = create_app(
        verified_settings, CompletionService(verified_settings, fake, lambda _: "synthetic")
    )
    payload = {
        "model": "example-model",
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 16,
    }
    attacks = {
        "api_key": "synthetic-injected",
        "api_base": "https://evil.invalid",
        "base_url": "https://evil.invalid",
        "custom_llm_provider": "evil",
        "extra_headers": {"Authorization": "Bearer evil"},
        "provider": {"allow_fallbacks": True},
        "models": ["paid"],
        "billing": "paid",
        "credential_id": "other",
        "account_id": "other",
        "policy": {"free_only": False},
    }
    with TestClient(app) as client:
        for field, value in attacks.items():
            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={**payload, field: value},
            )
            assert (
                response.status_code == 400
                and response.json()["error"]["code"] == "invalid_request"
            )
            assert "synthetic-injected" not in response.text
            assert "evil.invalid" not in response.text
        for unsafe_model in ("https://evil.invalid/model", "../model", "groq/unapproved"):
            response = client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={**payload, "model": unsafe_model},
            )
            assert response.status_code == 400
    assert fake.calls == 0


@pytest.mark.parametrize("provider", ["gemini", "openrouter"])
@pytest.mark.asyncio
async def test_fixed_endpoint_explicit_key_no_redirect_or_proxy(provider, monkeypatch):
    import json
    import os

    import httpx

    from zerocost_gateway.domain.contracts import RoutingTarget
    from zerocost_gateway.domain.errors import ProviderResponseError
    from zerocost_gateway.providers.http_adapter import ENDPOINTS, HTTPProvider

    monkeypatch.setattr(
        os,
        "environ",
        {"HTTPS_PROXY": "http://evil.invalid", "GEMINI_API_KEY": "unrelated-synthetic"},
    )
    calls = []
    client_options = []
    real_client = httpx.AsyncClient

    def client_spy(*args, **kwargs):
        client_options.append(kwargs)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_spy)

    def respond(req):
        calls.append(req)
        return httpx.Response(302, headers={"location": "https://evil.invalid/steal"})

    model = "gemini-test" if provider == "gemini" else "example/model:free"
    upstream = None if provider == "gemini" else "example/endpoint"
    adapter = HTTPProvider(provider, model, 3, upstream, httpx.MockTransport(respond))
    target = RoutingTarget(provider, "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderResponseError) as error:
        await adapter.complete(request("alias"), target, "selected-synthetic-key")
    assert len(calls) == 1 and str(calls[0].url) == ENDPOINTS[provider]
    assert calls[0].headers["authorization"] == "Bearer selected-synthetic-key"
    assert "unrelated-synthetic" not in str(calls[0].headers)
    assert (
        client_options[0]["trust_env"] is False and client_options[0]["follow_redirects"] is False
    )
    assert client_options[0]["verify"] is True
    body = json.loads(calls[0].content)
    assert not {"tools", "plugins", "web_search", "extra_headers", "api_base"} & set(body)
    if provider == "openrouter":
        assert body["provider"]["only"] == ["example/endpoint"]
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}
    assert "selected-synthetic-key" not in str(error.value)


@pytest.mark.asyncio
async def test_groq_rejects_wrong_provider_and_never_follows_redirect(monkeypatch):
    import os

    import httpx

    from zerocost_gateway.domain.contracts import RoutingTarget
    from zerocost_gateway.domain.errors import ProviderUnavailableError
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

    monkeypatch.setattr(
        os, "environ", {"GROQ_API_KEY": "unrelated-synthetic", "HTTPS_PROXY": "http://evil.invalid"}
    )
    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(302, headers={"location": "https://evil.invalid/steal"})

    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3, httpx.MockTransport(respond))
    wrong = RoutingTarget("gemini", "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderUnavailableError):
        await adapter.complete(request("alias"), wrong, "selected-synthetic")
    assert not calls
    target = RoutingTarget("groq", "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderUnavailableError):
        await adapter.complete(request("alias"), target, "selected-synthetic")
    assert (
        len(calls) == 1 and str(calls[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    )
    assert calls[0].headers["authorization"] == "Bearer selected-synthetic"
    assert "unrelated-synthetic" not in str(calls[0].headers)


def test_provider_endpoints_are_read_only():
    from zerocost_gateway.providers.http_adapter import ENDPOINTS

    with pytest.raises(TypeError):
        ENDPOINTS["gemini"] = "https://evil.invalid"


@pytest.mark.asyncio
async def test_mismatched_adapter_is_rejected_before_provider_call(
    verified_settings, registry_data
):
    import httpx

    from zerocost_gateway.providers.http_adapter import HTTPProvider

    calls = []
    transport = httpx.MockTransport(lambda req: calls.append(req) or httpx.Response(200))
    wrong_provider = HTTPProvider("gemini", "gemini-test", 3, transport=transport)
    registry = Registry(GatewayConfig.model_validate(registry_data))
    service = CompletionService(
        verified_settings, wrong_provider, lambda _: "synthetic", registry=registry
    )
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request("g-one"))
    assert not calls


def test_unconfigured_gateway_authentication_fails_closed(verified_settings):
    settings = verified_settings.model_copy(update={"gateway_api_key": None})
    provider = FakeProvider()
    app = create_app(settings, CompletionService(settings, provider, lambda _: "synthetic"))
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer any"},
            json={"model": "example-model", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert response.status_code == 401 and response.headers["www-authenticate"] == "Bearer"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_quota_scope_change_after_reservation_cannot_dispatch(verified_settings):
    settings = verified_settings.model_copy()
    provider = FakeProvider()

    def resolver(_):
        settings.quota_scope_ids = ("changed-scope",)
        return "synthetic"

    service = CompletionService(settings, provider, resolver)
    with pytest.raises(InvalidReservationError):
        await service.complete(request())
    assert provider.calls == 0


def test_raw_secret_references_and_values_do_not_appear_in_representations():
    from pydantic import SecretStr

    from zerocost_gateway.domain.contracts import RoutingTarget
    from zerocost_gateway.security.guard import AuthorizationEvidence

    target = RoutingTarget("groq", "alias", "a", None, "c", (), "SENSITIVE_SECRET_REFERENCE")
    assert "SENSITIVE_SECRET_REFERENCE" not in repr(target)
    assert "synthetic-secret" not in repr(SecretStr("synthetic-secret"))
    evidence = AuthorizationEvidence(
        "owner_attested", "groq", None, None, "", "private-evidence-reference", False, False, False
    )
    assert "private-evidence-reference" not in repr(evidence)


@pytest.mark.asyncio
async def test_forged_execution_attempt_identity_never_invokes_provider(
    verified_settings, registry_data
):
    from zerocost_gateway.routing.models import ExecutionAttempt

    provider = FakeProvider()
    service = CompletionService(
        verified_settings,
        provider,
        lambda _: "synthetic",
        registry=Registry(GatewayConfig.model_validate(registry_data)),
    )
    invalid_attempts = [
        ExecutionAttempt("attempt", "parent", "m-one"),
        ExecutionAttempt("attempt", "wrong-parent", "g-one"),
        ExecutionAttempt("wrong-attempt", "parent", "g-one"),
    ]
    for attempt in invalid_attempts:
        with pytest.raises(InvalidReservationError):
            await service._registry_complete(
                request("g-one"), False, "attempt", attempt, logical_request_id="parent"
            )
    assert provider.calls == 0


def test_quota_policy_revision_drift_fails_closed(bound):
    from zerocost_gateway.domain.errors import QuotaConfigurationError

    _, repo, _, limits, binding, reservation, demand = bound
    changed = (limits[0].model_copy(update={"capacity": 1}), limits[1])
    with pytest.raises(QuotaConfigurationError):
        repo.dispatch(
            reservation, binding.target_id, binding=binding, limits=changed, demand=demand
        )
    with pytest.raises(QuotaConfigurationError):
        QuotaManager(repo, changed).availability("target-one", ("shared",), True, request())
    with repo._connect() as conn:
        assert (
            conn.execute("SELECT state FROM reservations WHERE id=?", (reservation,)).fetchone()[0]
            == "RESERVED"
        )


def test_scope_and_target_topology_changes_fail_closed(bound):
    from zerocost_gateway.domain.errors import QuotaConfigurationError

    _, repo, _, limits, binding, _, demand = bound
    additional = QuotaLimit.model_validate(
        {
            "id": "extra",
            "scope_id": "shared",
            "metric": "INPUT_TOKENS",
            "capacity": 100,
            "window": {"type": "rolling", "duration_seconds": 60},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
            "allow_estimates": True,
        }
    )
    with pytest.raises(QuotaConfigurationError):
        repo.reserve((*limits, additional), {**demand, "extra": 1}, "new-limit")
    changed = replace(binding, attempt_id="other-attempt", target_fingerprint="changed-config")
    with pytest.raises(InvalidReservationError):
        repo.reserve(limits, demand, changed.attempt_id, binding=changed)


@pytest.mark.asyncio
async def test_mutated_request_is_revalidated_before_reservation(verified_settings):
    from zerocost_gateway.domain.errors import InvalidRequestError

    provider = FakeProvider()
    req = request()
    req.messages.clear()
    with pytest.raises(InvalidRequestError):
        await CompletionService(verified_settings, provider, lambda _: "synthetic").complete(req)
    assert provider.calls == 0


def test_v2_reservation_migration_preserves_usage_but_cannot_authorize_target(tmp_path):
    import sqlite3

    path = tmp_path / "historical-v2.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE reservations (id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, "
            "state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, "
            "ended REAL, inflight INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute(
            "INSERT INTO reservations(id,request_id,state,created,expires) VALUES(?,?,?,?,?)",
            ("a" * 32, "old-attempt", "RESERVED", 1, 9999999999),
        )
        conn.execute("CREATE TABLE definitions (id TEXT PRIMARY KEY, signature TEXT NOT NULL)")
        conn.execute("INSERT INTO definitions(id,signature) VALUES('old-limit','historical')")
        conn.execute(
            "CREATE TABLE entries (reservation_id TEXT NOT NULL REFERENCES reservations(id), "
            "limit_id TEXT NOT NULL REFERENCES definitions(id), scope_id TEXT NOT NULL, "
            "reserved INTEGER NOT NULL, consumed INTEGER, PRIMARY KEY(reservation_id,limit_id))"
        )
        conn.execute(
            "INSERT INTO entries(reservation_id,limit_id,scope_id,reserved) VALUES(?,?,?,?)",
            ("a" * 32, "old-limit", "shared", 3),
        )
        conn.execute("PRAGMA user_version=2")
    repo = QuotaRepository(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4  # M06.2 schema
        assert conn.execute("SELECT state,logical_request_id FROM reservations").fetchone() == (
            "RESERVED",
            None,
        )
        assert conn.execute("SELECT reserved FROM entries").fetchone()[0] == 3
    binding = DispatchBinding("logical", "old-attempt", "target", "fingerprint", ("shared",))
    with pytest.raises(InvalidReservationError):
        repo.dispatch(
            "a" * 32,
            "target",
            binding=binding,
            limits=quotas(),
            demand={"requests": 1, "tokens": 30},
        )


@pytest.mark.asyncio
async def test_owner_legacy_project_evidence_must_match(owner_settings):
    provider = FakeProvider()
    settings = owner_settings.model_copy(
        update={"project_id": "project-a", "owner_attested_project_id": None}
    )
    service = CompletionService(settings, provider, lambda _: "synthetic")
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request(), owner_attested_local=True)
    assert provider.calls == 0
    settings = owner_settings.model_copy(
        update={"project_id": "project-a", "owner_attested_project_id": "project-a"}
    )
    service = CompletionService(settings, provider, lambda _: "synthetic")
    assert (await service.complete(request(), owner_attested_local=True))["choices"]
    assert provider.calls == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"legacy_verified_account_id": "other"},
        {"legacy_verified_project_id": "other"},
        {"legacy_verified_credential_id": "other"},
        {"legacy_verified_provider_model": "groq/other"},
    ],
)
@pytest.mark.asyncio
async def test_provider_verified_legacy_evidence_is_bound_to_target(verified_settings, changes):
    provider = FakeProvider()
    settings = verified_settings.model_copy(update=changes)
    with pytest.raises(ZeroCostPolicyError):
        await CompletionService(settings, provider, lambda _: "synthetic").complete(request())
    assert provider.calls == 0


def test_credential_reference_cannot_cross_account_or_project(registry_data):
    data = copy.deepcopy(registry_data)
    data["credentials"][2]["secret_reference"] = data["credentials"][0]["secret_reference"]
    with pytest.raises(ValueError) as error:
        Registry(GatewayConfig.model_validate(data))
    assert "GROQ_TEST_1" not in str(error.value)
    data = copy.deepcopy(registry_data)
    data["credentials"][1]["secret_reference"] = data["credentials"][0]["secret_reference"]
    with pytest.raises(ValueError):
        Registry(GatewayConfig.model_validate(data))


def test_bound_reconciliation_rejects_wrong_attempt_and_limit_set(bound):
    from zerocost_gateway.domain.contracts import TokenUsage

    _, repo, _, limits, binding, reservation, demand = bound
    repo.dispatch(reservation, binding.target_id, binding=binding, limits=limits, demand=demand)
    with pytest.raises(InvalidReservationError):
        repo.finish(
            reservation, limits, TokenUsage(2, 1, 3), binding=replace(binding, attempt_id="other")
        )
    with pytest.raises(InvalidReservationError):
        repo.finish(reservation, limits[:1], TokenUsage(2, 1, 3), binding=binding)
    with repo._connect() as conn:
        assert (
            conn.execute("SELECT state FROM reservations WHERE id=?", (reservation,)).fetchone()[0]
            == "DISPATCHED"
        )
    repo.finish(reservation, limits, TokenUsage(2, 1, 3), binding=binding)
    repo.finish(reservation, limits, TokenUsage(2, 1, 3), binding=binding)


@pytest.mark.asyncio
async def test_litellm_global_headers_cannot_override_selected_credential(monkeypatch):
    import httpx
    import litellm

    from zerocost_gateway.domain.contracts import RoutingTarget
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

    monkeypatch.setattr(
        litellm,
        "headers",
        {"Authorization": "Bearer unrelated-synthetic", "X-Secret": "unrelated-synthetic"},
    )
    calls = []

    def respond(req):
        calls.append(req)
        return httpx.Response(
            200,
            json={
                "id": "synthetic",
                "created": 1,
                "choices": [
                    {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                ],
            },
        )

    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3, httpx.MockTransport(respond))
    target = RoutingTarget("groq", "alias", "a", None, "c", (), "TEST_REF")
    result = await adapter.complete(request("alias"), target, "selected-synthetic")
    assert result.content == "ok" and len(calls) == 1
    assert calls[0].headers["authorization"] == "Bearer selected-synthetic"
    assert "x-secret" not in calls[0].headers
    assert "unrelated-synthetic" not in str(calls[0].headers)


@pytest.mark.parametrize("attack", ["endpoint", "header", "parameter"])
@pytest.mark.asyncio
async def test_litellm_transport_rejects_sdk_misdirection_before_network(monkeypatch, attack):
    import json

    import httpx
    import litellm

    from zerocost_gateway.domain.contracts import RoutingTarget
    from zerocost_gateway.domain.errors import ProviderUnavailableError
    from zerocost_gateway.providers.litellm_adapter import GROQ_ENDPOINT, LiteLLMProvider

    calls = []
    transport = httpx.MockTransport(lambda req: calls.append(req) or httpx.Response(200))
    req = request("alias")

    async def compromised(**kwargs):
        body = {
            "model": "openai/gpt-oss-20b",
            "messages": [m.model_dump() for m in req.messages],
            "max_tokens": req.max_tokens,
            "stream": False,
        }
        headers = {"Authorization": "Bearer selected-synthetic"}
        url = GROQ_ENDPOINT + "/chat/completions"
        if attack == "endpoint":
            url = "https://evil.invalid/chat/completions"
        if attack == "header":
            headers["X-Secret"] = "unrelated-synthetic"
        if attack == "parameter":
            body["tools"] = [{"type": "web_search"}]
        return await kwargs["client"].post(url, data=json.dumps(body), headers=headers)

    monkeypatch.setattr(litellm, "acompletion", compromised)
    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3, transport)
    target = RoutingTarget("groq", "alias", "a", None, "c", (), "TEST_REF")
    with pytest.raises(ProviderUnavailableError):
        await adapter.complete(req, target, "selected-synthetic")
    assert calls == []
