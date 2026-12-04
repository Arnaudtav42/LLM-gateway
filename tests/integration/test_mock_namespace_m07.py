"""M07.1 review: the public alias prefix ``mock-`` is reserved for synthetic scenarios.

Live configuration may not use it (physical, virtual or legacy alias; any case), the
configuration is refused rather than renamed, and a reserved alias never reaches a live
provider even if startup validation were bypassed. Synthetic data only; no private
registry is read.
"""

import copy

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_virtual_client_compat import completion, configure, ledger, service_for, text_request

from zerocost_gateway.config.registry import ConfigError, GatewayConfig, Registry, load_config
from zerocost_gateway.core.mock import MOCK_SCENARIOS
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest, is_reserved_mock_alias
from zerocost_gateway.domain.errors import ModelNotFoundError, ZeroCostPolicyError
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.settings import Settings

RESERVED = ("mock-text", "mock-live", "MOCK-text", "Mock-Agent", "mock-")
ALLOWED = ("smoke-mock", "mockery", "mock_text", "mock.text", "mocktext", "my-mock-text")
TEXT = {"role": "assistant", "content": "Hello!"}


def test_namespace_rule():
    assert all(is_reserved_mock_alias(alias) for alias in RESERVED)
    assert not any(is_reserved_mock_alias(alias) for alias in ALLOWED)
    assert all(is_reserved_mock_alias(alias) for alias in MOCK_SCENARIOS)
    assert not is_reserved_mock_alias(None) and not is_reserved_mock_alias("")


def registry_with(registry_data, *, physical=None, virtual=None, enabled=True):
    data = copy.deepcopy(registry_data)
    if physical is not None:
        data["targets"][0]["public_model_alias"] = physical
        data["targets"][0]["enabled"] = enabled
    if virtual is not None:
        data["routing_profiles"] = [{"id": "p", "strategy": "balanced"}]
        data["virtual_models"] = [
            {"id": virtual, "routing_profile_id": "p", "target_ids": [data["targets"][0]["id"]]}
        ]
    return data


@pytest.mark.parametrize("alias", RESERVED[:4])
@pytest.mark.parametrize("enabled", [True, False])
def test_reserved_physical_live_alias_is_refused(registry_data, alias, enabled):
    data = registry_with(registry_data, physical=alias, enabled=enabled)
    with pytest.raises(ConfigError) as error:
        Registry(GatewayConfig.model_validate(data))
    assert str(error.value) == "Public alias uses the reserved mock- namespace"
    assert alias not in str(error.value)


@pytest.mark.parametrize("alias", RESERVED[:4])
def test_reserved_virtual_live_alias_is_refused(registry_data, alias):
    with pytest.raises(ConfigError, match="reserved mock- namespace"):
        Registry(GatewayConfig.model_validate(registry_with(registry_data, virtual=alias)))


def test_registry_file_is_refused_at_live_startup_without_renaming(
    registry_data, verified_settings, tmp_path
):
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(registry_with(registry_data, physical="mock-text")))
    with pytest.raises(ConfigError) as error:
        load_config(path)
    assert "mock-text" not in str(error.value)
    settings = verified_settings.model_copy(
        update={"registry_file": str(path), "quota_policy_file": None}
    )
    with pytest.raises(ConfigError):
        build_service(settings)
    assert "mock-text" in path.read_text()  # the configuration file is never rewritten


@pytest.mark.parametrize("mode", ["live", "mock", "replay", "record"])
@pytest.mark.parametrize("alias", ["mock-text", "MOCK-Live"])
def test_reserved_legacy_alias_is_refused_at_startup(verified_settings, tmp_path, mode, alias):
    changes = {"public_model": alias, "execution_mode": mode}
    if mode != "live":
        changes.update(live_inference_enabled=False, quota_policy_file=None)
    with pytest.raises(ExecutionModeConfigurationError) as error:
        build_service(verified_settings.model_copy(update=changes))
    assert alias not in str(error.value)


