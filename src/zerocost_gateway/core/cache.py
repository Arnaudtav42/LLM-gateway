"""Exact completion cache contracts (M07.4): scope, keyed identity and response marking.

Framework-independent and free of I/O. The service composes these with the M07.2
``ProtectedStore`` (category ``exact_cache``); nothing here touches providers,
credentials, quotas or the network.

Activation: LIVE mode only, with ``cache_enabled`` and ``cache_consent`` (operator
configuration, never a request) and protected storage. MOCK, REPLAY and RECORD never
cache (refused at startup).

Cacheable scope (same as the M07.3 recordable scope): a non-streaming chat completion
without tool declarations or tool history, selecting text, ``json_object`` or
``json_schema`` output; the completed response must be non-empty text with
``finish_reason`` ``stop``, no tool call, validated by the gateway and accounted as
``COMMITTED``. A request outside this scope is not refused: it simply bypasses the cache
and follows the normal LIVE path.

Stochastic output: a cache hit reuses one earlier sampled completion for an identical
request. With ``temperature`` > 0 (or the provider default) a new upstream call could have
returned different text; enabling the cache is the operator's consent to that reuse.

Identity: one canonical UTF-8 JSON document, keyed by the M07.2 HMAC fingerprint in the
``exact_cache`` category (its own key, so cache and recording identities never collide).
It covers the principal (through the keyed fingerprint), ``CACHE_IDENTITY_VERSION``, the
M07.3 canonical request (request contract version, requested alias, every message and
parameter), the selected physical alias and the effective physical target identity.
Only the 32-byte keyed digest is persisted.
"""

import hashlib
import json

from zerocost_gateway.config.registry import Account, Credential, Model, Provider, Target
from zerocost_gateway.core.recording import canonical_request, check_recordable_request
from zerocost_gateway.domain.errors import CacheUnavailableError, RecordingUnsupportedError
from zerocost_gateway.providers.groq_reasoning import groq_reasoning_controls
from zerocost_gateway.security.dispatch import binding_for

CACHE_CATEGORY = "exact_cache"
# Version of the cache identity document; bump it when the identity contract changes.
CACHE_IDENTITY_VERSION = 1

# Gateway-controlled response marking (documented in docs/ARCHITECTURE.md).
CACHE_HEADER = "X-ZeroCost-Cache"
CACHE_WRITE_HEADER = "X-ZeroCost-Cache-Write"
CACHE_REASON_HEADER = "X-ZeroCost-Cache-Reason"
HIT, MISS, BYPASS = "hit", "miss", "bypass"
STORED, NOT_STORED = "stored", "not_stored"
CACHE_FINGERPRINT = "zerocost-cache-v1"
NOT_STORED_REASONS = frozenset(
    {
        "response_ineligible",
        "accounting_unconfirmed",
        "target_ineligible",
        "cache_entry_exists",
        "payload_too_large",
        "storage_budget_exhausted",
        "storage_unavailable",
    }
)
BYPASS_REASONS = frozenset({"request_ineligible"})

# Every registry field that can reach a provider dispatch, and how the cache identity
# treats it. A field added to these models without a decision here makes the cache fail
# closed (no lookup, no store) instead of being silently ignored.
#
# - identity: part of the effective target identity (in the bound-dispatch fingerprint
#   of ``binding_for`` or in ``_response_affecting``);
# - authorization: rechecked by the normal M05/M06 checks before every hit, never part of
#   the identity (renewable evidence must not invalidate or fork cache entries);
# - descriptive: no effect on the request sent upstream or on authorization.
FIELD_CLASSIFICATION = {
    Target: {
        "identity": {
            "id",
            "provider_id",
            "model_id",
            "account_id",
            "project_id",
            "credential_id",
            "openrouter_provider",
        },
        "authorization": {
            "enabled",
            "public_model_alias",
            "quota_scope_ids",
            "quota_scopes_verified",
            "verification_evidence_id",
            "priority",
            "quality_preference",
        },
        "descriptive": set(),
    },
    Model: {
        "identity": {
            "id",
            "provider_id",
            "external_model_id",
            "openrouter_reasoning",
            "gemini_signature_policy",
        },
        "authorization": {
            "enabled",
            "completion_price",
            "prompt_price",
            "request_price",
            "pricing_verified_at",
            "context_window",
            "maximum_output_tokens",
            "gateway_capabilities",
            "upstream_capabilities",
            "supported_parameters",
        },
        "descriptive": {"display_name", "source_references"},
    },
    Provider: {
        "identity": {"id", "adapter_type"},
        "authorization": {"enabled", "supported_authentication_type"},
        "descriptive": {"display_name", "documentation_references"},
    },
    Credential: {
        "identity": {"id", "account_id", "project_id", "secret_reference"},
        "authorization": {"enabled"},
        "descriptive": set(),
    },
    Account: {
        "identity": {"id", "provider_id"},
        "authorization": {
            "enabled",
            "authorization_status",
            "billing_policy",
            "verification_references",
        },
        "descriptive": set(),
    },
}


