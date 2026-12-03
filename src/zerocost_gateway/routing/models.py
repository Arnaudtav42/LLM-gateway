"""Framework-independent routing contracts. Secrets never enter these records."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class RoutingRequest:
    request_id: str
    requested_public_alias: str
    required_capabilities: tuple[str, ...] = ("text_generation",)


@dataclass(frozen=True)
class RoutingCandidate:
    target_id: str
    public_alias: str
    provider_id: str
    model_id: str
    account_id: str
    credential_id: str
    quota_scope_ids: tuple[str, ...]
    priority: int
    quality_preference: float | None


@dataclass(frozen=True)
class CandidateEvaluation:
    candidate: RoutingCandidate
    eligible: bool
    exclusion_reasons: tuple[str, ...] = ()
    quota_snapshot: dict | None = None
    score_components: dict[str, float] = field(default_factory=dict)
    final_score: float | None = None
    security_reason: str | None = None


@dataclass(frozen=True)
class RoutingDecision:
    request_id: str
    requested_alias: str
    ordered_candidates: tuple[CandidateEvaluation, ...]
    applied_strategy: str
    evaluations: tuple[CandidateEvaluation, ...]


@dataclass
class ExecutionAttempt:
    attempt_id: str
    parent_request_id: str
    target_id: str
    reservation_id: str | None = None
    dispatched: bool = False
    outcome: str | None = None
