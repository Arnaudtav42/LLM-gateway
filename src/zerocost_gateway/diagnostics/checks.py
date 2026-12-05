"""Read-only operator diagnostics over trusted local configuration (M08.3).

``run(settings)`` inspects the configuration, zero-cost evidence, the quota ledger,
protected storage and quota audit history, and returns one bounded, sanitized report. It is
strictly observational:

- it never constructs the gateway service, a provider adapter or transport, and never
  resolves a credential (no ``providers``, ``credentials`` or ``security.credentials``
  module is imported) and makes no network request;
- the quota ledger is opened only with ``QuotaRepository(read_only=True)`` (SQLite
  ``mode=ro``): no initialization, migration, recovery, lease expiry, cleanup, definition
  pin or evidence renewal;
- protected storage is opened only with ``read_only=True`` (no creation, no WAL switch, no
  write transaction, no decryption); the audit database and the ledger outbox only with
  ``mode=ro`` (no delivery, no cleanup, no activation or deactivation);
- a missing database is reported, never created.

SQLite limitation: opening a WAL database read-only may create empty ``-wal``/``-shm``
sidecar files when they are absent; database contents never change.

Each check has a ``status`` (``STATUSES``) and a ``basis`` saying what kind of fact it is:

- ``local_fact``: verified by this command from local files and configuration;
- ``owner_attested``: owner attestation recorded in the configuration, reported, not
  verified;
- ``recorded_evidence``: provider-verified evidence recorded by the owner in the
  configuration; its current truth at the provider is not verified;
- ``not_verified``: a provider-side fact this command cannot verify (billing plan, prices,
  provider quotas).

Authorization verdicts come from the authoritative guard (``security.guard``) and quota
figures from the authoritative ledger calculation (``QuotaManager.availability``); nothing
here re-implements enforcement. Output never contains secrets, credential references,
evidence references, account, credential or limit identifiers, prompts, completions,
reservation ids or file paths.
"""

import os
from datetime import datetime, timezone
from urllib.parse import urlparse

DOCTOR_VERSION = 1
STATUSES = ("OK", "WARNING", "ERROR", "DISABLED", "NOT_APPLICABLE", "NOT_VERIFIED")
BASES = ("local_fact", "owner_attested", "recorded_evidence", "not_verified")
COMPONENTS = ("configuration", "evidence", "quota", "storage", "audit")
MAX_TARGETS = 64
MAX_LIMITS_PER_TARGET = 32
EXPIRING_FRACTION = 0.25  # evidence is "expiring" in the last quarter of its validity
LIVE_MODES = frozenset({"live", "record"})
RENEWAL_GUIDANCE = (
    "Re-verify with the provider, record renewed evidence in the trusted configuration "
    "(docs/LIVE_VALIDATION.md), then restart the gateway; the doctor never renews evidence."
)


def iso(timestamp):
    if timestamp is None:
        return None
    if isinstance(timestamp, datetime):
        return timestamp.astimezone(timezone.utc).isoformat()
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def duration(seconds):
    """Human-readable duration, e.g. ``2d 03h``, ``4h 05m``, ``12m 30s``, ``45s``."""
    if seconds is None:
        return None
    seconds = int(round(abs(seconds)))
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours:02d}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def moment(value, now, *, name):
    """``{name}: ISO UTC, {name}_in_seconds, {name}_in (human; negative means past)}``."""
    if value is None:
        return {name: None}
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        value = datetime.fromtimestamp(value, timezone.utc)
    delta = (value - now).total_seconds()
    human = duration(delta)
    return {
        name: iso(value),
        f"{name}_in_seconds": round(delta),
        f"{name}_in": human if delta >= 0 else f"{human} ago",
    }


class Report:
    def __init__(self, now):
        self.now = now
        self.checks = []
        self.internal_failure = False

    def add(self, check_id, status, summary, *, basis="local_fact", details=None, action=None):
        assert status in STATUSES and basis in BASES
        self.checks.append(
            {
                "id": check_id,
                "component": check_id.split(".", 1)[0],
                "status": status,
                "basis": basis,
                "summary": summary,
                "details": details or {},
                "action": action,
            }
        )

    def result(self):
        counts = {status: 0 for status in STATUSES}
        for check in self.checks:
            counts[check["status"]] += 1
        overall = "ERROR" if counts["ERROR"] else "WARNING" if counts["WARNING"] else "OK"
        return {
            "doctor_version": DOCTOR_VERSION,
            "generated_at": iso(self.now),
            "read_only": True,
            "label": (
                "local read-only diagnostics; provider billing, prices and provider-side "
                "quotas are not verified"
            ),
            "summary": {
                "status": overall,
                "counts": counts,
                "internal_failure": self.internal_failure,
            },
            "checks": self.checks,
        }


