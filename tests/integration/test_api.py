import httpx
import pytest
from fastapi.testclient import TestClient
from openai import AsyncOpenAI

from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider


@pytest.fixture
def gateway(verified_settings):
    provider = FakeProvider()
    service = CompletionService(verified_settings, provider, lambda reference: "synthetic-secret")
    return create_app(verified_settings, service), provider


def test_auth_and_api(gateway, verified_settings):
    app, provider = gateway
    payload = {
        "model": "example-model",
        "messages": [{"role": "user", "content": "private prompt"}],
    }
    with TestClient(app) as client:
        for path, method in (("/v1/models", "get"), ("/v1/chat/completions", "post")):
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                response = getattr(client, method)(path, headers=headers)
                assert response.status_code == 401
                assert response.headers["www-authenticate"] == "Bearer"
                assert response.json()["error"]["code"] == "authentication_error"
        headers = {"Authorization": "Bearer gateway-test-secret"}
        models = client.get("/v1/models", headers=headers).json()["data"]
        assert [x["id"] for x in models] == ["example-model"]
        response = client.post("/v1/chat/completions", headers=headers, json=payload)
        assert response.status_code == 200
        assert response.json()["model"] == "example-model"
        assert "synthetic-secret" not in response.text
        assert "example-account" not in response.text
        assert provider.calls == 1
        for extra in (
            {"tools": []},
            {"stream": True},
            {"api_key": "untrusted"},
            {"api_base": "https://example.com"},
            {"messages": []},
        ):
            response = client.post(
                "/v1/chat/completions", headers=headers, json={**payload, **extra}
            )
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "invalid_request"
        assert provider.calls == 1
        response = client.post(
            "/v1/chat/completions",
            headers=headers,
            content=b"x" * (verified_settings.max_request_bytes + 1),
        )
        assert response.status_code == 413
        assert provider.calls == 1


@pytest.mark.parametrize(
    "error,status",
    [
        (ProviderAuthenticationError, 502),
        (ProviderRateLimitError, 429),
        (ProviderTimeoutError, 504),
        (ProviderUnavailableError, 503),
    ],
)
def test_provider_error_mapping(gateway, error, status):
    app, provider = gateway
    provider.error = error()
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={"model": "example-model", "messages": [{"role": "user", "content": "hello"}]},
        )
    assert response.status_code == status
    assert response.json()["error"]["code"] == error.code
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_openai_sdk_with_local_asgi_app(gateway):
    app, provider = gateway
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http_client:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=http_client,
            max_retries=0,
        ) as client:
            models = await client.models.list()
            response = await client.chat.completions.create(
                model="example-model", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
            )
    assert models.data[0].id == "example-model"
    assert response.choices[0].message.content == "Synthetic response"
    assert provider.calls == 1


def test_logging_does_not_expose_payload_or_secrets(gateway, caplog):
    import logging

    app, provider = gateway
    caplog.set_level(logging.INFO, logger="zerocost_gateway.requests")
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "example-model",
                "messages": [{"role": "user", "content": "sensitive-prompt"}],
            },
        )
    assert response.status_code == 200 and provider.calls == 1
    assert "sensitive-prompt" not in caplog.text
    assert "gateway-test-secret" not in caplog.text
    assert "synthetic-secret" not in caplog.text
    assert "Synthetic response" not in caplog.text


def test_retry_after_header_is_preserved_when_safe(gateway):
    app, provider = gateway
    provider.error = ProviderRateLimitError(retry_after=7)
    with TestClient(app) as client:
        response = client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={"model": "example-model", "messages": [{"role": "user", "content": "hello"}]},
        )
    assert response.status_code == 429
    assert response.headers["retry-after"] == "7"
