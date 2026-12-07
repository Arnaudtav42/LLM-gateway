"""All default tests deny outbound network connections, including DNS."""

import socket
from datetime import datetime, timedelta, timezone

import pytest
import yaml
from pydantic import SecretStr

from zerocost_gateway.settings import Settings


def pytest_configure(config):
    # H01: a test with this marker pins a request the gateway currently refuses. It passes
    # because the refusal is today's documented behaviour; the capability itself is
    # UNSUPPORTED and must never be reported as a capability PASS.
    config.addinivalue_line(
        "markers",
        "baseline_refusal: pins a currently refused request (capability UNSUPPORTED)",
    )


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Network access is forbidden in the test suite")

    monkeypatch.setattr(socket.socket, "connect", forbidden)
    monkeypatch.setattr(socket.socket, "connect_ex", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket, "getaddrinfo", forbidden)


@pytest.fixture(autouse=True)
def host_clock_steps_isolated(monkeypatch):
    """M08.4: keep the host's NTP clock steps out of tests that do not test clocks.

    Root cause of the intermittent M08.2 failure (see M08_4_VALIDATION_REPORT): macOS
    ``timed`` stepped the wall clock back 55.75 ms (``settimeofday``, adjust -0.0557 s)
    between a test's ``reserve`` and ``dispatch``; the ledger correctly refused the
    backward clock. Only the *default* ledger clock of in-process tests changes here: it
    is the real UTC wall clock, never allowed below its own previous reading. Production
    keeps ``utc_now``; tests that inject a clock (every clock-rollback test does) and
    child processes are unaffected. The refusal itself is covered by
    ``tests/integration/test_reliability_m08.py``.
    """
    import threading

    from zerocost_gateway.quotas.repository import QuotaRepository

    guard, last = threading.Lock(), []

    def wall_clock():
        now = datetime.now(timezone.utc)
        with guard:
            if last and now < last[0]:
                now = last[0]
            last[:] = [now]
        return now

    monkeypatch.setitem(QuotaRepository.__init__.__kwdefaults__, "clock", wall_clock)


@pytest.fixture
def verified_settings(tmp_path):
    now = datetime.now(timezone.utc)
    policy = tmp_path / "quota.yaml"
    policy.write_text(yaml.safe_dump({"quota_limits": synthetic_limits("legacy")}))
    return Settings(
        _env_file=None,
        execution_mode="live",
        verification_source="provider_verified",
        legacy_context_window=4096,
        quota_policy_file=str(policy),
        quota_database=str(tmp_path / "quota.sqlite3"),
        quota_scope_ids=("legacy",),
        quota_scopes_verified=True,
        gateway_api_key=SecretStr("gateway-test-secret"),
        live_inference_enabled=True,
        public_model="example-model",
        provider_id="groq",
        provider_model="groq/openai/gpt-oss-20b",
        account_id="example-account",
        credential_id="example-credential",
        credential_env="TEST_PROVIDER_KEY",
        target_authorized=True,
        model_approved=True,
        legacy_pricing_verified=True,
        legacy_verified_account_id="example-account",
        legacy_verified_credential_id="example-credential",
        legacy_verified_provider_model="groq/openai/gpt-oss-20b",
        account_eligibility="verified",
        billing_policy="free_only",
        billing_protection="verified",
        owner_evidence_reference="synthetic-test-evidence",
        verification_reference="https://console.groq.com/docs/rate-limits",
        verified_at=now - timedelta(hours=1),
        verification_expires_at=now + timedelta(days=1),
    )


@pytest.fixture
def owner_settings(verified_settings):
    now = datetime.now(timezone.utc)
    return verified_settings.model_copy(
        update={
            "verification_source": "owner_attested",
            "legacy_verified_account_id": "",
            "legacy_verified_credential_id": "",
            "legacy_verified_provider_model": "",
            "owner_account_plan": "free",
            "owner_payment_method": "none",
            "owner_no_charge_confirmed": True,
            "owner_local_development_authorized": True,
            "owner_attested_account_id": verified_settings.account_id,
            "owner_attested_credential_id": verified_settings.credential_id,
            "owner_attested_provider_model": verified_settings.provider_model,
            "verified_at": now - timedelta(minutes=1),
            "verification_expires_at": now + timedelta(hours=12),
        }
    )


def synthetic_limits(scope):
    return [
        {
            "id": f"{scope}-requests",
            "scope_id": scope,
            "metric": "REQUESTS",
            "capacity": 1000,
            "window": {"type": "rolling", "duration_seconds": 60},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
        },
        {
            "id": f"{scope}-tokens",
            "scope_id": scope,
            "metric": "TOKENS",
            "capacity": 1000000,
            "window": {"type": "rolling", "duration_seconds": 60},
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": True,
            "enabled": True,
        },
    ]