def _guarded(report, component, function, *args):
    from zerocost_gateway.domain.errors import GatewayError

    try:
        return function(report, *args)
    except GatewayError as exc:
        # An expected, sanitized refusal that escaped a check: report it, never hide it.
        report.add(
            f"{component}.unavailable",
            "ERROR",
            f"{component} diagnostics refused ({exc.code}"
            + (f": {exc.reason}" if isinstance(getattr(exc, "reason", None), str) else "")
            + ")",
        )
    except Exception as exc:  # noqa: BLE001 - reported as an internal failure, never as OK
        report.internal_failure = True
        report.add(
            f"{component}.internal_error",
            "ERROR",
            f"{component} diagnostics failed unexpectedly ({type(exc).__name__}); "
            "this is a doctor defect, not a verified result",
        )
    return None


# --- entry point ---------------------------------------------------------------------------


def run(settings, *, now=None, integrity=True) -> dict:
    """Diagnose ``settings`` (already loaded from the trusted environment)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    report = Report(now)
    registry = _guarded(report, "configuration", _configuration, settings)
    _guarded(report, "evidence", _evidence, settings, registry)
    _guarded(report, "quota", _quota, settings, registry, integrity)
    _guarded(report, "storage", _storage, settings)
    _guarded(report, "audit", _audit, settings)
    return report.result()


def invalid_settings(errors, *, now=None) -> dict:
    """Report for settings that could not be loaded (names only, never values)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    report = Report(now)
    fields = sorted({"ZEROCOST_" + str(error["loc"][0]).upper() for error in errors[:32]})
    report.add(
        "configuration.settings",
        "ERROR",
        "the trusted environment contains invalid or unknown ZEROCOST_ settings",
        details={"invalid_settings": fields},
        action="Correct or remove the named settings (see .env.example); values are not shown.",
    )
    for component in COMPONENTS[1:]:
        report.add(
            f"{component}.skipped",
            "NOT_VERIFIED",
            "not inspected: the configuration could not be loaded",
        )
    return report.result()


# --- configuration -------------------------------------------------------------------------


def _configuration(report, settings):
    from zerocost_gateway.security.modes import (
        ExecutionModeConfigurationError,
        validate_mode_configuration,
    )

    mode = settings.execution_mode
    details = {
        "execution_mode": mode,
        "live_inference_enabled": settings.live_inference_enabled,
        "paid_fallback_enabled": settings.paid_fallback_enabled,
        "recording_consent": settings.recording_consent,
        "cache_enabled": settings.cache_enabled,
        "cache_consent": settings.cache_consent,
        "replay_aliases_configured": len(settings.replay_aliases),
        "storage_enabled": settings.storage_enabled,
        "audit_enabled": settings.audit_enabled,
        "registry_configured": bool(settings.registry_file),
        "quota_policy_configured": bool(settings.quota_policy_file),
        "gateway_key_configured": bool(
            settings.gateway_api_key and settings.gateway_api_key.get_secret_value()
        ),
    }
    try:
        validate_mode_configuration(settings)
    except ExecutionModeConfigurationError as exc:
        # The messages are fixed texts naming settings, never their values.
        report.add(
            "configuration.mode",
            "ERROR",
            f"contradictory configuration for mode {mode}: {exc}",
            details=details,
            action="Correct the named setting; the gateway refuses to start until then.",
        )
    else:
        report.add(
            "configuration.mode",
            "OK",
            f"execution mode {mode}; startup mode validation passes",
            details=details,
        )
    if settings.paid_fallback_enabled:
        report.add(
            "configuration.paid_fallback",
            "ERROR",
            "paid fallback is enabled; the gateway never allows it and refuses live dispatch",
            action="Unset ZEROCOST_PAID_FALLBACK_ENABLED.",
        )
    if not details["gateway_key_configured"]:
        report.add(
            "configuration.authentication",
            "ERROR",
            "no gateway API key is configured: every authenticated endpoint is refused "
            "(fail closed)",
            action="Set ZEROCOST_GATEWAY_API_KEY in the trusted environment.",
        )
    else:
        report.add("configuration.authentication", "OK", "a gateway API key is configured")
    if mode == "live" and not settings.live_inference_enabled:
        report.add(
            "configuration.live_authorization",
            "WARNING",
            "live mode without ZEROCOST_LIVE_INFERENCE_ENABLED: every live dispatch is refused",
            action="Enable live inference only after the owner authorizes it "
            "(docs/LIVE_VALIDATION.md).",
        )
    if mode not in LIVE_MODES or not settings.registry_file:
        return None
    from zerocost_gateway.config.registry import ConfigError, load_config

    try:
        registry = load_config(settings.registry_file)
    except ConfigError as exc:
        report.add(
            "configuration.registry",
            "ERROR",
            f"the target registry is refused: {exc}",
            action="Correct the registry file; the gateway refuses to start until then.",
        )
        return None
    policies = registry.config.policies
    enabled = [target for target in registry.config.targets if target.enabled]
    policy = {
        "live_enabled": policies.live_enabled,
        "free_only": policies.free_only,
        "paid_fallback_enabled": policies.paid_fallback_enabled,
        "targets": len(registry.config.targets),
        "enabled_targets": len(enabled),
        "virtual_models": len(registry.config.virtual_models),
    }
    if policies.paid_fallback_enabled or not policies.free_only:
        report.add(
            "configuration.registry",
            "ERROR",
            "the registry policy is not zero-cost (free_only off or paid fallback on); "
            "every live dispatch is refused",
            details=policy,
            action="Set policies.free_only: true and policies.paid_fallback_enabled: false.",
        )
    elif not policies.live_enabled:
        report.add(
            "configuration.registry",
            "WARNING",
            "the registry policy disables live dispatch (policies.live_enabled: false)",
            details=policy,
        )
    else:
        report.add("configuration.registry", "OK", "registry loaded and valid", details=policy)
    return registry


