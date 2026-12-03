from datetime import datetime, timedelta, timezone

import pytest

from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import ZeroCostPolicyError
from zerocost_gateway.providers.fake import FakeProvider


def completion():
    return CompletionRequest(
        model="example-model", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
    )


@pytest.mark.asyncio
async def test_valid_owner_evidence_only_with_local_context(owner_settings):
    fake = FakeProvider()
    service = CompletionService(owner_settings, fake, lambda _: "synthetic-key")
    result = await service.complete(completion(), owner_attested_local=True)
    assert result["choices"][0]["message"]["content"] == "Synthetic response"
    assert fake.calls == 1
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(completion())
    assert fake.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes",
    [
        {"verified_at": None},
        {"verification_expires_at": None},
        {"verification_expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)},
        {"verification_expires_at": datetime.now(timezone.utc) + timedelta(days=2)},
        {"owner_evidence_reference": ""},
        {"verification_reference": ""},
        {"owner_account_plan": "unknown"},
        {"owner_account_plan": "paid"},
        {"owner_payment_method": "unknown"},
        {"owner_payment_method": "registered"},
        {"owner_no_charge_confirmed": False},
        {"owner_local_development_authorized": False},
        {"owner_attested_account_id": "other-account"},
        {"owner_attested_credential_id": "other-credential"},
        {"owner_attested_provider_model": "groq/other-model"},
        {"paid_fallback_enabled": True},
        {"billing_policy": "unknown"},
        {"billing_protection": "unknown"},
        {"target_authorized": False},
        {"verification_source": "legacy"},
        {"verification_source": "provider_verified"},
        {"verification_source": "invalid"},
    ],
)
async def test_owner_policy_denials_never_resolve_or_invoke(owner_settings, changes):
    fake = FakeProvider()

    def forbidden_resolver(_):
        raise AssertionError("credential resolution must not run")

    service = CompletionService(owner_settings.model_copy(update=changes), fake, forbidden_resolver)
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(completion(), owner_attested_local=True)
    assert fake.calls == 0


@pytest.mark.asyncio
async def test_previous_provider_policy_remains_available(verified_settings):
    fake = FakeProvider()
    service = CompletionService(verified_settings, fake, lambda _: "synthetic-key")
    assert (await service.complete(completion()))["choices"][0]["finish_reason"] == "stop"
    assert fake.calls == 1


@pytest.mark.asyncio
async def test_separate_provider_verified_source_keeps_existing_guard(verified_settings):
    settings = verified_settings.model_copy(update={"verification_source": "provider_verified"})
    fake = FakeProvider()
    service = CompletionService(settings, fake, lambda _: "synthetic-key")
    assert (await service.complete(completion()))["choices"][0]["finish_reason"] == "stop"
    assert fake.calls == 1
