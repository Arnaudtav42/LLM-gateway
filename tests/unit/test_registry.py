import copy
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from pydantic import ValidationError

from zerocost_gateway.config.registry import ConfigError, GatewayConfig, Registry, load_config
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.credentials.manager import CredentialManager
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import ModelNotFoundError, ZeroCostPolicyError
from zerocost_gateway.providers.fake import FakeProvider


def registry(data):
    return Registry(GatewayConfig.model_validate(data))


def test_multiple_entities_scopes_and_isolation(registry_data):
    reg = registry(registry_data)
    assert len(reg.config.providers) == 3
    assert len(reg.config.accounts) == 4
    assert len(reg.config.models) == 4
    assert reg.get_project("g-project").account_id == "g-acct"
    assert reg.get_target("g-one").quota_scope_ids == ("g-shared",)
    assert reg.get_target("g-two").quota_scope_ids == ("g-shared",)
    assert reg.get_model("g-model").upstream_capabilities.tool_calling is True
    assert reg.get_model("g-model").gateway_capabilities.tool_calling is None
    with pytest.raises(ModelNotFoundError):
        reg.get_credential("unknown")
    with pytest.raises(ModelNotFoundError):
        reg.resolve_public_model("unknown")
    manager = CredentialManager(
        reg, lambda key: {"GROQ_TEST_1": "first-secret", "GROQ_TEST_2": "second-secret"}[key]
    )
    first = manager.resolve(reg.get_target("g-one"))
    second = manager.resolve(reg.get_target("g-two"))
    assert (
        first.get_secret_value() == "first-secret" and second.get_secret_value() == "second-secret"
    )
    assert "first-secret" not in repr(first) and "GROQ_TEST_1" not in repr(
        reg.get_credential("g-key-1")
    )
    assert "secret_reference" not in reg.get_credential("g-key-1").model_dump()


@pytest.mark.parametrize(
    "change",
    [
        lambda x: x["providers"].append(x["providers"][0]),
        lambda x: x["targets"][1].update(public_model_alias="g-one"),
        lambda x: x["targets"][0].update(provider_id="gemini"),
        lambda x: x["targets"][0].update(credential_id="m-key"),
        lambda x: x["targets"][0].update(quota_scope_ids=["unknown"]),
        lambda x: x["targets"][0].update(account_id="g-other"),
        lambda x: x["projects"][0].update(account_id="g-other"),
        lambda x: x["quota_scopes"][0].update(provider_id="gemini"),
        lambda x: x["verification_evidence"][0].update(account_id="g-other"),
        lambda x: x["verification_evidence"][0].update(model_id="m-model"),
        lambda x: x["accounts"][0].update(enabled=False),
        lambda x: x["models"][2].update(external_model_id="https://evil.invalid"),
        lambda x: x["models"][3].update(external_model_id="openrouter/auto"),
        lambda x: x["models"][3].update(external_model_id="openrouter/free"),
        lambda x: x["models"][3].update(external_model_id="openrouter/auto:free"),
        lambda x: x["verification_evidence"][0].update(
            documentation_reference="https://console.groq.com.evil.invalid/"
        ),
        lambda x: x["targets"][3].update(openrouter_provider=None),
        lambda x: x["targets"][0].update(verification_evidence_id=None),
        lambda x: x["verification_evidence"][3].update(upstream_provider="evil/provider"),
    ],
)
def test_invalid_references_fail_startup(registry_data, change):
    data = copy.deepcopy(registry_data)
    change(data)
    with pytest.raises((ConfigError, ValidationError)):
        registry(data)


def test_yaml_loader_errors_are_sanitized(tmp_path, registry_data):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(registry_data))
    assert len(load_config(path).list_public_models()) == 4
    for body in (
        "providers: []\nproviders: []\n",
        "providers: [\n",
        "unknown: secret-sensitive-value\n",
        "policies: {live_enabled: maybe-secret}\n",
    ):
        path.write_text(body)
        with pytest.raises(ConfigError) as error:
            load_config(path)
        assert "secret-sensitive-value" not in str(error.value)
        assert "maybe-secret" not in str(error.value)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        lambda x: x["verification_evidence"][0].update(free_tier_verified=False),
        lambda x: x["verification_evidence"][0].update(billing_protection_verified=False),
        lambda x: x["verification_evidence"][0].update(
            expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        ),
        lambda x: x["policies"].update(paid_fallback_enabled=True),
        lambda x: x["models"][0].update(prompt_price=0.1),
    ],
)
async def test_guard_denies_before_provider(registry_data, verified_settings, change):
    data = copy.deepcopy(registry_data)
    change(data)
    reg = registry(data)
    fake = FakeProvider()
    service = CompletionService(verified_settings, fake, lambda _: "synthetic", registry=reg)
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(
            CompletionRequest(
                model="g-one", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
            )
        )
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_explicit_alias_dispatch_without_fallback(registry_data, verified_settings):
    reg = registry(registry_data)
    fake = FakeProvider()
    service = CompletionService(verified_settings, fake, lambda _: "synthetic", registry=reg)
    assert set(service.available_models()) == {"g-one", "g-two", "m-one", "o-one"}
    response = await service.complete(
        CompletionRequest(
            model="m-one", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
        )
    )
    assert response["model"] == "m-one" and fake.calls == 1
    with pytest.raises(ModelNotFoundError):
        await service.complete(
            CompletionRequest(model="unknown", messages=[{"role": "user", "content": "Hi"}])
        )
    assert fake.calls == 1