# --- zero-cost evidence --------------------------------------------------------------------


def _classify(verified_at, expires_at, now):
    if verified_at is None or expires_at is None:
        return "missing"
    if now < verified_at:
        return "not_yet_valid"
    if now >= expires_at:
        return "expired"
    if (expires_at - now) < (expires_at - verified_at) * EXPIRING_FRACTION:
        return "expiring"
    return "current"


def _official(reference, provider_id):
    from zerocost_gateway.security.guard import OFFICIAL_HOSTS

    try:
        url = urlparse(reference or "")
        return url.scheme == "https" and url.hostname in OFFICIAL_HOSTS.get(provider_id, set())
    except ValueError:
        return False


NOT_VERIFIED_FACTS = [
    "current provider billing plan",
    "current provider prices",
    "provider-side quotas and rate limits",
    "absence of provider charges",
]


def _evidence_check(report, check_id, alias, evidence, verdict, now, extra):
    state = _classify(evidence["verified_at"], evidence["expires_at"], now)
    details = {
        "alias": alias,
        "evidence_source": evidence["source"],
        "validity_state": state,
        **moment(evidence["verified_at"], now, name="verified_at"),
        **moment(evidence["expires_at"], now, name="expires_at"),
        "validity_period": (
            duration((evidence["expires_at"] - evidence["verified_at"]).total_seconds())
            if evidence["verified_at"] and evidence["expires_at"]
            else None
        ),
        "official_documentation_host": evidence["official"],
        "authorization": verdict,
        "claims": evidence["claims"],
        "locally_verified": [
            "evidence bound to this exact target",
            "validity dates and maximum validity",
            "official documentation host",
            *extra,
        ],
        "not_verified": NOT_VERIFIED_FACTS,
    }
    if evidence["source"] == "owner_attested":
        details["evaluated_as"] = "the owner-attested loopback entry point (local_server)"
    basis = "owner_attested" if evidence["source"] == "owner_attested" else "recorded_evidence"
    if verdict != "authorized":
        status = "ERROR"
        summary = f"{alias}: live dispatch refused by the zero-cost guard ({verdict})"
        action = (
            RENEWAL_GUIDANCE
            if state in {"expired", "missing", "not_yet_valid"}
            else ("Correct the target's evidence and policy configuration; never bypass the guard.")
        )
    elif state == "expiring":
        status = "WARNING"
        summary = f"{alias}: evidence expires in {details['expires_at_in']}"
        action = RENEWAL_GUIDANCE
    else:
        status, action = "OK", None
        summary = f"{alias}: authorized by recorded evidence until {details['expires_at']}"
    report.add(check_id, status, summary, basis=basis, details=details, action=action)