def check_identity_contract() -> None:
    """Fail closed when a registry model has a field the cache identity does not classify."""
    for cls, groups in FIELD_CLASSIFICATION.items():
        if set(cls.model_fields) != set().union(*groups.values()):
            raise CacheUnavailableError()


def cache_bypass_reason(request) -> str | None:
    """``None`` if the request is in the cacheable scope, else the sanitized bypass reason.

    An out-of-date request contract (an unclassified request field) is not a bypass: the
    cache fails closed with ``CacheUnavailableError`` and nothing is dispatched.
    """
    from zerocost_gateway.core.recording import MESSAGE_FIELDS, REQUEST_FIELDS
    from zerocost_gateway.domain.contracts import ChatMessage, CompletionRequest

    if (
        set(CompletionRequest.model_fields) != REQUEST_FIELDS
        or set(ChatMessage.model_fields) != MESSAGE_FIELDS
    ):
        raise CacheUnavailableError()
    try:
        check_recordable_request(request)
    except RecordingUnsupportedError:
        return "request_ineligible"
    return None


def target_cacheable(registry, target) -> bool:
    """Native Gemini targets keep provider continuation state: never cached."""
    if registry is None:
        return True
    model = registry.get_model(target.model_id)
    return not (target.provider_id == "gemini" and model.gemini_signature_policy is not None)


def _response_affecting(settings, registry, target) -> dict:
    """Configuration outside the dispatch binding that changes the upstream request."""
    if registry is None:
        upstream = settings.provider_model
        return {
            "adapter": "litellm",
            "groq_controls": dict(groq_reasoning_controls("groq", upstream.removeprefix("groq/"))),
        }
    model = registry.get_model(target.model_id)
    provider = registry.get_provider(target.provider_id)
    if provider.adapter_type == "litellm":
        controls = groq_reasoning_controls("groq", model.external_model_id.removeprefix("groq/"))
    else:
        controls = groq_reasoning_controls(target.provider_id, model.external_model_id)
    return {
        "adapter": provider.adapter_type,
        "openrouter_reasoning": model.openrouter_reasoning,
        "gemini_signature_policy": model.gemini_signature_policy,
        "groq_controls": dict(controls),
    }


def target_identity(settings, registry, target) -> str:
    """Stable digest of the effective physical target (no evidence timestamps, no scopes).

    Reuses the bound-dispatch fingerprint (provider, model, account, project, credential
    reference, upstream model, OpenRouter routing) and adds the adapter and the
    provider-specific request controls.
    """
    check_identity_contract()
    binding = binding_for(settings, registry, target, (), "", "")
    document = {
        "dispatch": binding.target_fingerprint,
        "target": binding.target_id,
        "response_affecting": _response_affecting(settings, registry, target),
    }
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def canonical_cache_document(request, selected_alias: str, identity: str) -> bytes:
    """The exact bytes keyed for one cache entry (never persisted)."""
    document = {
        "cache_identity_version": CACHE_IDENTITY_VERSION,
        "request": json.loads(canonical_request(request)),
        "requested_alias": request.model,
        "selected_alias": selected_alias,
        "target_identity": identity,
    }
    try:
        return json.dumps(
            document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (ValueError, TypeError, UnicodeEncodeError, RecursionError):
        raise RecordingUnsupportedError() from None
