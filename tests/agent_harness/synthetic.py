"""Synthetic gateway configuration shared by the tests and the offline agent examples.

Nothing here names a real account, credential, model availability or quota: every
identifier, key reference and evidence string is synthetic.
"""

from datetime import datetime, timedelta, timezone

import yaml
from pydantic import SecretStr

from zerocost_gateway.settings import Settings


def synthetic_settings(tmp_path):
    """Synthetic LIVE settings: temporary quota files, synthetic keys and evidence only."""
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


def synthetic_registry():
    """An enabled synthetic registry (Groq, Gemini, OpenRouter); no real account."""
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