def _evidence(report, settings, registry):
    from zerocost_gateway.domain.contracts import CompletionRequest
    from zerocost_gateway.domain.errors import ZeroCostPolicyError
    from zerocost_gateway.security import guard

    now = report.now
    if settings.execution_mode not in LIVE_MODES:
        report.add(
            "evidence.applicability",
            "NOT_APPLICABLE",
            f"mode {settings.execution_mode} never dispatches to a provider",
        )
        return
    report.add(
        "evidence.provider_side",
        "NOT_VERIFIED",
        "provider billing plans, prices and provider-side quotas are not verified by this "
        "command; only recorded evidence and local configuration are checked",
        basis="not_verified",
        details={"not_verified": NOT_VERIFIED_FACTS},
    )
    if registry is not None:
        targets = sorted(
            (t for t in registry.config.targets if t.enabled), key=lambda t: t.public_model_alias
        )
        disabled = len(registry.config.targets) - len(targets)
        if not targets:
            report.add(
                "evidence.targets", "WARNING", "no enabled target: nothing can be dispatched"
            )
        for target in targets[:MAX_TARGETS]:
            record = registry.get_evidence(target.verification_evidence_id)
            model = registry.get_model(target.model_id)
            request = CompletionRequest(
                model=target.public_model_alias,
                messages=[{"role": "user", "content": "x"}],
                max_tokens=1,
            )
            try:
                guard.enforce_registry(
                    settings,
                    registry,
                    target,
                    request,
                    owner_attested_local=record.source == "owner_attested",
                )
                verdict = "authorized"
            except ZeroCostPolicyError as exc:
                verdict = f"refused:{exc.reason}"
            claims = {
                "free_tier_verified": record.free_tier_verified,
                "billing_protection_verified": record.billing_protection_verified,
                "no_charge_confirmed": record.no_charge_confirmed,
                "account_plan": record.account_plan,
                "payment_method": record.payment_method,
            }
            _evidence_check(
                report,
                f"evidence.{target.public_model_alias}",
                target.public_model_alias,
                {
                    "source": record.source,
                    "verified_at": record.verified_at,
                    "expires_at": record.expires_at,
                    "official": _official(record.documentation_reference, record.provider_id),
                    "claims": claims,
                },
                verdict,
                now,
                [
                    "configured zero prompt and completion prices"
                    + (
                        f" (pricing recorded {iso(model.pricing_verified_at)})"
                        if model.pricing_verified_at
                        else ""
                    )
                ],
            )
        if len(targets) > MAX_TARGETS or disabled:
            report.add(
                "evidence.targets",
                "OK" if targets else "WARNING",
                f"{min(len(targets), MAX_TARGETS)} enabled target(s) inspected; "
                f"{disabled} disabled; {max(0, len(targets) - MAX_TARGETS)} not shown",
            )
        return
    if not (settings.public_model and settings.provider_id):
        report.add(
            "evidence.targets",
            "ERROR",
            "no live target is configured (no registry and no single legacy target)",
            action="Configure ZEROCOST_REGISTRY_FILE (docs/LIVE_VALIDATION.md).",
        )
        return
    from zerocost_gateway.domain.contracts import ModelDescriptor, RoutingTarget

    model = ModelDescriptor(settings.public_model, settings.provider_id, settings.provider_model)
    target = RoutingTarget(
        settings.provider_id,
        settings.public_model,
        settings.account_id,
        settings.project_id,
        settings.credential_id,
        settings.quota_scope_ids,
        settings.credential_env,
    )
    request = CompletionRequest(
        model=settings.public_model, messages=[{"role": "user", "content": "x"}], max_tokens=1
    )
    source = settings.verification_source
    try:
        guard.enforce(
            settings, model, target, request, owner_attested_local=source == "owner_attested"
        )
        verdict = "authorized"
    except ZeroCostPolicyError as exc:
        verdict = f"refused:{exc.reason}"
    claims = {
        "account_eligibility": settings.account_eligibility,
        "billing_policy": settings.billing_policy,
        "billing_protection": settings.billing_protection,
    }
    if source == "owner_attested":
        claims |= {
            "account_plan": settings.owner_account_plan,
            "payment_method": settings.owner_payment_method,
            "no_charge_confirmed": settings.owner_no_charge_confirmed,
        }
    _evidence_check(
        report,
        f"evidence.{settings.public_model}",
        settings.public_model,
        {
            "source": source,
            "verified_at": settings.verified_at,
            "expires_at": settings.verification_expires_at,
            "official": _official(settings.verification_reference, settings.provider_id),
            "claims": claims,
        },
        verdict,
        now,
        ["approved single legacy target"],
    )


# --- quota ---------------------------------------------------------------------------------


