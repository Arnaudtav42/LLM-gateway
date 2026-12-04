"""M06-V regression: enabling providers one at a time on the same quota database.

Reproduces the owner's workflow with the shipped template, synthetic values, a temporary
SQLite database and an injected fake provider: Groq is enabled and used first, the
gateway restarts, then Gemini and later OpenRouter are enabled. Values are not provider
facts.
"""

import asyncio
import copy
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import pytest
import yaml

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    ProviderRateLimitError,
    ProviderResponseError,
    QuotaConfigurationError,
)
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.quotas.manager import manager_for
from zerocost_gateway.settings import Settings

NOW = datetime.now(timezone.utc)
ACCOUNTS = {"groq": "owner-groq", "gemini": "owner-gemini", "openrouter": "owner-openrouter"}
SCOPES = {
    "groq": "owner-groq-account-scope",
    "gemini": "owner-gemini-project-scope",
    "openrouter": "owner-openrouter-account-scope",
}
EXTERNAL = {
    "groq": "groq/synthetic-model",
    "gemini": "gemini-synthetic",
    "openrouter": "synthetic/model:free",
}


def operator_limit(provider, suffix, metric, capacity, seconds):
    limit = {
        "id": f"owner-{provider}-provider-{suffix}",
        "scope_id": SCOPES[provider],
        "metric": metric,
        "capacity": capacity,
        "window": {"type": "rolling", "duration_seconds": seconds},
        "accounting_basis": "actual",
        "source": "operator",
        "source_reference": f"synthetic-{provider}-console-reference",
        "verified_at": (NOW - timedelta(minutes=5)).isoformat(),
        "expires_at": (NOW + timedelta(hours=20)).isoformat(),
        "enabled": True,
    }
    if "TOKENS" in metric:
        limit["allow_estimates"] = True
    return limit


def template():
    with open("config/live-validation.example.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def enable(data, provider):
    """Enable one provider's template entries, as the runbook instructs, with synthetic values."""
    data = copy.deepcopy(data)
    account = ACCOUNTS[provider]
    for item in data["providers"]:
        if item["id"] == provider:
            item["enabled"] = True
    for item in data["accounts"]:
        if item["id"] == account:
            item.update(enabled=True, billing_policy="free_only", authorization_status="authorized")
    for item in data["projects"]:
        if item["account_id"] == account:
            item["enabled"] = True
    for item in data["credentials"]:
        if item["account_id"] == account:
            item["enabled"] = True
    for item in data["models"]:
        if item["provider_id"] == provider:
            item.update(
                enabled=True,
                external_model_id=EXTERNAL[provider],
                context_window=8192,
                maximum_output_tokens=64,
                prompt_price=0,
                completion_price=0,
                request_price=0,
                pricing_verified_at=(NOW - timedelta(minutes=1)).isoformat(),
            )
    for item in data["verification_evidence"]:
        if item["provider_id"] == provider:
            item.update(
                free_tier_verified=True,
                billing_protection_verified=True,
                no_charge_confirmed=True,
                account_plan="free",
                payment_method="none",
                local_development_authorized=True,
                verified_at=(NOW - timedelta(minutes=2)).isoformat(),
                expires_at=(NOW + timedelta(hours=20)).isoformat(),
            )
            if provider == "openrouter":
                item.update(byok_disabled=True, upstream_provider="synthetic/endpoint")
    for item in data["targets"]:
        if item["provider_id"] == provider:
            item.update(enabled=True, quota_scopes_verified=True)
            if provider == "openrouter":
                item["openrouter_provider"] = "synthetic/endpoint"
    for item in data["quota_limits"]:
        if item["scope_id"] == SCOPES[provider]:
            item["enabled"] = True
    if provider == "groq":
        data["quota_limits"] += [
            operator_limit("groq", "rpm", "REQUESTS", 30, 60),
            operator_limit("groq", "tpd", "TOKENS", 200000, 86400),
        ]
    elif provider == "gemini":
        # The owner-reported Gemini shape: local daily caps plus provider RPM, RPD, input TPM.
        data["quota_limits"] += [
            operator_limit("gemini", "rpm", "REQUESTS", 15, 60),
            operator_limit("gemini", "rpd", "REQUESTS", 500, 86400),
            operator_limit("gemini", "itpm", "INPUT_TOKENS", 250000, 60),
        ]
    data["policies"]["live_enabled"] = True
    return data


def settings(path):
    return Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        verification_source="owner_attested",
        quota_database=str(path),
    )


def start(data, path):
    """Application startup: build the registry and run the quota startup checks."""
    registry = Registry(GatewayConfig.model_validate(data))
    manager_for(settings(path), registry)
    fake = FakeProvider()
    service = CompletionService(
        settings(path), None, lambda _: "synthetic", registry, lambda target, model: fake
    )
    return service, fake


def ask(service, alias):
    request = CompletionRequest(
        model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=8
    )
    return asyncio.run(service.complete(request, owner_attested_local=True))["model"]


