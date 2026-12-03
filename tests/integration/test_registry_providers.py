import asyncio
import json
from collections import Counter

import httpx
import pytest
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import ENDPOINTS, HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider


def upstream_response():
    return {
        "id": "chatcmpl-test",
        "created": 123,
        "object": "chat.completion",
        "model": "upstream",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "synthetic response"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
    }


@pytest.mark.asyncio
async def test_concurrent_explicit_targets_use_correct_endpoints_and_keys(
    registry_data, verified_settings
):
    reg = Registry(GatewayConfig.model_validate(registry_data))
    seen = []
    secrets = {
        "GROQ_TEST_1": "g-secret-one",
        "GROQ_TEST_2": "g-secret-two",
        "GEMINI_TEST_KEY": "m-secret",
        "OPENROUTER_TEST_KEY": "o-secret",
    }

    def respond(request):
        seen.append(
            (str(request.url), request.headers["authorization"], json.loads(request.content))
        )
        return httpx.Response(200, json=upstream_response())

    transport = httpx.MockTransport(respond)

    def factory(target, model):
        if target.provider_id == "groq":
            return LiteLLMProvider(model.external_model_id, 3.0, transport)
        return HTTPProvider(
            target.provider_id, model.external_model_id, 3.0, target.openrouter_provider, transport
        )

    service = CompletionService(
        verified_settings, None, lambda ref: secrets[ref], registry=reg, provider_factory=factory
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:

        async def call(alias):
            return await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={
                    "model": alias,
                    "messages": [{"role": "user", "content": "hello"}],
                    "max_tokens": 16,
                },
            )

        responses = await asyncio.gather(
            *(call(alias) for alias in ("g-one", "g-two", "m-one", "o-one"))
        )
        listing = await client.get(
            "/v1/models", headers={"Authorization": "Bearer gateway-test-secret"}
        )
    assert all(r.status_code == 200 for r in responses), [
        (r.status_code, r.json().get("error", {}).get("code")) for r in responses
    ]
    assert len(seen) == 4
    assert Counter(url for url, _, _ in seen) == Counter(
        {
            "https://api.groq.com/openai/v1/chat/completions": 2,
            ENDPOINTS["gemini"]: 1,
            ENDPOINTS["openrouter"]: 1,
        }
    )
    assert {auth for _, auth, _ in seen} == {f"Bearer {s}" for s in secrets.values()}
    groq = [(auth, body) for url, auth, body in seen if url.startswith("https://api.groq.com/")]
    assert {auth for auth, _ in groq} == {"Bearer g-secret-one", "Bearer g-secret-two"}
    gemini = next((auth, body) for url, auth, body in seen if url == ENDPOINTS["gemini"])
    assert gemini[0] == "Bearer m-secret" and gemini[1]["model"] == "gemini-test-model"
    router = next((auth, body) for url, auth, body in seen if url == ENDPOINTS["openrouter"])
    assert router[0] == "Bearer o-secret" and router[1]["model"] == "example/model:free"
    assert router[1]["provider"] == {
        "only": ["example/endpoint"],
        "allow_fallbacks": False,
        "require_parameters": True,
        "max_price": {"prompt": 0, "completion": 0, "request": 0},
    }
    assert set(x["id"] for x in listing.json()["data"]) == {"g-one", "g-two", "m-one", "o-one"}
    assert not any(
        value in listing.text for value in ("g-acct", "g-key-1", "GROQ_TEST_1", "g-secret-one")
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gemini", "openrouter"])
@pytest.mark.parametrize(
    "mode,error",
    [
        ("auth", ProviderAuthenticationError),
        ("rate", ProviderRateLimitError),
        ("timeout", ProviderTimeoutError),
        ("connect", ProviderUnavailableError),
        ("malformed", ProviderResponseError),
        ("redirect", ProviderResponseError),
    ],
)
async def test_provider_errors_do_not_retry_or_leak(provider, mode, error):
    calls = []

    def respond(request):
        calls.append(request)
        if mode == "timeout":
            raise httpx.ReadTimeout("synthetic secret", request=request)
        if mode == "connect":
            raise httpx.ConnectError("synthetic secret", request=request)
        if mode == "malformed":
            return httpx.Response(200, json={"choices": []})
        if mode == "redirect":
            return httpx.Response(302, headers={"location": "https://evil.invalid"})
        return httpx.Response(
            401 if mode == "auth" else 429, json={"error": {"message": "synthetic secret"}}
        )

    adapter = HTTPProvider(
        provider,
        "gemini-test-model" if provider == "gemini" else "example/model:free",
        3.0,
        "example/endpoint" if provider == "openrouter" else None,
        httpx.MockTransport(respond),
    )
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "hello"}], max_tokens=16
    )
    target = RoutingTarget(provider, "alias", "a", None, "c", (), "SECRET_REF")
    with pytest.raises(error) as exc:
        await adapter.complete(req, target, "synthetic secret")
    assert len(calls) == 1 and "synthetic secret" not in str(exc.value)


@pytest.mark.asyncio
async def test_openai_sdk_multiple_models_offline(registry_data, verified_settings):
    from zerocost_gateway.providers.fake import FakeProvider

    reg = Registry(GatewayConfig.model_validate(registry_data))
    service = CompletionService(
        verified_settings, FakeProvider(), lambda _: "synthetic", registry=reg
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as transport:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=transport,
            max_retries=0,
        ) as client:
            models = await client.models.list()
            response = await client.chat.completions.create(
                model="m-one", messages=[{"role": "user", "content": "hello"}], max_tokens=16
            )
    assert len(models.data) == 4 and response.model == "m-one"