def _quota(report, settings, registry, integrity):
    from zerocost_gateway.domain.errors import QuotaConfigurationError
    from zerocost_gateway.quotas.repository import QuotaRepository

    now = report.now
    if settings.execution_mode not in LIVE_MODES:
        report.add(
            "quota.applicability",
            "NOT_APPLICABLE",
            f"mode {settings.execution_mode} has no quota ledger; none was opened or created",
        )
        return
    path = settings.quota_database
    if not os.path.isfile(path):
        report.add(
            "quota.ledger",
            "WARNING",
            "the quota ledger does not exist yet; it is created at the next live gateway start",
            details={"exists": False},
        )
        return
    repository = QuotaRepository(path, read_only=True, clock=lambda: now)
    facts = repository.inspect(integrity=integrity)
    ledger = {
        "exists": True,
        "schema_version": facts["schema_version"],
        "audit_schema": facts.get("audit_schema"),
        "integrity_ok": facts.get("integrity"),
    }
    if not facts["supported"]:
        report.add(
            "quota.ledger",
            "ERROR",
            "the quota ledger schema is not supported by this gateway (refused at startup)",
            details=ledger,
            action="Do not modify the ledger; restore the matching gateway version.",
        )
        return
    if facts["integrity"] is False:
        report.add(
            "quota.ledger",
            "ERROR",
            "SQLite integrity check failed",
            details=ledger,
            action="Stop the gateway; keep the file; investigate from a consistent backup "
            "(docs/OPERATIONS.md).",
        )
    elif facts["clock_behind_ledger"]:
        report.add(
            "quota.ledger",
            "ERROR",
            "the system clock is behind the ledger's last transaction time: every quota "
            "operation is refused (clock rollback protection)",
            details={**ledger, **moment(facts["last_ledger_time"], now, name="last_ledger_time")},
            action="Correct the system clock; never edit ledger timestamps.",
        )
    elif facts["schema_version"] < 4:
        report.add(
            "quota.ledger",
            "WARNING",
            f"ledger schema v{facts['schema_version']}: migrated additively at the next start",
            details=ledger,
            action="Back up the ledger first (docs/OPERATIONS.md).",
        )
    else:
        report.add(
            "quota.ledger",
            "OK",
            f"ledger schema v{facts['schema_version']}"
            + ("" if facts["integrity"] is None else ", integrity check passed"),
            details=ledger,
        )
    _reservations(report, facts, now)
    cooldowns = facts["cooldowns"]
    active = cooldowns["scope"]["active"] + cooldowns["target"]["active"]
    report.add(
        "quota.cooldowns",
        "WARNING" if active else "OK",
        f"{active} active provider cooldown(s)" if active else "no active provider cooldown",
        details={
            "scope_cooldowns": cooldowns["scope"]["active"],
            "target_cooldowns": cooldowns["target"]["active"],
            **moment(
                max(
                    (c["latest_until"] for c in cooldowns.values() if c["latest_until"]),
                    default=None,
                ),
                now,
                name="latest_cooldown_until",
            ),
        },
    )
    from zerocost_gateway.quotas.manager import manager_for, target_scopes

    try:
        manager = manager_for(settings, registry, read_only=True)
    except QuotaConfigurationError as exc:
        report.add(
            "quota.policy",
            "WARNING" if exc.reason == "no_limits" else "ERROR",
            f"no usable quota policy ({exc.reason})",
            action="Configure quota limits in the registry or ZEROCOST_QUOTA_POLICY_FILE.",
        )
        return
    manager.repository.clock = lambda: now  # the same instant for every figure
    _limit_evidence(report, manager.limits, now)
    if registry is not None:
        targets = sorted(
            (t for t in registry.config.targets if t.enabled), key=lambda t: t.public_model_alias
        )
    else:
        targets = [None] if settings.public_model else []
    basis = {limit.id: limit.accounting_basis for limit in manager.limits}
    from zerocost_gateway.domain.contracts import CompletionRequest

    for target in targets[:MAX_TARGETS]:
        alias = target.public_model_alias if target else settings.public_model
        scopes, verified = target_scopes(registry, target, settings)
        request = CompletionRequest(
            model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=1
        )
        try:
            snapshot = manager.availability(
                target.id if target else alias, scopes, verified, request
            )
        except QuotaConfigurationError as exc:
            report.add(
                f"quota.{alias}",
                "ERROR",
                f"{alias}: the quota policy refuses this target ({exc.reason})",
                action="Correct the quota scope, limits or limit evidence in the trusted "
                "configuration.",
            )
            continue
        _target_quota(report, alias, snapshot, basis, now)


def _reservations(report, facts, now):
    states = facts["states"]

    def count(state, key="count"):
        return states.get(state, {}).get(key, 0)

    unresolved = [
        states[s]["oldest_created"] for s in ("RESERVED", "DISPATCHED", "UNKNOWN") if s in states
    ]
    details = {
        "by_state": {state: item["count"] for state, item in sorted(states.items())},
        "unknown_with_concurrent_slot": count("UNKNOWN", "with_concurrent_slot"),
        "expired_leases": facts["expired_leases"],
        "dispatched_with_running_worker": facts["held_dispatch_locks"],
        "oldest_unresolved_age": (
            duration((now.timestamp() - min(unresolved))) if unresolved else None
        ),
    }
    orphans = count("DISPATCHED") - facts["held_dispatch_locks"]
    problems, actions = [], []
    if orphans > 0:
        problems.append(f"{orphans} DISPATCHED without a running local worker")
        actions.append(
            "with every gateway process stopped: python -m zerocost_gateway.quotas.admin "
            "recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES (or restart the gateway)"
        )
    if details["unknown_with_concurrent_slot"]:
        problems.append(f"{details['unknown_with_concurrent_slot']} UNKNOWN holding a slot")
        actions.append(
            "only with provider evidence that the request is terminal: python -m "
            "zerocost_gateway.quotas.admin unresolved, then preview and release-slot"
        )
    if facts["expired_leases"]:
        problems.append(f"{facts['expired_leases']} RESERVED lease(s) expired")
        actions.append("expired leases are released at the next reservation or start")
    report.add(
        "quota.reservations",
        "WARNING" if problems else "OK",
        "; ".join(problems) if problems else "no unresolved reservation needs attention",
        details=details,
        action="; ".join(actions) or None,
    )


