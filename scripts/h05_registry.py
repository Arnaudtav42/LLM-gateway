"""H05 owner registry tool: inspect, derive single-provider registries, check a key binding.

Owner-run. Needs PyYAML (``.venv-local/bin/python``). It never opens a ledger and never sends a
request. Registries are private: they are read from and written to the owner's private
folder, never to the repository.

    python scripts/h05_registry.py show REGISTRY
    python scripts/h05_registry.py derive SOURCE OUT --provider {groq,gemini}
        [--requests N] [--tokens N] [--json]
    python scripts/h05_registry.py binding REGISTRY --provider gemini

``show`` prints a sanitized summary: retention, targets, capabilities, limits and whether
two providers share a scope or a limit. Identifiers are replaced by short SHA-256 labels.

``derive`` writes a NEW registry (mode 0600, never overwrites) from SOURCE, in which exactly
one target is enabled: the one of ``--provider``. It needs, in the environment:

- ``PAYMENT_METHOD=none``: set only after checking the provider console;
- ``VERIFIED_AT``: the console check, a past UTC time with ``+00:00``, strictly later than
  that provider's current evidence;
- ``LIMITS_REFERENCE``: a private note name for the console limits.

It renews that provider's billing evidence, ``pricing_verified_at`` and dated limits for
24 h; sets the H05 alias and the live-validated agent capabilities (``--json`` adds JSON
output for Groq only); may set that provider's local rolling-24 h REQUESTS and TOKENS
capacities; disables every other target and virtual model; keeps paid fallback off.
Everything else is checked unchanged: every other provider's limits, evidence and model,
every scope, every target identity (the permanent pin) and every credential identity.

``binding`` checks, without printing them, that the credential's environment variable is
set and has a recognized key format, and that its last four characters equal those the owner
reads from the provider console (typed at a hidden prompt). For Gemini it recognizes standard
API keys (``AIza...``) and authorization keys (``AQ.``..., the AI Studio default since
2026-05-28). Format recognition is a heuristic, never proof of provider authentication.
"""

import argparse
import copy
import getpass
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

import yaml

PROVIDERS = {
    "groq": {
        "external": "groq/openai/gpt-oss-20b",
        "alias": "agent-groq",
        "documentation": "https://console.groq.com/docs/billing-faqs",
        # Local rolling-24 h ceilings: the provider's daily quotas (console, 2026-12-10).
        "ceilings": {"REQUESTS": 1000, "TOKENS": 200000},
    },
    "gemini": {
        "external": "gemini-3.5-flash-lite",
        "alias": "agent-gemini",
        "documentation": "https://aistudio.google.com/docs/pricing",
        # REQUESTS: the continuation guard (agent guide section 5: at most max_entries - 16
        # Gemini requests per continuation lifetime, 240 for 256 entries). The M06 target's
        # scope set is pinned for good, so its 24 h request limit is the guard.
        # TOKENS: no provider daily token quota; the owner-approved local budget (H05.3).
        "ceilings": {"REQUESTS": 240, "TOKENS": 500000},
    },
}
AGENT_CAPS = {"text_generation": True, "tool_calling": True, "tool_history": True}
JSON_CAPS = {"json_output": True, "json_schema_output": True}
EVIDENCE_FIELDS = ("verified_at", "expires_at", "source_reference")
DAY = {"type": "rolling", "duration_seconds": 86400}


def label(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:8]


def timestamp(value):
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def by_id(config, section, item_id):
    return next(x for x in config[section] if x["id"] == item_id)


def retention_seconds(config):
    """The ledger's retention: the longest window of ALL configured limits (repository)."""
    limits = config["quota_limits"]
    return max((item["window"].get("duration_seconds") or 3 * 86400) for item in limits)


def is_local_day(limit):
    return (
        limit.get("verified_at") is None
        and limit.get("source") == "local"
        and limit.get("metric") in ("REQUESTS", "TOKENS")
        and limit.get("window") == DAY
    )


