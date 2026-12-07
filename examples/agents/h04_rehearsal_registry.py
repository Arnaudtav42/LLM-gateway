"""Write the SYNTHETIC registry for the H04 offline container rehearsal.

    .venv-local/bin/python examples/agents/h04_rehearsal_registry.py OUTPUT.yaml

It starts from ``config/agent.example.yaml`` and enables everything with synthetic,
self-evidently fake values, so that the hardened container can be exercised end to end
without any real account: owner-attested evidence valid for 2 hours from now, zero prices,
synthetic model IDs, credentials read from ``ZC_H04_*`` variables that the rehearsal sets
to dummy strings. The gateway container runs with ``--network none``: it can never reach
a provider, and the rehearsal sends no completion request. Never point this registry at a
real credential, and never use it for anything other than the rehearsal.
"""

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
SYNTHETIC_MODELS = {
    "groq": "groq/synthetic-h04-model",
    "gemini": "gemini-synthetic-h04-model",
    "openrouter": "synthetic/h04-model:free",
}
SYNTHETIC_ENDPOINT = "synthetic/h04-endpoint"


def rehearsal_registry(now=None):
    now = now or datetime.now(timezone.utc)
    data = yaml.safe_load((ROOT / "config" / "agent.example.yaml").read_text())
    verified, expires = (now - timedelta(minutes=1)).isoformat(), (now + timedelta(hours=2))
    for section in ("providers", "accounts", "projects", "credentials", "models", "targets"):
        for item in data[section]:
            item["enabled"] = True
    for section in ("quota_limits", "virtual_models"):
        for item in data[section]:
            item["enabled"] = True
    for account in data["accounts"]:
        account.update(authorization_status="authorized", billing_policy="free_only")
    for credential in data["credentials"]:
        credential["secret_reference"] = "ZC_H04_" + credential["account_id"].split("-")[1].upper()
    for model in data["models"]:
        model.update(
            external_model_id=SYNTHETIC_MODELS[model["provider_id"]],
            context_window=131072,
            maximum_output_tokens=1024,
            prompt_price=0,
            completion_price=0,
            request_price=0,
            pricing_verified_at=verified,
        )
    for evidence in data["verification_evidence"]:
        evidence.update(
            account_plan="free",
            payment_method="none",
            free_tier_verified=True,
            billing_protection_verified=True,
            no_charge_confirmed=True,
            local_development_authorized=True,
            evidence_reference="synthetic-h04-rehearsal-only",
            verified_at=verified,
            expires_at=expires.isoformat(),
        )
        if evidence["provider_id"] == "openrouter":
            evidence.update(byok_disabled=True, upstream_provider=SYNTHETIC_ENDPOINT)
    for target in data["targets"]:
        target["quota_scopes_verified"] = True
        if target["provider_id"] == "openrouter":
            target["openrouter_provider"] = SYNTHETIC_ENDPOINT
    data["policies"] = {"free_only": True, "live_enabled": True, "paid_fallback_enabled": False}
    return data


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: h04_rehearsal_registry.py OUTPUT.yaml")
    output = Path(sys.argv[1])
    if output.exists():
        sys.exit("refusing to overwrite an existing file")
    header = "# SYNTHETIC H04 rehearsal registry. Fake values only; expires in 2 hours.\n"
    output.write_text(header + yaml.safe_dump(rehearsal_registry(), sort_keys=False))
    output.chmod(0o644)  # read by the container user (uid 10001) through a read-only mount
    print(f"wrote {output.name}")


if __name__ == "__main__":
    main()