@pytest.fixture
def registry_data():
    now = datetime.now(timezone.utc)
    providers = [
        {
            "id": p,
            "display_name": p,
            "adapter_type": "litellm" if p == "groq" else "httpx",
            "enabled": True,
        }
        for p in ("groq", "gemini", "openrouter")
    ]
    accounts = [
        {
            "id": name,
            "provider_id": provider,
            "enabled": True,
            "billing_policy": "free_only",
            "authorization_status": "authorized",
        }
        for name, provider in (
            ("g-acct", "groq"),
            ("g-other", "groq"),
            ("m-acct", "gemini"),
            ("o-acct", "openrouter"),
        )
    ]
    credentials = [
        {
            "id": ident,
            "account_id": acct,
            "secret_reference": secret,
            "enabled": True,
            **({"project_id": "g-project"} if ident == "g-key-1" else {}),
        }
        for ident, acct, secret in (
            ("g-key-1", "g-acct", "GROQ_TEST_1"),
            ("g-key-2", "g-acct", "GROQ_TEST_2"),
            ("m-key", "m-acct", "GEMINI_TEST_KEY"),
            ("o-key", "o-acct", "OPENROUTER_TEST_KEY"),
        )
    ]
    models = [
        {
            "id": ident,
            "provider_id": provider,
            "external_model_id": external,
            "display_name": ident,
            "enabled": True,
            "maximum_output_tokens": 128,
            "context_window": 4096,
            "supported_parameters": ["temperature", "top_p", "stop", "max_tokens"],
            "upstream_capabilities": {"text_generation": True, "tool_calling": True},
            "prompt_price": 0,
            "completion_price": 0,
            "request_price": 0,
            "pricing_verified_at": now.isoformat(),
        }
        for ident, provider, external in (
            ("g-model", "groq", "groq/openai/gpt-oss-20b"),
            ("g-model-2", "groq", "groq/openai/gpt-oss-20b"),
            ("m-model", "gemini", "gemini-test-model"),
            ("o-model", "openrouter", "example/model:free"),
        )
    ]
    targets = []
    evidences = []
    for ident, provider, account, project, credential, model in (
        ("g-one", "groq", "g-acct", "g-project", "g-key-1", "g-model"),
        ("g-two", "groq", "g-acct", None, "g-key-2", "g-model-2"),
        ("m-one", "gemini", "m-acct", None, "m-key", "m-model"),
        ("o-one", "openrouter", "o-acct", None, "o-key", "o-model"),
    ):
        upstream = "example/endpoint" if provider == "openrouter" else None
        evidence = {
            "id": f"{ident}-evidence",
            "provider_id": provider,
            "account_id": account,
            "project_id": project,
            "credential_id": credential,
            "model_id": model,
            "source": "provider_verified",
            "free_tier_verified": True,
            "billing_protection_verified": True,
            "no_charge_confirmed": True,
            "account_plan": "free",
            "evidence_reference": "synthetic-test-evidence",
            "documentation_reference": {
                "groq": "https://console.groq.com/docs/billing-faqs",
                "gemini": "https://ai.google.dev/gemini-api/docs/pricing",
                "openrouter": "https://openrouter.ai/pricing",
            }[provider],
            "verified_at": (now - timedelta(minutes=1)).isoformat(),
            "expires_at": (now + timedelta(days=1)).isoformat(),
            "upstream_provider": upstream,
            "byok_disabled": provider == "openrouter",
        }
        target = {
            "id": ident,
            "provider_id": provider,
            "account_id": account,
            "project_id": project,
            "credential_id": credential,
            "model_id": model,
            "public_model_alias": ident,
            "enabled": True,
            "verification_evidence_id": evidence["id"],
            "quota_scope_ids": ["g-shared" if provider == "groq" else f"{provider}-scope"],
            "quota_scopes_verified": True,
            "openrouter_provider": upstream,
        }
        targets.append(target)
        evidences.append(evidence)
    return {
        "providers": providers,
        "accounts": accounts,
        "projects": [{"id": "g-project", "account_id": "g-acct", "enabled": True}],
        "credentials": credentials,
        "models": models,
        "quota_scopes": [
            {
                "id": "g-shared",
                "provider_id": "groq",
                "scope_type": "account",
                "entity_ids": ["g-acct"],
            },
            {
                "id": "gemini-scope",
                "provider_id": "gemini",
                "scope_type": "account",
                "entity_ids": ["m-acct"],
            },
            {
                "id": "openrouter-scope",
                "provider_id": "openrouter",
                "scope_type": "account",
                "entity_ids": ["o-acct"],
            },
        ],
        "quota_limits": synthetic_limits("g-shared")
        + synthetic_limits("gemini-scope")
        + synthetic_limits("openrouter-scope"),
        "targets": targets,
        "verification_evidence": evidences,
        "policies": {"free_only": True, "live_enabled": True, "paid_fallback_enabled": False},
    }