def snapshot(path):
    """Everything existing accounting depends on (read-only)."""
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        return {
            "reservations": db.execute(
                "SELECT id,request_id,logical_request_id,target_id,target_fingerprint,state,"
                "created,expires,ended,inflight FROM reservations ORDER BY id"
            ).fetchall(),
            "entries": db.execute(
                "SELECT reservation_id,limit_id,scope_id,reserved,consumed FROM entries "
                "ORDER BY reservation_id,limit_id"
            ).fetchall(),
            "cooldowns": db.execute("SELECT scope_id,until FROM cooldowns ORDER BY 1").fetchall(),
            "target_cooldowns": db.execute(
                "SELECT target_id,until FROM target_cooldowns ORDER BY 1"
            ).fetchall(),
            "target_revisions": db.execute(
                "SELECT target_id,signature FROM target_revisions ORDER BY 1"
            ).fetchall(),
        }


def pins(path, prefix):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        return (
            db.execute(
                "SELECT d.id,d.signature,p.signature FROM definitions d "
                "LEFT JOIN policy_revisions p ON p.limit_id=d.id WHERE d.id LIKE ? ORDER BY 1",
                (prefix + "%",),
            ).fetchall()
            + db.execute(
                "SELECT scope_id,signature,NULL FROM scope_revisions "
                "WHERE scope_id LIKE ? ORDER BY 1",
                (prefix + "%",),
            ).fetchall()
        )


