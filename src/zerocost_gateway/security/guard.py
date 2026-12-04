"""Shared fail-closed authorization for legacy and registry target evidence."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from zerocost_gateway.domain.contracts import CompletionRequest, ModelDescriptor, RoutingTarget
from zerocost_gateway.domain.errors import ZeroCostPolicyError
from zerocost_gateway.security.modes import is_live_execution
from zerocost_gateway.settings import Settings

APPROVED_IMPLEMENTED_MODEL = "groq/openai/gpt-oss-20b"
OFFICIAL_REFERENCES = {
    "https://console.groq.com/docs/rate-limits",
    "https://console.groq.com/docs/billing-faqs",
}
OFFICIAL_HOSTS = {
    "groq": {"console.groq.com"},
    "gemini": {"ai.google.dev", "aistudio.google.com"},
    "openrouter": {"openrouter.ai"},
}


@dataclass(frozen=True)
class AuthorizationEvidence:
    source: str
    provider_id: str
    verified_at: datetime | None
    expires_at: datetime | None
    documentation_reference: str
    evidence_reference: str = field(repr=False)
    eligible: bool
    billing_protected: bool
    no_charge: bool
    owner_local_authorized: bool = False
    owner_free_plan: bool = False
    owner_no_payment: bool = False
    owner_target_bound: bool = False
    pricing_verified_at: datetime | None = None


def _authorize_common(settings, evidence: AuthorizationEvidence, req, *, owner_attested_local):
    now = datetime.now(timezone.utc)
    start, end = evidence.verified_at, evidence.expires_at
    try:
        url = urlparse(evidence.documentation_reference)
        official = (
            url.scheme == "https"
            and url.hostname in OFFICIAL_HOSTS.get(evidence.provider_id, set())
            and url.username is None
            and url.password is None
            and url.port in (None, 443)
        )
    except ValueError:
        official = False
    if not (
        is_live_execution(settings)  # LIVE, or RECORD (an authorized live execution)
        and settings.live_inference_enabled
        and not settings.paid_fallback_enabled
    ):
        raise ZeroCostPolicyError("dispatch_denied")
    if not 1 <= req.max_tokens <= settings.max_output_tokens:
        raise ZeroCostPolicyError("unsafe_request_bounds")
    if not (
        evidence.source in {"owner_attested", "provider_verified"}
        and evidence.eligible
        and evidence.billing_protected
        and evidence.no_charge
        and len(evidence.evidence_reference.strip()) >= 12
        and official
    ):
        raise ZeroCostPolicyError("billing_unknown")
    if start is None or end is None or start.utcoffset() is None or end.utcoffset() is None:
        raise ZeroCostPolicyError("billing_unknown")
    if not (start <= now < end and end - start <= timedelta(days=30)):
        raise ZeroCostPolicyError("billing_evidence_expired")
    if evidence.pricing_verified_at is not None and not (
        evidence.pricing_verified_at.utcoffset() is not None
        and start <= evidence.pricing_verified_at <= now
    ):
        raise ZeroCostPolicyError("billing_evidence_expired")
    if evidence.source == "owner_attested" and not (
        owner_attested_local
        and evidence.owner_local_authorized
        and evidence.owner_free_plan
        and evidence.owner_no_payment
        and evidence.owner_target_bound
        and end - start <= timedelta(hours=24)
    ):
        raise ZeroCostPolicyError()
    if evidence.source != "owner_attested" and evidence.owner_local_authorized:
        raise ZeroCostPolicyError()


def enforce(
    settings: Settings,
    model: ModelDescriptor,
    target: RoutingTarget,
    req: CompletionRequest,
    *,
    owner_attested_local: bool = False,
):
    """Normalize legacy values into the same evidence policy used by the registry."""
    if not (
        settings.target_authorized
        and settings.model_approved
        and model.enabled
        and model.provider_id == target.provider_id == "groq"
        and model.provider_model_id == APPROVED_IMPLEMENTED_MODEL
        and target.model_id == model.public_model_id == req.model == settings.public_model
        and target.account_id == settings.account_id
        and target.account_id.strip()
        and target.credential_id == settings.credential_id
        and target.credential_id.strip()
        and target.project_id == settings.project_id
        and target.secret_reference == settings.credential_env
        and target.secret_reference.strip()
        and model.provider_model_id == settings.provider_model
        and settings.provider_id == "groq"
        and settings.billing_policy == "free_only"
        and settings.verification_reference in OFFICIAL_REFERENCES
    ):
        raise ZeroCostPolicyError()
    if not settings.legacy_pricing_verified:
        raise ZeroCostPolicyError("billing_unknown")
    if settings.verification_source == "provider_verified" and not (
        settings.legacy_verified_account_id == target.account_id
        and settings.legacy_verified_project_id == target.project_id
        and settings.legacy_verified_credential_id == target.credential_id
        and settings.legacy_verified_provider_model == model.provider_model_id
    ):
        raise ZeroCostPolicyError("billing_unknown")
    if settings.verification_source == "owner_attested" and (
        settings.legacy_verified_account_id
        or settings.legacy_verified_project_id is not None
        or settings.legacy_verified_credential_id
        or settings.legacy_verified_provider_model
    ):
        raise ZeroCostPolicyError("billing_unknown")
    if settings.verification_source != "owner_attested" and (
        settings.owner_account_plan != "unknown"
        or settings.owner_payment_method != "unknown"
        or settings.owner_no_charge_confirmed
        or settings.owner_local_development_authorized
        or settings.owner_attested_account_id
        or settings.owner_attested_project_id is not None
        or settings.owner_attested_credential_id
        or settings.owner_attested_provider_model
    ):
        raise ZeroCostPolicyError()
    evidence = AuthorizationEvidence(
        source=settings.verification_source,
        provider_id="groq",
        verified_at=settings.verified_at,
        expires_at=settings.verification_expires_at,
        documentation_reference=settings.verification_reference,
        evidence_reference=settings.owner_evidence_reference,
        eligible=settings.account_eligibility == "verified",
        billing_protected=settings.billing_protection == "verified",
        no_charge=(
            settings.owner_no_charge_confirmed
            if settings.verification_source == "owner_attested"
            else settings.billing_protection == "verified"
        ),
        owner_local_authorized=settings.owner_local_development_authorized,
        owner_free_plan=settings.owner_account_plan == "free",
        owner_no_payment=settings.owner_payment_method == "none",
        owner_target_bound=(
            settings.owner_attested_account_id == target.account_id
            and settings.owner_attested_project_id == target.project_id
            and settings.owner_attested_credential_id == target.credential_id
            and settings.owner_attested_provider_model == model.provider_model_id
        ),
        pricing_verified_at=settings.verified_at,
    )
    _authorize_common(settings, evidence, req, owner_attested_local=owner_attested_local)


def enforce_registry(settings, registry, target, req, *, owner_attested_local=False):
    """Normalize registry evidence and apply the shared policy to this exact target."""
    if registry.get_target(target.id) != target:
        raise ZeroCostPolicyError()
    provider = registry.get_provider(target.provider_id)
    model = registry.get_model(target.model_id)
    account = registry.get_account(target.account_id)
    credential = registry.get_credential(target.credential_id)
    policies = registry.config.policies
    if not (
        policies.live_enabled
        and policies.free_only
        and not policies.paid_fallback_enabled
        and target.enabled
        and provider.enabled
        and model.enabled
        and account.enabled
        and credential.enabled
        and account.authorization_status == "authorized"
        and account.billing_policy == "free_only"
        and model.provider_id == account.provider_id == provider.id == target.provider_id
        and credential.account_id == account.id
        and credential.project_id == target.project_id
        and model.id == target.model_id
        and credential.id == target.credential_id
        and model.upstream_capabilities.text_generation is True
        and model.gateway_capabilities.text_generation is True
    ):
        raise ZeroCostPolicyError()
    if model.maximum_output_tokens is None or req.max_tokens > model.maximum_output_tokens:
        raise ZeroCostPolicyError("unsafe_request_bounds")
    if not (
        model.prompt_price == 0
        and model.completion_price == 0
        and model.pricing_verified_at is not None
        and target.verification_evidence_id is not None
        and (provider.id != "openrouter" or model.request_price == 0)
    ):
        raise ZeroCostPolicyError("billing_unknown")
    if target.project_id:
        project = registry.get_project(target.project_id)
        if not project.enabled or project.account_id != account.id:
            raise ZeroCostPolicyError()
    evidence = registry.get_evidence(target.verification_evidence_id)
    if (
        evidence.provider_id,
        evidence.account_id,
        evidence.project_id,
        evidence.credential_id,
        evidence.model_id,
    ) != (
        target.provider_id,
        target.account_id,
        target.project_id,
        target.credential_id,
        target.model_id,
    ):
        raise ZeroCostPolicyError()
    if evidence.account_plan != "free":
        raise ZeroCostPolicyError()
    if target.provider_id == "openrouter" and not (
        evidence.byok_disabled and evidence.upstream_provider == target.openrouter_provider
    ):
        raise ZeroCostPolicyError()
    normalized = AuthorizationEvidence(
        source=evidence.source,
        provider_id=provider.id,
        verified_at=evidence.verified_at,
        expires_at=evidence.expires_at,
        documentation_reference=evidence.documentation_reference,
        evidence_reference=evidence.evidence_reference,
        eligible=evidence.free_tier_verified,
        billing_protected=evidence.billing_protection_verified,
        no_charge=evidence.no_charge_confirmed,
        owner_local_authorized=evidence.local_development_authorized,
        owner_free_plan=evidence.account_plan == "free",
        owner_no_payment=evidence.payment_method == "none",
        owner_target_bound=True,
        pricing_verified_at=model.pricing_verified_at,
    )
    _authorize_common(settings, normalized, req, owner_attested_local=owner_attested_local)