# -- show -------------------------------------------------------------------------------------
def show(config):
    scopes_of = {t["provider_id"]: set() for t in config["targets"]}
    for t in config["targets"]:
        scopes_of[t["provider_id"]] |= set(t.get("quota_scope_ids", []))
    shared = {(a, b) for a in scopes_of for b in scopes_of if a < b and scopes_of[a] & scopes_of[b]}
    owner = {s: p for p, ids in scopes_of.items() for s in ids}
    lines = [
        f"limits: {len(config['quota_limits'])} | retention R seconds: {retention_seconds(config)}"
        f" | non-rolling windows: "
        f"{sum(item['window']['type'] != 'rolling' for item in config['quota_limits'])}",
        f"providers sharing a quota scope: {sorted(shared) or 'none'}",
        f"paid fallback enabled: {config.get('policies', {}).get('paid_fallback_enabled')}",
    ]
    for t in config["targets"]:
        model = by_id(config, "models", t["model_id"])
        caps = sorted(k for k, v in model.get("gateway_capabilities", {}).items() if v)
        evidence = by_id(config, "verification_evidence", t["verification_evidence_id"])
        lines.append(
            f"target {label(t['id'])} provider={t['provider_id']} enabled={t.get('enabled')}"
            f" alias={t['public_model_alias']} model={model['external_model_id']}"
            f" max_output={model.get('maximum_output_tokens')}"
            f" signature_policy={model.get('gemini_signature_policy')} caps={caps}"
            f" evidence={evidence['verified_at']}->{evidence['expires_at']}"
        )
    for item in config["quota_limits"]:
        window = item["window"].get("duration_seconds") or item["window"]["type"]
        dated = f"dated until {item['expires_at']}" if item.get("verified_at") else "undated"
        lines.append(
            f"  limit {label(item['id'])} {owner.get(item['scope_id'], 'no-target')}"
            f" {item['metric']} {item['capacity']} / {window} s {item.get('source')}"
            f" enabled={item.get('enabled', True)} {dated}"
        )
    return lines


# -- derive -----------------------------------------------------------------------------------
class Stop(Exception):
    pass


def derive(old, provider, verified, reference, *, requests=None, tokens=None, json_output=False):
    spec = PROVIDERS[provider]
    if not isinstance(reference, str) or len(reference) < 12:
        raise Stop("LIMITS_REFERENCE must be a private note name of at least 12 characters")
    if json_output and provider != "groq":
        raise Stop("--json is prepared for Groq only")
    if verified.utcoffset() != timedelta(0) or verified > datetime.now(timezone.utc):
        raise Stop("VERIFIED_AT must be a past UTC time with +00:00")
    expires = verified + timedelta(hours=24)
    new = copy.deepcopy(old)
    targets = [t for t in new["targets"] if t["provider_id"] == provider]
    if len(targets) != 1:
        raise Stop(f"expected exactly 1 {provider} target, found {len(targets)}")
    target = targets[0]
    model = by_id(new, "models", target["model_id"])
    if model["external_model_id"] != spec["external"]:
        raise Stop(f"the pinned {provider} target does not use {spec['external']}")
    for field in ("prompt_price", "completion_price"):
        if model.get(field) is None or float(model[field]) != 0:
            raise Stop(f"{provider} model {field} is not 0")
    if model.get("request_price") not in (None, 0, "0"):
        raise Stop(f"{provider} model request_price is not 0")
    account = by_id(new, "accounts", target["account_id"])
    if (account.get("billing_policy"), account.get("authorization_status")) != (
        "free_only",
        "authorized",
    ):
        raise Stop(f"{provider} account is not free_only and authorized")
    evidence = by_id(new, "verification_evidence", target["verification_evidence_id"])
    if verified <= timestamp(evidence["verified_at"]):
        raise Stop("VERIFIED_AT must be later than the current evidence")
    scopes = set(target["quota_scope_ids"])

    # 1. Exactly this target and its chain on; every other target and virtual model off.
    for t in new["targets"]:
        t["enabled"] = t is target
    for v in new.get("virtual_models", []):
        v["enabled"] = False
    target.update(quota_scopes_verified=True, public_model_alias=spec["alias"])
    by_id(new, "providers", provider)["enabled"] = True
    account["enabled"] = model["enabled"] = True
    by_id(new, "credentials", target["credential_id"])["enabled"] = True
    if target.get("project_id"):
        by_id(new, "projects", target["project_id"])["enabled"] = True
    # 2. Live-validated agent capabilities only; output cap 1024; no streaming parameter.
    caps = {**AGENT_CAPS, **(JSON_CAPS if json_output else {})}
    model["upstream_capabilities"] = dict(caps)
    model["gateway_capabilities"] = dict(caps)
    model["supported_parameters"] = ["max_tokens"]
    model.pop("openrouter_reasoning", None)
    before_max = model.get("maximum_output_tokens")
    if not before_max or before_max < 1024:
        model["maximum_output_tokens"] = 1024
    if provider == "gemini":
        model["gemini_signature_policy"] = "required"
    model["pricing_verified_at"] = verified.isoformat()
    # 3. Billing evidence, at most 24 h.
    evidence.update(
        source="owner_attested",
        account_plan="free",
        payment_method="none",
        free_tier_verified=True,
        billing_protection_verified=True,
        no_charge_confirmed=True,
        local_development_authorized=True,
        documentation_reference=spec["documentation"],
        verified_at=verified.isoformat(),
        expires_at=expires.isoformat(),
    )
    # 4. This provider's dated limits: evidence only. Local 24 h capacities if asked.
    renewed, changed = 0, []
    wanted = {"REQUESTS": requests, "TOKENS": tokens}
    for limit in new["quota_limits"]:
        if limit["scope_id"] not in scopes:
            continue
        if limit.get("verified_at") is not None:
            limit.update(
                verified_at=verified.isoformat(),
                expires_at=expires.isoformat(),
                source_reference=reference,
            )
            renewed += 1
        elif is_local_day(limit):
            value = wanted[limit["metric"]]
            ceiling = spec["ceilings"][limit["metric"]]
            if value is not None:
                if not 0 < value <= ceiling:
                    raise Stop(f"{limit['metric']} capacity must be between 1 and {ceiling}")
                changed.append((limit["metric"], limit["capacity"], value))
                limit["capacity"] = value
            elif limit["capacity"] > ceiling:
                raise Stop(f"the current {limit['metric']} capacity exceeds {ceiling}")
    if renewed == 0:
        raise Stop(f"no dated {provider} limit found")
    new["policies"] = {**new.get("policies", {}), "paid_fallback_enabled": False}
    if new["policies"] != {"free_only": True, "live_enabled": True, "paid_fallback_enabled": False}:
        raise Stop("unexpected policies")
    _check_unchanged(old, new, target, scopes, evidence["id"])
    return new, {
        "alias": spec["alias"],
        "evidence": f"{verified.isoformat()} -> {expires.isoformat()}",
        "dated_limits_renewed": renewed,
        "local_capacities_changed": changed or "none",
        "maximum_output_tokens": f"{before_max} -> {model['maximum_output_tokens']}",
        "capabilities": sorted(caps),
    }