def _limit_evidence(report, limits, now):
    dated = [limit for limit in limits if limit.enabled and limit.verified_at is not None]
    if not dated:
        return
    states = [_classify(limit.verified_at, limit.expires_at, now) for limit in dated]
    expired = sum(state in {"expired", "not_yet_valid"} for state in states)
    expiring = states.count("expiring")
    earliest = min(limit.expires_at for limit in dated)
    report.add(
        "quota.limit_evidence",
        "ERROR" if expired else "WARNING" if expiring else "OK",
        f"{len(dated)} dated quota limit(s): {expired} not current, {expiring} expiring",
        basis="recorded_evidence",
        details={"dated_limits": len(dated), **moment(earliest, now, name="earliest_expiry")},
        action=RENEWAL_GUIDANCE if expired or expiring else None,
    )


def _target_quota(report, alias, snapshot, basis, now):
    limits = []
    for entry in snapshot["limits"][:MAX_LIMITS_PER_TARGET]:
        item = {
            "metric": entry["metric"],
            "window": entry["window"],
            "accounting_basis": basis.get(entry["limit_id"]),
            "capacity": entry["capacity"],
            "committed": entry["used"],
            "conservative_unknown": entry["unknown"],
            "in_flight_reserved": entry["reserved"] - entry["unknown"],
            "remaining": entry["remaining"],
            "available": entry["available"],
            **moment(entry["cooldown_until"], now, name="cooldown_until"),
        }
        if entry["window"] in {"fixed", "calendar_day"}:
            item.update(moment(entry["reset_at"], now, name="window_reset_at"))
        elif entry["window"] == "rolling":
            item.update(moment(entry["earliest_release_at"], now, name="earliest_release_at"))
            item.update(moment(entry["full_release_at"], now, name="full_release_at"))
            item["renewal"] = (
                "rolling window: capacity returns gradually as recorded usage ages out; "
                "there is no single reset"
            )
        else:
            item["renewal"] = "slots return when in-flight requests finish or are recovered"
        limits.append(item)
    exhausted = [item["metric"] for item in limits if not item["available"]]
    details = {
        "label": "local accounting only; not the provider's remaining quota",
        "limits": limits,
        **moment(snapshot["next_eligible_at"], now, name="next_eligible_at"),
        "committed_meaning": "provider-reported usage for 'actual' limits; otherwise the "
        "reserved amount",
        "unknown_meaning": "conservatively charged reservations whose outcome is unknown; "
        "not confirmed usage",
    }
    if snapshot["available"]:
        report.add(f"quota.{alias}", "OK", f"{alias}: local quota available", details=details)
    else:
        report.add(
            f"quota.{alias}",
            "WARNING",
            f"{alias}: locally exhausted or cooling down ({', '.join(exhausted) or 'cooldown'})",
            details=details,
            action="Wait for the window or cooldown; never reset or edit the ledger.",
        )


# --- protected storage ---------------------------------------------------------------------