class ScriptedGroq:
    """Fake Groq outcomes through the real bound-dispatch path."""

    def __init__(self, outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    async def complete(self, request, target, credential):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return await FakeProvider().complete(request, target, credential)


def groq_history(path):
    """Groq: one COMMITTED, one UNKNOWN (refused response) and one 429 with a cooldown."""
    groq = enable(template(), "groq")
    registry = Registry(GatewayConfig.model_validate(groq))
    manager_for(settings(path), registry)
    scripted = ScriptedGroq([None, ProviderResponseError(), ProviderRateLimitError(1, None)])
    service = CompletionService(
        settings(path), None, lambda _: "synthetic", registry, lambda target, model: scripted
    )
    assert ask(service, "smoke-groq") == "smoke-groq"
    for expected in (ProviderResponseError, ProviderRateLimitError):
        with pytest.raises(expected):
            ask(service, "smoke-groq")
    time.sleep(1.1)  # let the synthetic one-second cooldown pass; its row is kept
    with sqlite3.connect(path) as db:
        states = [row[0] for row in db.execute("SELECT state FROM reservations ORDER BY created")]
        cooldowns = db.execute("SELECT count(*) FROM cooldowns").fetchone()[0]
    assert states == ["COMMITTED", "UNKNOWN", "UNKNOWN"] and cooldowns == 1
    assert scripted.calls == 3
    return groq


def test_owner_workflow_add_gemini_then_openrouter_preserves_groq_accounting(tmp_path):
    path = tmp_path / "quotas.sqlite3"
    groq = groq_history(path)
    start(groq, path)  # D: plain restart with unchanged configuration
    before = snapshot(path)
    groq_pins = pins(path, "owner-groq")

    # E-F: enable Gemini (template limits pinned while disabled + new provider limits).
    both = enable(groq, "gemini")
    service, fake = start(both, path)
    assert snapshot(path) == before and pins(path, "owner-groq") == groq_pins
    # G: both providers are available on the same database.
    assert ask(service, "smoke-gemini") == "smoke-gemini"
    assert ask(service, "smoke-groq") == "smoke-groq"
    assert fake.calls == 2

    # Later: enable OpenRouter as well.
    after_gemini = snapshot(path)
    gemini_pins = pins(path, "owner-gemini")
    three = enable(both, "openrouter")
    service, fake = start(three, path)
    assert snapshot(path) == after_gemini
    assert pins(path, "owner-groq") == groq_pins and pins(path, "owner-gemini") == gemini_pins
    assert ask(service, "smoke-openrouter") == "smoke-openrouter"

    # Repeated restarts change nothing.
    final = snapshot(path)
    for _ in range(3):
        start(three, path)
        build_service_with(three, path, tmp_path)
    assert snapshot(path) == final

    # Existing usage, UNKNOWN reservations and cooldowns are untouched and still counted.
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        states = [
            row[0]
            for row in db.execute(
                "SELECT state FROM reservations "
                "WHERE target_id='owner-groq-target' ORDER BY created"
            )
        ]
        assert states == ["COMMITTED", "UNKNOWN", "UNKNOWN", "COMMITTED"]
        assert db.execute("SELECT count(*) FROM cooldowns").fetchone()[0] == 1
    manager = service._get_quota_manager()
    groq_limits = manager.policies((SCOPES["groq"],), True)
    request = CompletionRequest(
        model="smoke-groq", messages=[{"role": "user", "content": "x"}], max_tokens=8
    )
    details = {
        item["limit_id"]: item
        for item in manager.repository.availability(
            groq_limits, manager.demand(groq_limits, request)
        )
    }
    assert details["owner-groq-requests"]["used"] == 2
    assert details["owner-groq-requests"]["unknown"] == 2


def build_service_with(data, path, tmp_path):
    """The real startup entry point, from a registry file."""
    registry_file = tmp_path / "registry.yaml"
    registry_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    settings_with_file = settings(path).model_copy(update={"registry_file": str(registry_file)})
    return build_service(settings_with_file)


@pytest.mark.parametrize(
    "change, reason, subject",
    [
        (
            lambda d: next(x for x in d["quota_limits"] if x["id"] == "owner-groq-requests").update(
                capacity=25
            ),
            "active_limit_modified",
            "owner-groq-requests",
        ),
        (
            lambda d: next(
                x
                for x in d["quota_limits"]
                if x["id"] == "owner-groq-provider-rpm"
                # M06.2: forward renewal is allowed (see test_quota_evidence_renewal.py);
                # replacing used evidence with older evidence is still refused.
            ).update(verified_at=(NOW - timedelta(minutes=10)).isoformat()),
            "limit_evidence_regressed",
            "owner-groq-provider-rpm",
        ),
        (
            lambda d: d["quota_limits"].append(
                operator_limit("groq", "rpd", "REQUESTS", 1000, 86400)
            ),
            "active_scope_modified",
            "owner-groq-account-scope",
        ),
        (
            lambda d: next(x for x in d["quota_limits"] if x["id"] == "owner-groq-tokens").update(
                window={"type": "rolling", "duration_seconds": 3600}
            ),
            "active_limit_modified",
            "owner-groq-tokens",
        ),
    ],
)
def test_changes_to_used_groq_limits_still_fail_atomically_without_dispatch(
    tmp_path, change, reason, subject
):
    path = tmp_path / "quotas.sqlite3"
    groq = groq_history(path)
    before, all_pins = snapshot(path), pins(path, "owner-")
    # Enabling Gemini is valid on its own, but combined with a forbidden Groq change the
    # whole startup fails and nothing (not even the Gemini pins) is written.
    bad = enable(groq, "gemini")
    change(bad)
    with pytest.raises(QuotaConfigurationError) as exc:
        start(bad, path)
    assert exc.value.reason == reason and exc.value.subject == subject
    assert str(exc.value) == f"{reason}: {subject}"
    assert snapshot(path) == before and pins(path, "owner-") == all_pins
    with pytest.raises(QuotaConfigurationError):
        build_service_with(bad, path, tmp_path)
    assert snapshot(path) == before


def test_gemini_reconfiguration_freezes_after_first_gemini_use(tmp_path):
    path = tmp_path / "quotas.sqlite3"
    both = enable(groq_history(path), "gemini")
    service, _ = start(both, path)
    # Before any Gemini use, its definition may still be corrected (no accounting exists).
    corrected = copy.deepcopy(both)
    next(x for x in corrected["quota_limits"] if x["id"] == "owner-gemini-requests")["capacity"] = (
        10
    )
    service, fake = start(corrected, path)
    assert ask(service, "smoke-gemini") == "smoke-gemini" and fake.calls == 1
    # After first use it is frozen.
    with pytest.raises(QuotaConfigurationError) as exc:
        start(both, path)
    assert exc.value.reason == "active_limit_modified"
    assert exc.value.subject == "owner-gemini-requests"


def test_disabling_and_reenabling_a_used_limit_unchanged_is_allowed(tmp_path):
    path = tmp_path / "quotas.sqlite3"
    groq = groq_history(path)
    disabled = copy.deepcopy(groq)
    for item in disabled["quota_limits"]:
        if item["scope_id"] == SCOPES["groq"]:
            item["enabled"] = False
    for item in disabled["targets"]:
        item["enabled"] = False
    before = snapshot(path)
    # A configuration with no enabled limit skips quota initialization entirely.
    build_service_with(disabled, path, tmp_path)
    start(groq, path)
    assert snapshot(path) == before


def test_quota_configuration_diagnostics_are_sanitized():
    error = QuotaConfigurationError("active_limit_modified", "owner-groq-requests")
    assert error.message == "Quota configuration is unavailable or invalid."
    assert error.code == "quota_configuration" and error.status == 503
    assert QuotaConfigurationError("not-a-reason").reason == "invalid"
    for unsafe in ("sk-secret value", "a/b", "x" * 200, "ключ", ""):
        assert QuotaConfigurationError("invalid", unsafe).subject is None
    assert str(QuotaConfigurationError()) == "invalid"


@pytest.mark.asyncio
async def test_http_response_never_includes_quota_diagnostics(verified_settings):
    import httpx

    from zerocost_gateway.main import create_app

    class Failing:
        def client_identity(self, supplied):
            return b"client"

        async def complete(self, *args, **kwargs):
            raise QuotaConfigurationError("active_limit_modified", "owner-groq-requests")

    app = create_app(verified_settings, Failing())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={"model": "smoke-groq", "messages": [{"role": "user", "content": "x"}]},
        )
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "message": "Quota configuration is unavailable or invalid.",
            "type": "server_error",
            "code": "quota_configuration",
            "param": None,
        }
    }
