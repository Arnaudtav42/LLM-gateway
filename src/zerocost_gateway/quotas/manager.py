"""Quota policy resolution and application-facing reservation service."""

from datetime import datetime, timezone
from pathlib import Path

import yaml
from pydantic import TypeAdapter, ValidationError

from zerocost_gateway.config.registry import ConfigError, UniqueLoader
from zerocost_gateway.domain.errors import QuotaConfigurationError
from zerocost_gateway.quotas.estimator import ApproximateEstimator
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.quotas.scope_resolver import resolve_scopes


class QuotaManager:
    def __init__(self, repository, limits, *, estimator=None):
        self.repository = repository
        self.limits = tuple(limits)
        self.estimator = estimator or ApproximateEstimator()
        if len({item.id for item in self.limits}) != len(self.limits):
            raise QuotaConfigurationError("duplicate_limit")

    def policies(self, scope_ids, scopes_verified):
        if not scopes_verified or not scope_ids or len(set(scope_ids)) != len(scope_ids):
            raise QuotaConfigurationError("scope_not_verified")
        now = self.repository.clock()
        scoped = tuple(item for item in self.limits if item.scope_id in scope_ids)
        for item in scoped:
            if not item.enabled:
                raise QuotaConfigurationError("limit_disabled", item.id)
        limits = scoped
        if set(scope_ids) != {item.scope_id for item in limits}:
            raise QuotaConfigurationError("scope_without_limits")
        if not {"REQUESTS", "TOKENS"} <= {item.metric for item in limits}:
            raise QuotaConfigurationError("required_metrics_missing")
        for item in limits:
            if item.verified_at is not None and not item.verified_at <= now < item.expires_at:
                raise QuotaConfigurationError("limit_evidence_not_current", item.id)
            if (
                item.metric in {"TOKENS", "INPUT_TOKENS", "OUTPUT_TOKENS"}
                and not item.allow_estimates
            ):
                raise QuotaConfigurationError("token_estimates_not_allowed", item.id)
        return limits

    def demand(self, limits, request):
        try:
            input_tokens = self.estimator.estimate_input(request)
            if type(input_tokens) is not int or input_tokens < 1:
                raise ValueError
            amounts = {
                "REQUESTS": 1,
                "CONCURRENT_REQUESTS": 1,
                "INPUT_TOKENS": input_tokens,
                "OUTPUT_TOKENS": request.max_tokens,
                "TOKENS": input_tokens + request.max_tokens,
            }
            return {limit.id: amounts[limit.metric] for limit in limits}
        except (ValueError, KeyError, TypeError, NotImplementedError):
            raise QuotaConfigurationError("demand_invalid") from None

    def reserve(self, scope_ids, scopes_verified, request, request_id, *, binding=None):
        limits = self.policies(scope_ids, scopes_verified)
        self.repository.cleanup(self.limits)
        reservation = self.repository.reserve(
            limits, self.demand(limits, request), request_id, binding=binding
        )
        return reservation, limits

    def availability(self, target_id, scope_ids, scopes_verified, request):
        limits = self.policies(scope_ids, scopes_verified)
        entries = self.repository.availability(limits, self.demand(limits, request))
        target_cooldown = self.repository.target_cooldown(target_id)
        if target_cooldown is not None:
            until = datetime.fromtimestamp(target_cooldown, timezone.utc).isoformat()
            for entry in entries:
                entry["available"] = False
                entry["cooldown_until"] = max(entry["cooldown_until"] or until, until)
                entry["next_eligible_at"] = None
        exhausted = [item for item in entries if not item["available"]]
        next_time = None
        if exhausted and all(item["next_eligible_at"] for item in exhausted):
            next_time = max(item["next_eligible_at"] for item in exhausted)
        return {
            "target_id": target_id,
            "limits": entries,
            "available": all(item["available"] for item in entries),
            "exhausted_limits": [item["limit_id"] for item in entries if not item["available"]],
            "next_eligible_at": next_time,
        }


def manager_for(settings, registry, *, read_only=False):
    if registry is not None:
        limits = registry.config.quota_limits
    else:
        if not settings.quota_policy_file:
            raise QuotaConfigurationError("no_limits")
        try:
            raw = Path(settings.quota_policy_file).read_bytes()
            if len(raw) > 262144:
                raise ValueError
            data = yaml.load(raw, Loader=UniqueLoader)
            if not isinstance(data, dict) or set(data) != {"quota_limits"}:
                raise ValueError
            limits = TypeAdapter(tuple[QuotaLimit, ...]).validate_python(data["quota_limits"])
        except (OSError, yaml.YAMLError, ValidationError, ValueError, TypeError, ConfigError):
            raise QuotaConfigurationError("policy_file_invalid") from None
    if not limits:
        raise QuotaConfigurationError("no_limits")
    if read_only:
        repository = QuotaRepository(settings.quota_database, read_only=True)
    else:
        # M08.2: the gateway states its audit configuration explicitly; the ledger refuses
        # a disabled configuration while its outbox is active.
        from zerocost_gateway.audit.config import audit_active

        repository = QuotaRepository(
            settings.quota_database,
            audit=audit_active(settings),
            audit_capacity=settings.audit_outbox_max_events,
        )
    if not read_only:
        repository.recover()
        repository.cleanup(limits)
    return QuotaManager(
        repository, limits, estimator=ApproximateEstimator(settings.quota_estimation_margin_percent)
    )


def target_scopes(registry, target, settings):
    if registry is None:
        return settings.quota_scope_ids, settings.quota_scopes_verified
    return resolve_scopes(registry, target), target.quota_scopes_verified