def _storage(report, settings):
    from zerocost_gateway.storage.config import open_protected_store, validate_storage_settings
    from zerocost_gateway.storage.errors import StorageError, StorageKeyError

    if not settings.storage_enabled:
        report.add("storage.protected_store", "DISABLED", "protected storage is disabled")
        return
    used = settings.execution_mode in {"record", "replay"} or settings.cache_enabled
    try:
        validate_storage_settings(settings)
    except StorageError as exc:
        report.add(
            "storage.protected_store",
            "ERROR",
            f"protected storage configuration refused ({exc.code}: {exc.reason})",
            action="Correct ZEROCOST_STORAGE_KEY or ZEROCOST_STORAGE_DATABASE; values are not "
            "shown. Never generate a new key for an existing store.",
        )
        return
    if not os.path.lexists(settings.storage_database):
        report.add(
            "storage.protected_store",
            "WARNING" if used else "OK",
            "the protected store does not exist yet"
            + ("; it is created at the next gateway start" if used else " (unused in this mode)"),
            details={"exists": False, "used_in_this_mode": used},
        )
        return
    try:
        store = open_protected_store(
            settings, read_only=True, clock=lambda: int(report.now.timestamp())
        )
        stats = store.stats()
    except StorageKeyError as exc:
        report.add(
            "storage.protected_store",
            "ERROR",
            f"the configured key does not open this store ({exc.reason}); it is refused, "
            "never re-keyed",
            action="Use the key this store was created with; never replace it in place.",
        )
        return
    except StorageError as exc:
        report.add(
            "storage.protected_store",
            "ERROR",
            f"protected store refused ({exc.code}: {exc.reason}); nothing was repaired",
            action="Fix ownership and permissions manually (owner-only directory 0700, files "
            "0600) or restore a consistent backup; the gateway never repairs them.",
        )
        return
    budget_ratio = stats["logical_bytes"] / stats["budget_bytes"]
    counter_ratio = stats["encryptions_used"] / stats["encryption_limit"]
    details = {
        "exists": True,
        "used_in_this_mode": used,
        "schema_version": stats["schema_version"],
        "key_binding": "verified",
        "entries": stats["entries"],
        "logical_bytes": stats["logical_bytes"],
        "budget_bytes": stats["budget_bytes"],
        "budget_used_percent": round(budget_ratio * 100, 1),
        "expired_pending_cleanup": stats["expired_pending_cleanup"],
        "encryptions_used": stats["encryptions_used"],
        "encryption_limit": stats["encryption_limit"],
    }
    problems, actions = [], []
    if budget_ratio >= 0.9:
        problems.append("logical budget at least 90% used")
        actions.append("python -m zerocost_gateway.storage.admin cleanup, or purge a category")
    if stats["expired_pending_cleanup"]:
        problems.append(f"{stats['expired_pending_cleanup']} expired entries pending cleanup")
        actions.append("python -m zerocost_gateway.storage.admin cleanup")
    if counter_ratio >= 0.9:
        problems.append("encryption counter at least 90% of its limit")
        actions.append("plan a new store under a new key (docs/OPERATIONS.md)")
    report.add(
        "storage.protected_store",
        "WARNING" if problems else "OK",
        "; ".join(problems) if problems else "protected store readable under the configured key",
        details=details,
        action="; ".join(dict.fromkeys(actions)) or None,
    )


# --- quota audit history -------------------------------------------------------------------


def _audit(report, settings):
    from zerocost_gateway.audit.config import open_audit_store
    from zerocost_gateway.audit.delivery import ledger_status
    from zerocost_gateway.domain.errors import AuditError
    from zerocost_gateway.quotas import outbox

    now = report.now
    if settings.execution_mode not in LIVE_MODES:
        report.add(
            "audit.configuration",
            "NOT_APPLICABLE" if not settings.audit_enabled else "ERROR",
            f"mode {settings.execution_mode} has no quota ledger to audit",
        )
        return
    ledger = None
    if os.path.isfile(settings.quota_database):
        try:
            ledger = ledger_status(settings.quota_database)
        except AuditError as exc:
            report.add(
                "audit.ledger",
                "ERROR",
                f"the quota ledger is unavailable for audit inspection ({exc.reason})",
            )
            return
    active = bool(ledger and ledger.get("active"))
    if not settings.audit_enabled:
        if active:
            report.add(
                "audit.configuration",
                "ERROR",
                "auditing is disabled in the configuration but active on the ledger: the "
                "gateway refuses to start (active_on_ledger)",
                action="Enable auditing again, or end coverage: python -m "
                "zerocost_gateway.audit.admin drain, then deactivate --confirm "
                "END_AUDIT_COVERAGE.",
            )
        else:
            ended = bool(ledger and ledger.get("audit_schema"))
            report.add(
                "audit.configuration",
                "DISABLED",
                "quota audit history is disabled"
                + ("; an earlier coverage period ended on this ledger" if ended else ""),
            )
        return
    if ledger is None or not ledger.get("audit_schema"):
        report.add(
            "audit.configuration",
            "WARNING",
            "auditing is enabled but not yet active: the next gateway start activates it and "
            "migrates the ledger to schema v5 (additive, never downgraded)",
            action="Back up the ledger first (docs/OPERATIONS.md).",
        )
    elif not active:
        report.add(
            "audit.configuration",
            "WARNING",
            "auditing is enabled; coverage on this ledger has ended and resumes (new "
            "period after a gap) at the next gateway start",
        )
    else:
        report.add(
            "audit.configuration",
            "OK",
            f"auditing active (coverage period {ledger['coverage_epoch']})",
        )
    if ledger is not None and ledger.get("audit_schema"):
        _outbox(report, settings, ledger, now, outbox)
    try:
        store = open_audit_store(
            settings, create=False, read_only=True, clock=lambda: now.timestamp()
        )
        stats = store.stats()
    except AuditError as exc:
        missing = exc.reason == "database_missing"
        report.add(
            "audit.destination",
            "WARNING" if missing else "ERROR",
            "the audit database does not exist yet; it is created at the next gateway start"
            if missing
            else f"audit unavailable: the audit database is refused ({exc.reason})",
            action=None
            if missing
            else "Fix the path, ownership or permissions manually; never delete the database.",
        )
        return
    full = stats["events"] >= stats["max_events"]
    near = stats["events"] >= 0.9 * stats["max_events"]
    report.add(
        "audit.destination",
        "ERROR" if full else "WARNING" if near else "OK",
        "destination full: delivery stops and events stay pending in the outbox"
        if full
        else "destination at least 90% full"
        if near
        else "audit database readable",
        details={
            "events": stats["events"],
            "max_events": stats["max_events"],
            "logical_bytes": stats["logical_bytes"],
            "physical_bytes": stats["physical_bytes"],
            "schema_version": stats["schema_version"],
            "reservations_by_latest_state": stats["reservations_by_latest_state"],
        },
        action="Remove expired history (python -m zerocost_gateway.audit.admin cleanup "
        "--confirm) or raise ZEROCOST_AUDIT_MAX_EVENTS; never delete the database."
        if full or near
        else None,
    )
    report.add(
        "audit.retention",
        "WARNING" if stats["expired_pending_cleanup"] else "OK",
        f"{stats['expired_pending_cleanup']} expired event(s) pending explicit cleanup"
        if stats["expired_pending_cleanup"]
        else "no expired event pending cleanup",
        details={
            "retention_days": stats["retention_days"],
            "expired_pending_cleanup": stats["expired_pending_cleanup"],
            "late_events": stats["late_events"],
        },
        action="python -m zerocost_gateway.audit.admin cleanup --confirm"
        if stats["expired_pending_cleanup"]
        else None,
    )
    _coverage(report, stats["coverage"])


