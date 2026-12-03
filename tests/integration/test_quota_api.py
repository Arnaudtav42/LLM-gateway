import asyncio

import httpx
import pytest
import yaml

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider


@pytest.mark.asyncio
async def test_exhaustion_returns_429_and_never_dispatches_again(verified_settings):
    policy = yaml.safe_load(open(verified_settings.quota_policy_file))
    policy["quota_limits"][0]["capacity"] = 1
    with open(verified_settings.quota_policy_file, "w") as stream:
        yaml.safe_dump(policy, stream)
    provider = FakeProvider()
    service = CompletionService(verified_settings, provider, lambda _: "synthetic-key")
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        headers = {"Authorization": "Bearer gateway-test-secret"}
        payload = {
            "model": "example-model",
            "messages": [{"role": "user", "content": "Hi"}],
            "max_tokens": 16,
        }
        one = await client.post("/v1/chat/completions", headers=headers, json=payload)
        two = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert one.status_code == 200 and two.status_code == 429
    assert two.json()["error"]["code"] == "local_quota_exhausted"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_legacy_and_registry_without_quota_deny_before_dispatch(
    verified_settings, registry_data
):
    no_policy = verified_settings.model_copy(update={"quota_policy_file": None})
    provider = FakeProvider()
    legacy = CompletionService(no_policy, provider, lambda _: "synthetic")
    registry_data["quota_limits"] = []
    registry = Registry(GatewayConfig.model_validate(registry_data))
    configured = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=registry
    )
    for service, alias in ((legacy, "example-model"), (configured, "g-one")):
        app = create_app(verified_settings, service)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://local"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={
                    "model": alias,
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 16,
                },
            )
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "quota_configuration"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_concurrent_aliases_share_quota_without_oversubscription(
    verified_settings, registry_data
):
    next(x for x in registry_data["quota_limits"] if x["id"] == "g-shared-requests")["capacity"] = 5
    registry = Registry(GatewayConfig.model_validate(registry_data))
    provider = FakeProvider()
    service = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=registry
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:

        async def send(number):
            return await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={
                    "model": "g-one" if number % 2 else "g-two",
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 16,
                },
            )

        responses = await asyncio.gather(*(send(n) for n in range(20)))
    assert sum(r.status_code == 200 for r in responses) == 5
    assert sum(r.status_code == 429 for r in responses) == 15
    assert provider.calls == 5


@pytest.mark.asyncio
async def test_storage_failure_prevents_provider_call(verified_settings, tmp_path):
    settings = verified_settings.model_copy(update={"quota_database": str(tmp_path)})
    provider = FakeProvider()
    service = CompletionService(settings, provider, lambda _: "synthetic")
    app = create_app(settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "example-model",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "quota_persistence"
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_rate_limit_cooldown_does_not_retry(verified_settings):
    from zerocost_gateway.domain.errors import ProviderRateLimitError

    provider = FakeProvider(error=ProviderRateLimitError(30))
    service = CompletionService(verified_settings, provider, lambda _: "synthetic")
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        headers = {"Authorization": "Bearer gateway-test-secret"}
        payload = {
            "model": "example-model",
            "messages": [{"role": "user", "content": "Hi"}],
            "max_tokens": 16,
        }
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        second = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert first.status_code == 429 and first.headers["retry-after"] == "30"
    assert first.json()["error"]["code"] == "provider_rate_limit"
    assert second.json()["error"]["code"] == "local_quota_exhausted"
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_quota_database_excludes_prompt_and_provider_key(verified_settings):
    from zerocost_gateway.domain.contracts import CompletionRequest

    provider = FakeProvider("synthetic response secret")
    service = CompletionService(verified_settings, provider, lambda _: "synthetic-provider-key")
    await service.complete(
        CompletionRequest(
            model="example-model",
            messages=[{"role": "user", "content": "sensitive synthetic prompt"}],
            max_tokens=16,
        )
    )
    data = open(verified_settings.quota_database, "rb").read()
    assert b"sensitive synthetic prompt" not in data
    assert b"synthetic-provider-key" not in data
    assert b"synthetic response secret" not in data


@pytest.mark.asyncio
async def test_reconciliation_failure_does_not_repeat_dispatch(verified_settings, monkeypatch):
    import sqlite3

    from zerocost_gateway.domain.errors import QuotaPersistenceError
    from zerocost_gateway.quotas.repository import QuotaRepository

    provider = FakeProvider()
    service = CompletionService(verified_settings, provider, lambda _: "synthetic-key")
    app = create_app(verified_settings, service)

    def fail_finish(*args, **kwargs):
        raise QuotaPersistenceError()

    monkeypatch.setattr(QuotaRepository, "finish", fail_finish)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "example-model",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "quota_persistence"
    assert provider.calls == 1
    with sqlite3.connect(verified_settings.quota_database) as connection:
        assert connection.execute("SELECT state FROM reservations").fetchone()[0] == "DISPATCHED"
    QuotaRepository(verified_settings.quota_database).recover()
    with sqlite3.connect(verified_settings.quota_database) as connection:
        assert connection.execute("SELECT state FROM reservations").fetchone()[0] == "UNKNOWN"


@pytest.mark.asyncio
async def test_successful_provider_zero_remaining_header_creates_cooldown(
    verified_settings, registry_data
):
    import time

    from zerocost_gateway.providers.http_adapter import HTTPProvider

    registry = Registry(GatewayConfig.model_validate(registry_data))
    seen = []

    def upstream(request):
        seen.append(request)
        return httpx.Response(
            200,
            headers={
                "x-ratelimit-remaining": "0",
                "x-ratelimit-reset": str(int((time.time() + 60) * 1000)),
            },
            json={
                "id": "synthetic",
                "created": 1,
                "choices": [
                    {"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    transport = httpx.MockTransport(upstream)

    def factory(target, model):
        return HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        )

    service = CompletionService(
        verified_settings, None, lambda _: "synthetic", registry=registry, provider_factory=factory
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        body = {"model": "o-one", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}
        headers = {"Authorization": "Bearer gateway-test-secret"}
        first = await client.post("/v1/chat/completions", headers=headers, json=body)
        second = await client.post("/v1/chat/completions", headers=headers, json=body)
    assert first.status_code == 200 and second.status_code == 429
    assert second.json()["error"]["code"] == "local_quota_exhausted"
    assert len(seen) == 1
