"""Evaluate explicitly configured targets before deterministic ranking."""

from dataclasses import replace

from zerocost_gateway.domain.errors import (
    GatewayError,
    QuotaConfigurationError,
    QuotaPersistenceError,
    UnsupportedCapabilityError,
    ZeroCostPolicyError,
)
from zerocost_gateway.quotas.manager import target_scopes
from zerocost_gateway.routing.models import CandidateEvaluation, RoutingCandidate, RoutingDecision
from zerocost_gateway.routing.scoring import score
from zerocost_gateway.security.dispatch import enforce_capabilities
from zerocost_gateway.security.guard import enforce_registry


class RoutingPlanner:
    def __init__(self, settings, registry, manager, stats):
        self.settings, self.registry, self.manager, self.stats = settings, registry, manager, stats

    def evaluate(self, virtual, request, request_id, *, owner_attested_local=False):
        profile = self.registry.get_routing_profile(virtual.routing_profile_id)
        evaluations = []
        for target_id in virtual.target_ids[: profile.max_candidate_evaluations]:
            target = self.registry.get_target(target_id)
            model = self.registry.get_model(target.model_id)
            scopes, verified = target_scopes(self.registry, target, self.settings)
            candidate = RoutingCandidate(
                target.id,
                target.public_model_alias,
                target.provider_id,
                target.model_id,
                target.account_id,
                target.credential_id,
                scopes,
                target.priority,
                target.quality_preference,
            )
            reason = None
            security_reason = None
            snapshot = None
            try:
                enforce_registry(
                    self.settings,
                    self.registry,
                    target,
                    request,
                    owner_attested_local=owner_attested_local,
                )
            except ZeroCostPolicyError as exc:
                reason = "security_policy"
                security_reason = exc.reason
                # Classify a model-specific output bound without bypassing any
                # authorization rule: the target remains excluded either way.
                if (
                    model.maximum_output_tokens is not None
                    and request.max_tokens > model.maximum_output_tokens
                    and request.max_tokens <= self.settings.max_output_tokens
                ):
                    probe = request.model_copy(update={"max_tokens": model.maximum_output_tokens})
                    try:
                        enforce_registry(
                            self.settings,
                            self.registry,
                            target,
                            probe,
                            owner_attested_local=owner_attested_local,
                        )
                    except ZeroCostPolicyError:
                        pass
                    else:
                        reason = "unsupported_capability"
                        security_reason = None
            if reason is None:
                try:
                    enforce_capabilities(
                        self.settings, self.registry, target, request, self.manager.estimator
                    )
                except UnsupportedCapabilityError:
                    reason = "unsupported_capability"
            if reason is None:
                try:
                    snapshot = self.manager.availability(target.id, scopes, verified, request)
                    if not snapshot["available"]:
                        reason = "quota_exhausted"
                except QuotaPersistenceError:
                    raise
                except QuotaConfigurationError:
                    reason = "quota_configuration"
                except GatewayError:
                    reason = "security_policy"
            evaluation = CandidateEvaluation(
                candidate,
                reason is None,
                (reason,) if reason else (),
                snapshot,
                security_reason=security_reason,
            )
            if reason is None:
                components, final = score(
                    candidate,
                    snapshot,
                    profile.strategy,
                    profile.weights,
                    self.stats.get(target.id),
                )
                evaluation = replace(evaluation, score_components=components, final_score=final)
            evaluations.append(evaluation)
        ranked = sorted(
            (x for x in evaluations if x.eligible),
            key=lambda x: (-x.final_score, x.candidate.public_alias, x.candidate.target_id),
        )
        return RoutingDecision(
            request_id, virtual.id, tuple(ranked), profile.strategy, tuple(evaluations)
        )