def test_illustrative_config_loads_without_enabling_targets():
    assert load_config("config/gateway.example.yaml").list_public_models() == ()


def test_multiple_overlapping_scopes_and_unrelated_scope_rejected(registry_data):
    data = copy.deepcopy(registry_data)
    data["quota_scopes"].append(
        {
            "id": "model-scope",
            "provider_id": "groq",
            "scope_type": "model",
            "entity_ids": ["g-model"],
        }
    )
    data["targets"][0]["quota_scope_ids"].append("model-scope")
    assert len(registry(data).get_target("g-one").quota_scope_ids) == 2
    data["targets"][1]["quota_scope_ids"].append("model-scope")
    with pytest.raises(ConfigError):
        registry(data)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "modification,local,allowed",
    [
        ({"payment_method": "none", "local_development_authorized": True}, True, True),
        ({"payment_method": "none", "local_development_authorized": True}, False, False),
        ({"payment_method": "registered", "local_development_authorized": True}, True, False),
        ({"payment_method": "none", "local_development_authorized": False}, True, False),
        (
            {
                "payment_method": "none",
                "local_development_authorized": True,
                "no_charge_confirmed": False,
            },
            True,
            False,
        ),
    ],
)
async def test_owner_attestation_local_policy(
    registry_data, verified_settings, modification, local, allowed
):
    data = copy.deepcopy(registry_data)
    data["verification_evidence"][0].update(
        source="owner_attested",
        expires_at=(datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(),
        **modification,
    )
    fake = FakeProvider()
    service = CompletionService(
        verified_settings,
        fake,
        lambda _: "synthetic",
        registry=registry(data),
    )
    request = CompletionRequest(
        model="g-one", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
    )
    if allowed:
        await service.complete(request, owner_attested_local=local)
        assert fake.calls == 1
    else:
        with pytest.raises(ZeroCostPolicyError):
            await service.complete(request, owner_attested_local=local)
        assert fake.calls == 0


@pytest.mark.asyncio
async def test_openrouter_byok_rejected_without_call(registry_data, verified_settings):
    data = copy.deepcopy(registry_data)
    data["verification_evidence"][3]["byok_disabled"] = False
    fake = FakeProvider()
    service = CompletionService(
        verified_settings, fake, lambda _: "synthetic", registry=registry(data)
    )
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(
            CompletionRequest(model="o-one", messages=[{"role": "user", "content": "Hi"}])
        )
    assert fake.calls == 0


def test_multiple_projects_and_credentials_under_one_account(registry_data):
    data = copy.deepcopy(registry_data)
    data["projects"].append({"id": "second-project", "account_id": "g-acct", "enabled": True})
    data["credentials"][1]["project_id"] = "second-project"
    data["targets"][1]["project_id"] = "second-project"
    data["verification_evidence"][1]["project_id"] = "second-project"
    reg = registry(data)
    assert reg.get_project("g-project").account_id == reg.get_project("second-project").account_id
    assert reg.get_target("g-one").credential_id != reg.get_target("g-two").credential_id


@pytest.mark.asyncio
async def test_live_validation_template_loads_and_fails_closed(verified_settings):
    """The M06-V owner template is sanitized and refuses live use until edited."""
    reg = load_config("config/live-validation.example.yaml")
    config = reg.config
    assert reg.list_public_models() == ()
    assert not config.policies.live_enabled and not config.policies.paid_fallback_enabled
    groups = (config.providers, config.accounts, config.projects, config.credentials)
    assert not any(item.enabled for group in groups for item in group)
    assert not any(item.enabled for item in (*config.models, *config.targets))
    assert not any(item.enabled for item in (*config.quota_limits, *config.virtual_models))
    assert not any(target.quota_scopes_verified for target in config.targets)
    assert all(
        model.prompt_price is None
        and model.completion_price is None
        and model.request_price is None
        and model.pricing_verified_at is None
        for model in config.models
    )
    now = datetime.now(timezone.utc)
    assert all(evidence.expires_at < now for evidence in config.verification_evidence)
    assert all(
        not (e.free_tier_verified or e.billing_protection_verified or e.no_charge_confirmed)
        for e in config.verification_evidence
    )
    assert {c.secret_reference for c in config.credentials} == {
        "ZC_GROQ_KEY",
        "ZC_GEMINI_KEY",
        "ZC_OPENROUTER_KEY",
    }
    fake = FakeProvider()
    service = CompletionService(
        verified_settings, None, lambda _: "synthetic", reg, lambda target, model: fake
    )
    for alias in ("smoke-groq", "smoke-gemini", "smoke-openrouter", "smoke-auto"):
        request = CompletionRequest(
            model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=4
        )
        with pytest.raises((ZeroCostPolicyError, ModelNotFoundError)):
            await service.complete(request, owner_attested_local=True)
    assert fake.calls == 0


def _completed_live_template(now):
    """Synthetic stand-in for an owner-completed template; values are not provider facts."""
    data = yaml.safe_load(open("config/live-validation.example.yaml", encoding="utf-8"))
    for group in (
        "providers",
        "accounts",
        "projects",
        "credentials",
        "models",
        "targets",
        "quota_limits",
        "virtual_models",
    ):
        for item in data[group]:
            item["enabled"] = True
    for account in data["accounts"]:
        account.update(billing_policy="free_only", authorization_status="authorized")
    for model, external in zip(
        data["models"],
        ("groq/synthetic-model", "gemini-synthetic", "synthetic/model:free"),
        strict=True,
    ):
        model.update(
            external_model_id=external,
            context_window=8192,
            maximum_output_tokens=64,
            prompt_price=0,
            completion_price=0,
            request_price=0,
            pricing_verified_at=(now - timedelta(minutes=1)).isoformat(),
        )
    for evidence in data["verification_evidence"]:
        evidence.update(
            free_tier_verified=True,
            billing_protection_verified=True,
            no_charge_confirmed=True,
            account_plan="free",
            payment_method="none",
            local_development_authorized=True,
            verified_at=(now - timedelta(minutes=2)).isoformat(),
            expires_at=(now + timedelta(hours=20)).isoformat(),
        )
        if evidence["provider_id"] == "openrouter":
            evidence.update(byok_disabled=True, upstream_provider="synthetic/endpoint")
    for target in data["targets"]:
        target["quota_scopes_verified"] = True
        if target["provider_id"] == "openrouter":
            target["openrouter_provider"] = "synthetic/endpoint"
    data["policies"]["live_enabled"] = True
    return data


# Must match the routing snippet in docs/milestones/M06_VALIDATION_REPORT.md (test D).
ROUTING_SMOKE_SNIPPET = """
quota_scopes:
  - {id: smoke-exhaustion, provider_id: groq, scope_type: credential, entity_ids: [owner-groq-key]}
quota_limits:
  - {id: smoke-exhaustion-requests, scope_id: smoke-exhaustion, metric: REQUESTS, capacity: 1,
     window: {type: rolling, duration_seconds: 86400}, accounting_basis: actual, source: local,
     enabled: true}
routing_profiles:
  - {id: smoke-priority, strategy: balanced, weights: {priority: 1}, max_provider_attempts: 1,
     max_candidate_evaluations: 3, deadline_seconds: 30, allow_rate_limit_fallback: false}
virtual_models:
  - {id: smoke-route, routing_profile_id: smoke-priority,
     target_ids: [owner-groq-target, owner-gemini-target], enabled: true}
"""


@pytest.mark.asyncio
async def test_completed_live_template_and_routing_snippet_behave_as_documented(tmp_path):
    from zerocost_gateway.domain.errors import LocalQuotaExhausted
    from zerocost_gateway.settings import Settings

    now = datetime.now(timezone.utc)
    data = _completed_live_template(now)
    for group, items in yaml.safe_load(ROUTING_SMOKE_SNIPPET).items():
        data[group] += items
    settings = Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        verification_source="owner_attested",
        quota_database=str(tmp_path / "routing.sqlite3"),
    )
    fake = FakeProvider()
    service = CompletionService(
        settings, None, lambda _: "synthetic", registry(data), lambda target, model: fake
    )

    async def ask(alias):
        request = CompletionRequest(
            model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=8
        )
        return (await service.complete(request, owner_attested_local=True))["model"]

    assert [await ask(a) for a in ("smoke-gemini", "smoke-openrouter")] == [
        "smoke-gemini",
        "smoke-openrouter",
    ]
    assert await ask("smoke-route") == "smoke-groq"
    assert await ask("smoke-route") == "smoke-gemini"
    calls = fake.calls
    with pytest.raises(LocalQuotaExhausted):
        await ask("smoke-groq")
    assert fake.calls == calls
    # The owner-attested template refuses the normal (non-loopback) entry point.
    request = CompletionRequest(
        model="smoke-gemini", messages=[{"role": "user", "content": "x"}], max_tokens=8
    )
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request)
    assert fake.calls == calls