def _check_unchanged(old, new, target, scopes, evidence_id):
    """Everything outside the fields derive may change must be identical."""

    def limit_view(limit):
        view = dict(limit)
        if limit["scope_id"] in scopes:
            dated = limit.get("verified_at") is not None
            for key in EVIDENCE_FIELDS:
                view.pop(key, None)
            if not dated and is_local_day(limit):
                view.pop("capacity")
        return view

    if [limit_view(x) for x in old["quota_limits"]] != [limit_view(x) for x in new["quota_limits"]]:
        raise Stop("a limit changed outside the renewed evidence and the local capacities")
    if old["quota_scopes"] != new["quota_scopes"]:
        raise Stop("a quota scope changed")

    def pin(t):
        return (
            t["id"],
            t["provider_id"],
            t["model_id"],
            t["account_id"],
            t.get("project_id"),
            t["credential_id"],
            t.get("openrouter_provider"),
            list(t.get("quota_scope_ids", [])),
        )

    if [pin(t) for t in old["targets"]] != [pin(t) for t in new["targets"]]:
        raise Stop("a target identity changed")
    for t_old, t_new in zip(old["targets"], new["targets"]):
        if t_old["id"] != target["id"] and {**t_old, "enabled": None} != {
            **t_new,
            "enabled": None,
        }:
            raise Stop("another target changed beyond being disabled")
    ident = lambda c: (c["id"], c.get("account_id"), c.get("project_id"), c["secret_reference"])  # noqa: E731
    if [ident(c) for c in old["credentials"]] != [ident(c) for c in new["credentials"]]:
        raise Stop("a credential identity changed")
    for m_old, m_new in zip(old["models"], new["models"]):
        if m_old["external_model_id"] != m_new["external_model_id"] or m_old["id"] != m_new["id"]:
            raise Stop("a model identity changed")
        if m_old["id"] != target["model_id"] and m_old != m_new:
            raise Stop("another provider's model changed")
    for e_old, e_new in zip(old["verification_evidence"], new["verification_evidence"]):
        if e_old["id"] != evidence_id and e_old != e_new:
            raise Stop("another provider's evidence changed")


