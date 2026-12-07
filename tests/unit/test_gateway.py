from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    GatewayError,
    ModelNotFoundError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ZeroCostPolicyError,
)
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.security.credentials import resolve_secret


def request(**updates):
    data = {"model": "example-model", "messages": [{"role": "user", "content": "Hi"}]}
    data.update(updates)
    return CompletionRequest(**data)


@pytest.mark.parametrize(
    "changes",
    [
        {"messages": []},
        {"messages": [{"role": "tool", "content": "x"}]},
        # H02: text-only blocks are accepted (flattened); other block forms stay refused.
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]},
        {"messages": [{"role": "user", "content": []}]},
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "x", "x": 1}]}]},
        {"messages": [{"role": "tool", "tool_call_id": "c", "content": "x", "name": "t"}]},
        {"messages": [{"role": "user", "content": "x", "name": "a.b"}]},
        {"temperature": 3},
        {"top_p": 0},
        {"max_tokens": 4097},
        {"stream": "true"},
        {"tools": []},
        {"response_format": {}},
        {"stop": []},
        {"max_tokens": -1},
    ],
)
def test_invalid_domain_requests(changes):
    with pytest.raises(ValidationError):
        request(**changes)


def test_credential_resolution():
    assert resolve_secret("A_KEY", {"A_KEY": "secret-a", "B_KEY": "secret-b"}) == "secret-a"
    assert resolve_secret("B_KEY", {"A_KEY": "secret-a", "B_KEY": "secret-b"}) == "secret-b"
    for value in ("", "changeme", "<secret>", "your-api-key", "placeholder-value"):
        with pytest.raises(ZeroCostPolicyError):
            resolve_secret("A_KEY", {"A_KEY": value})
    with pytest.raises(ZeroCostPolicyError):
        resolve_secret("MISSING", {})
    with pytest.raises(ZeroCostPolicyError):
        resolve_secret("../key", {})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"live_inference_enabled": False},
        {"execution_mode": "mock"},
        # replay and record: see test_record_and_replay_without_their_requirements_...
        {"paid_fallback_enabled": True},
        {"billing_policy": "unknown"},
        {"account_eligibility": "unknown"},
        {"billing_protection": "unknown"},
        {"verified_at": None},
        {"verification_expires_at": datetime.now(timezone.utc) - timedelta(days=1)},
        {"verified_at": datetime.now(timezone.utc) + timedelta(days=1)},
        {"verification_expires_at": datetime.now(timezone.utc) + timedelta(days=31)},
        {"target_authorized": False},
        {"model_approved": False},
        {"provider_model": "groq/unapproved"},
        {"owner_evidence_reference": ""},
        {"verification_reference": "https://example.com"},
        {"max_output_tokens": 8},
        {"account_id": ""},
        {"credential_id": ""},
    ],
)
async def test_guard_rejections_do_not_call_provider(verified_settings, changes):
    settings = verified_settings.model_copy(update=changes)
    fake = FakeProvider()
    service = CompletionService(settings, fake, lambda reference: "synthetic-secret")
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request(max_tokens=16))
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_record_and_replay_without_their_requirements_never_call_provider(
    verified_settings,
):
    """M07.3 (replaces the M07.1 501 test): RECORD without consent and a store, and REPLAY
    without a store, refuse before any credential lookup or dispatch, never falling back."""
    fake, resolved = FakeProvider(), []
    for mode, code in (("record", "recording_disabled"), ("replay", "model_not_found")):
        settings = verified_settings.model_copy(update={"execution_mode": mode})
        service = CompletionService(settings, fake, lambda reference: resolved.append(reference))
        with pytest.raises(GatewayError) as error:
            await service.complete(request(max_tokens=16))
        assert error.value.code == code
    assert fake.calls == 0 and resolved == []


@pytest.mark.asyncio
async def test_service_success_unknown_model_and_missing_credential(verified_settings):
    fake = FakeProvider("Offline only")
    service = CompletionService(verified_settings, fake, lambda reference: "synthetic-secret")
    result = await service.complete(request())
    assert result["choices"][0]["message"]["content"] == "Offline only"
    assert result["usage"]["total_tokens"] == 3
    assert fake.calls == 1
    with pytest.raises(ModelNotFoundError):
        await service.complete(request(model="not-configured"))
    assert fake.calls == 1
    service = CompletionService(
        verified_settings, fake, lambda reference: resolve_secret(reference, {})
    )
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request())
    assert fake.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ProviderRateLimitError,
        ProviderTimeoutError,
        ProviderAuthenticationError,
        ProviderUnavailableError,
    ],
)
async def test_provider_errors_are_not_retried(verified_settings, error):
    fake = FakeProvider(error=error())
    service = CompletionService(verified_settings, fake, lambda reference: "synthetic-secret")
    with pytest.raises(error):
        await service.complete(request())
    assert fake.calls == 1