def _outbox(report, settings, ledger, now, outbox):
    capacity = settings.audit_outbox_max_events
    pending, claims = ledger["pending_events"], ledger["claimed_events"]
    backpressure = pending + claims + outbox.ADMISSION_EVENTS > capacity
    oldest_age = (
        None if ledger["oldest_pending"] is None else now.timestamp() - ledger["oldest_pending"]
    )
    stale = oldest_age is not None and oldest_age > 2 * settings.audit_drain_interval_seconds
    failure = ledger.get("last_failure_reason")
    details = {
        "pending_events": pending,
        "claimed_events": claims,
        "outbox_capacity": capacity,
        "free_events": max(0, capacity - pending - claims),
        "oldest_pending_age": duration(oldest_age),
        "last_delivery_failure": failure,
        **moment(ledger.get("last_success"), now, name="last_delivery_success"),
    }
    if backpressure:
        status, summary = (
            "ERROR",
            (
                "outbox capacity exhausted: new reservations are refused (audit_backpressure); "
                "accepted work still reconciles"
            ),
        )
    elif failure == "destination_full" and pending:
        status, summary = "ERROR", "the audit destination is full; events stay pending"
    elif stale:
        status, summary = "WARNING", f"{pending} event(s) pending for {duration(oldest_age)}"
    else:
        status, summary = "OK", f"{pending} event(s) pending"
    report.add(
        "audit.outbox",
        status,
        summary,
        details=details,
        action="python -m zerocost_gateway.audit.admin drain (bounded); then check the destination"
        if status != "OK"
        else None,
    )


def _coverage(report, coverage):
    periods = coverage["periods"]
    gaps = []
    for period in periods:
        if period.get("follows_uncovered_gap"):
            gaps.append(f"period {period['epoch']} follows an uncovered gap")
        if period["ended"] and not period.get("ended_complete"):
            gaps.append(f"period {period['epoch']} ended with uncovered UNKNOWN reservations")
        if period["started"] is None:
            gaps.append(f"period {period['epoch']} has no recorded start")
    if coverage["history_removed_through"]:
        gaps.append(f"history before {coverage['history_removed_through']} was removed")
    report.add(
        "audit.coverage",
        "WARNING" if gaps else "OK",
        "historical coverage is incomplete: " + "; ".join(gaps[:8])
        if gaps
        else f"{len(periods)} recorded coverage period(s); nothing before the first one",
        details={
            "periods": [
                {key: period.get(key) for key in ("epoch", "started", "ended", "ended_complete")}
                for period in periods[:16]
            ],
            "history_removed_through": coverage["history_removed_through"],
            "before_first_period": "not_recorded",
        },
    )