# -- binding ----------------------------------------------------------------------------------
# Key FORMAT recognition is a heuristic: it catches a wrong or truncated variable, never proves
# that the provider accepts the key. Google documents no prefix, length or character set; the
# patterns below are the observed shapes.
# - Gemini standard API key (before 2026-05-28): "AIza" + 35 URL-safe characters.
# - Gemini authorization key (the AI Studio default since 2026-05-28): "AQ." + URL-safe
#   characters, exactly one dot. No fixed length is assumed.
KEY_FORMATS = {
    "gemini": (
        ("standard", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
        ("authorization", re.compile(r"AQ\.[0-9A-Za-z_-]{20,}")),
    ),
    "groq": (("standard", re.compile(r"gsk_\S+")),),  # unchanged: prefix only
}


def key_format(provider, key):
    """The recognized format name, or ``unrecognized``. Never returns any key character."""
    for name, pattern in KEY_FORMATS.get(provider, ()):
        if pattern.fullmatch(key):
            return name
    return "unrecognized"


def binding(config, provider, environ, console_suffix):
    target = next(t for t in config["targets"] if t["provider_id"] == provider)
    credential = by_id(config, "credentials", target["credential_id"])
    name = credential["secret_reference"]
    key = environ.get(name, "")
    found = key_format(provider, key) if key else "unrecognized"
    return {
        "variable": name,
        "set": bool(key),
        "key_format": found,
        "provider_key_shape": found != "unrecognized",
        "matches_console_suffix": bool(key)
        and len(console_suffix) == 4
        and key[-4:] == console_suffix,
        "note": "format is a heuristic, not proof of provider authentication",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("show")
    s.add_argument("registry")
    d = sub.add_parser("derive")
    d.add_argument("source")
    d.add_argument("out")
    d.add_argument("--provider", required=True, choices=sorted(PROVIDERS))
    d.add_argument("--requests", type=int)
    d.add_argument("--tokens", type=int)
    d.add_argument("--json", action="store_true")
    b = sub.add_parser("binding")
    b.add_argument("registry")
    b.add_argument("--provider", required=True, choices=sorted(PROVIDERS))
    args = parser.parse_args(argv)

    if args.command == "show":
        with open(args.registry) as f:
            print("\n".join(show(yaml.safe_load(f))))
        return 0
    if args.command == "binding":
        with open(args.registry) as f:
            config = yaml.safe_load(f)
        suffix = getpass.getpass("last 4 characters of the key shown in the console (hidden): ")
        result = binding(config, args.provider, os.environ, suffix.strip())
        print(json.dumps(result, sort_keys=True))
        checks = ("set", "provider_key_shape", "matches_console_suffix")
        return 0 if all(result[k] for k in checks) else 1
    try:
        if os.environ.get("PAYMENT_METHOD") != "none":
            raise Stop("set PAYMENT_METHOD=none only after confirming it in the console")
        verified = timestamp(os.environ["VERIFIED_AT"])
        with open(args.source) as f:
            old = yaml.safe_load(f)
        new, facts = derive(
            old,
            args.provider,
            verified,
            os.environ["LIMITS_REFERENCE"],
            requests=args.requests,
            tokens=args.tokens,
            json_output=args.json,
        )
    except (Stop, KeyError, ValueError) as error:
        print(f"STOP: {error}")
        return 1
    try:  # the gateway's own schema, when this runs in the project environment
        from zerocost_gateway.config.registry import GatewayConfig
    except ImportError:
        print("STOP: run with the project environment (.venv-local/bin/python)")
        return 1
    try:
        GatewayConfig.model_validate(new)
    except Exception as error:  # noqa: BLE001 - report the schema error, write nothing
        print(f"STOP: the derived registry is invalid: {type(error).__name__}")
        return 1
    fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as f:
        yaml.safe_dump(new, f, sort_keys=False, default_flow_style=None, width=200)
    for key, value in facts.items():
        print(f"{key}: {value}")
    print("other providers, scopes, target and credential identities: UNCHANGED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