@pytest.mark.asyncio
async def test_reserved_legacy_alias_never_dispatches_even_if_startup_is_bypassed(
    verified_settings,
):
    """CompletionService built directly (no build_service): the runtime guards still hold."""
    settings = verified_settings.model_copy(update={"public_model": "mock-text"})
    fake, resolved = FakeProvider(), []
    service = CompletionService(settings, fake, lambda ref: resolved.append(ref) or "x")
    with pytest.raises(ModelNotFoundError):
        await service.complete(CompletionRequest.model_validate(text_body("mock-text")))
    assert service.available_models() == []
    # The dispatch boundary itself refuses the reserved alias.
    with pytest.raises(ZeroCostPolicyError) as error:
        await service._execute(
            CompletionRequest.model_validate(text_body("mock-text")),
            "r",
            service.target,
            fake,
            lambda: "x",
            lambda: None,
        )
    assert error.value.reason == "dispatch_denied"
    assert fake.calls == 0 and resolved == [] and service._quota_manager is None


@pytest.mark.asyncio
async def test_registry_dispatch_boundary_refuses_reserved_alias(registry_data, verified_settings):
    registry = configure(registry_data)
    service, calls = service_for(registry, verified_settings, [])
    request = CompletionRequest.model_validate(text_body("mock-text"))
    with pytest.raises(ZeroCostPolicyError) as error:
        await service._registry_complete(request, False, "r")
    assert error.value.reason == "dispatch_denied" and calls == []


def text_body(model):
    return {"model": model, "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["mock-text", "mock-unknown", "MOCK-agent", "mock-"])
async def test_mock_prefixed_requests_never_reach_a_live_provider(
    registry_data, verified_settings, alias
):
    registry = configure(registry_data)
    service, calls = service_for(registry, verified_settings, [])
    with pytest.raises(ModelNotFoundError):
        await service.complete(CompletionRequest.model_validate(text_body(alias)))
    assert calls == [] and ledger(verified_settings) == ([], set())
    assert not any(is_reserved_mock_alias(a) for a in service.available_models())


def test_unknown_mock_prefixed_alias_over_http_in_both_modes(verified_settings, tmp_path):
    fake = FakeProvider()
    live = CompletionService(verified_settings, fake, lambda ref: "synthetic-secret")
    with TestClient(create_app(verified_settings, live)) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json=text_body("mock-unknown"),
        )
        assert response.status_code == 404 and "x-zerocost-synthetic" not in response.headers
    mock = Settings(
        _env_file=None,
        gateway_api_key=SecretStr("k"),
        quota_database=str(tmp_path / "never.sqlite3"),
    )
    with TestClient(create_app(mock)) as client:
        auth = {"Authorization": "Bearer k"}
        response = client.post("/v1/chat/completions", headers=auth, json=text_body("mock-nope"))
        assert response.status_code == 404
        # Valid synthetic aliases remain usable.
        ok = client.post("/v1/chat/completions", headers=auth, json=text_body("mock-text"))
        assert ok.status_code == 200 and ok.headers["x-zerocost-synthetic"] == "mock"
    assert fake.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ALLOWED)
async def test_existing_valid_live_aliases_are_unaffected(registry_data, verified_settings, alias):
    data = registry_with(registry_data, physical=alias)
    registry = Registry(GatewayConfig.model_validate(data))
    text = completion(TEXT, "stop")
    service, calls = service_for(registry, verified_settings, [text])
    response = await service.complete(text_request(alias))
    assert response["model"] == alias and len(calls) == 1
    assert "system_fingerprint" not in response


@pytest.mark.asyncio
async def test_configured_physical_and_virtual_aliases_still_work(registry_data, verified_settings):
    registry = configure(registry_data)
    text = completion(TEXT, "stop")
    service, calls = service_for(registry, verified_settings, [text, text])
    assert (await service.complete(text_request("smoke-groq")))["model"] == "smoke-groq"
    assert (await service.complete(text_request("smoke-auto")))["model"] == "smoke-groq"
    assert len(calls) == 2
