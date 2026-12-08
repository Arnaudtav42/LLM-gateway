"""Single explicit-target completion orchestration."""

import asyncio
import dataclasses
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import uuid
from collections.abc import Callable

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError as JSONSchemaValidationError
from pydantic import ValidationError

from zerocost_gateway.config.registry import Registry, load_config
from zerocost_gateway.credentials.manager import CredentialManager
from zerocost_gateway.domain.contracts import (
    CompletionRequest,
    CompletionResult,
    ModelDescriptor,
    NamedToolChoice,
    RoutingTarget,
    is_reserved_mock_alias,
)
from zerocost_gateway.domain.errors import (
    AuditBackpressureError,
    CacheIntegrityError,
    CacheUnavailableError,
    GatewayError,
    InvalidRequestError,
    InvalidReservationError,
    LocalQuotaExhausted,
    ModelNotFoundError,
    NoAuthorizedTargetError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    QuotaConfigurationError,
    RecordingBudgetExhaustedError,
    RecordingDisabledError,
    RecordingExistsError,
    RecordingInProgressError,
    RecordingIntegrityError,
    RecordingUnavailableError,
    RecordingUnsupportedError,
    ReplayAliasUnauthorizedError,
    ReplayExpiredError,
    ReplayNotFoundError,
    RoutingBudgetError,
    RoutingUnavailableError,
    StorageServiceUnavailableError,
    UnsupportedCapabilityError,
    ZeroCostPolicyError,
)
from zerocost_gateway.observability.metrics import Metrics
from zerocost_gateway.providers.base import LLMProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.quotas.manager import manager_for, target_scopes
from zerocost_gateway.routing.models import ExecutionAttempt
from zerocost_gateway.routing.planner import RoutingPlanner
from zerocost_gateway.routing.scoring import RoutingStats
from zerocost_gateway.security.credentials import resolve_secret
from zerocost_gateway.security.dispatch import (
    binding_for,
    enforce_adapter,
    enforce_capabilities,
    enforce_request_limits,
    request_fingerprint,
)
from zerocost_gateway.security.guard import enforce, enforce_registry
from zerocost_gateway.security.modes import (
    require_live_dispatch,
    validate_mode_configuration,
)
from zerocost_gateway.settings import Settings

logger = logging.getLogger("zerocost_gateway.requests")
# M08.1: sanitized error codes to bounded metric outcomes.
RECORDING_REFUSALS = {
    "recording_exists": "refused_duplicate",
    "recording_in_progress": "refused_in_progress",
    "recording_unsupported": "refused_unsupported",
    "recording_unavailable": "refused_unavailable",
    "storage_unavailable": "refused_unavailable",
    "storage_budget_exhausted": "refused_budget",
    "recording_disabled": "refused_disabled",
}
REPLAY_OUTCOMES = {
    "replay_not_found": "not_found",
    "replay_expired": "expired",
    "recording_integrity": "integrity_error",
    "replay_alias_unauthorized": "alias_unauthorized",
    "storage_unavailable": "unavailable",
    "recording_unsupported": "unsupported",
    "model_not_found": "model_not_found",
}
# WARNING level so it reaches stderr without logging configuration. Only sanitized codes,
# configuration identifiers and local IDs: never bodies, prompts, arguments, headers or keys.
diagnostics = logging.getLogger("zerocost_gateway.diagnostics")


class CompletionService:
    def __init__(
        self,
        settings: Settings,
        provider: LLMProvider | None,
        resolver: Callable[[str], str] = resolve_secret,
        registry: Registry | None = None,
        provider_factory: Callable | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        stream_transport=None,
        store=None,
    ):
        self.settings, self.provider, self.resolver = settings, provider, resolver
        # The protected store: opened at startup only in RECORD and REPLAY (M07.3) and in
        # LIVE with the opt-in exact cache (M07.4).
        self.store = store
        self._recording_lock = threading.Lock()
        self._recording_inflight = set()
        self.registry = registry
        # M08.1: process-local, observational metrics; never read by any decision.
        self.metrics = Metrics(settings.execution_mode)
        # M08.2: durable quota audit delivery (LIVE/RECORD opt-in); observational only.
        from zerocost_gateway.audit.config import AuditDelivery, audit_active

        self.audit = AuditDelivery(settings, self.metrics) if audit_active(settings) else None
        self.provider_factory = provider_factory
        self._clock = monotonic
        self.stream_transport = stream_transport
        from zerocost_gateway.providers.gemini_continuation import ContinuationStore

        self.continuations = ContinuationStore(
            max_entries=settings.gemini_continuation_max_entries,
            ttl=settings.gemini_continuation_ttl_seconds,
        )
        self._client_identity_key = secrets.token_bytes(32)
        self._quota_init_lock = threading.Lock()
        self._quota_manager = None
        self.routing_stats = RoutingStats()
        self.model = ModelDescriptor(
            settings.public_model, settings.provider_id, settings.provider_model
        )
        self.target = RoutingTarget(
            settings.provider_id,
            settings.public_model,
            settings.account_id,
            settings.project_id,
            settings.credential_id,
            settings.quota_scope_ids,
            settings.credential_env,
        )

    def available_models(self, *, owner_attested_local: bool = False) -> list[str]:
        if self.settings.execution_mode == "replay":
            # Only the operator-authorized replay aliases: never aliases found in storage,
            # so discovery reveals nothing about any principal's recordings.
            return list(self.settings.replay_aliases)
        if self.settings.execution_mode == "mock":
            from zerocost_gateway.core.mock import MockEngine

            # Offline catalog only: no live alias, registry check or credential lookup.
            return MockEngine.aliases()
        if self.registry is not None:
            available = []
            for alias in self.registry.list_public_models():
                try:
                    request = CompletionRequest(
                        model=alias, messages=[{"role": "user", "content": "x"}], max_tokens=1
                    )
                    target = self.registry.resolve_public_model(alias)
                    enforce_registry(
                        self.settings,
                        self.registry,
                        target,
                        request,
                        owner_attested_local=owner_attested_local,
                    )
                    manager = self._get_quota_manager()
                    enforce_capabilities(
                        self.settings, self.registry, target, request, manager.estimator
                    )
                    scopes, verified = target_scopes(self.registry, target, self.settings)
                    manager.policies(scopes, verified)
                    CredentialManager(self.registry, self.resolver).resolve(target)
                    available.append(alias)
                except GatewayError:
                    continue
            for virtual in self.registry.config.virtual_models:
                if not virtual.enabled:
                    continue
                profile = self.registry.get_routing_profile(virtual.routing_profile_id)
                for target_id in virtual.target_ids[: profile.max_candidate_evaluations]:
                    target = self.registry.get_target(target_id)
                    try:
                        request = CompletionRequest(
                            model=virtual.id,
                            messages=[{"role": "user", "content": "x"}],
                            max_tokens=1,
                        )
                        enforce_registry(
                            self.settings,
                            self.registry,
                            target,
                            request,
                            owner_attested_local=owner_attested_local,
                        )
                        model = self.registry.get_model(target.model_id)
                        manager = self._get_quota_manager()
                        scopes, verified = target_scopes(self.registry, target, self.settings)
                        manager.policies(scopes, verified)
                        if model.context_window is not None:
                            available.append(virtual.id)
                            break
                    except GatewayError:
                        continue
            return available
        if not self.model.public_model_id or is_reserved_mock_alias(self.model.public_model_id):
            return []
        try:
            request = CompletionRequest(
                model=self.model.public_model_id,
                messages=[{"role": "user", "content": "x"}],
                max_tokens=1,
            )
            enforce(
                self.settings,
                self.model,
                self.target,
                request,
                owner_attested_local=owner_attested_local,
            )
            manager = self._get_quota_manager()
            enforce_capabilities(self.settings, None, self.target, request, manager.estimator)
            scopes, verified = target_scopes(None, self.target, self.settings)
            manager.policies(scopes, verified)
            self.resolver(self.target.secret_reference)
        except GatewayError:
            return []
        return [self.model.public_model_id]

    def client_identity(self, bearer: str) -> bytes:
        return hmac.digest(self._client_identity_key, bearer.encode(), hashlib.sha256)

    def storage_principal(self, bearer: str):
        """The stable storage principal of an *already authenticated* gateway bearer.

        Derived only from the storage master key and the bearer (M07.2), so it survives
        restarts; the bearer is never stored. ``None`` when no store is open.
        """
        if self.store is None:
            return None
        return self.store.keys.principal_for_authenticated_bearer(bearer)

    async def complete(
        self,
        request: CompletionRequest,
        *,
        owner_attested_local: bool = False,
        stream_sink=None,
        client_identity=None,
        storage_principal=None,
        response_headers=None,
    ) -> dict:
        """``response_headers``, if given, receives the sanitized RECORD or cache outcome."""
        request_id, started = uuid.uuid4().hex, time.monotonic()
        outcome = "success"
        try:
            try:
                request = CompletionRequest.model_validate(request.model_dump(exclude_unset=True))
            except (ValidationError, AttributeError, TypeError, ValueError):
                raise InvalidRequestError() from None
            if self.settings.execution_mode == "mock":
                return self._mock_complete(request)
            if self.settings.execution_mode == "replay":
                return await self._replay_complete(request, storage_principal)
            if is_reserved_mock_alias(request.model):
                # Synthetic-only namespace: unknown to LIVE, never routed or dispatched.
                raise ModelNotFoundError()
            require_live_dispatch(self.settings, request.model)
            if self.settings.execution_mode == "live" and self.settings.cache_enabled:
                return await self._cached_complete(
                    request,
                    owner_attested_local,
                    request_id,
                    stream_sink,
                    client_identity,
                    storage_principal,
                    response_headers,
                )
            recording = None
            if self.settings.execution_mode == "record":
                # Scope, consent, storage and duplicates are checked before any dispatch.
                try:
                    recording = await asyncio.to_thread(
                        self._record_prepare, request, storage_principal
                    )
                except GatewayError as exc:
                    self.metrics.inc(
                        "zerocost_recordings_total",
                        outcome=RECORDING_REFUSALS.get(exc.code, "other"),
                    )
                    raise
            try:
                alias, result = await self._live_complete(
                    request, owner_attested_local, request_id, stream_sink, client_identity
                )
                response = self._response(alias, result)
                if recording is not None:
                    headers = await asyncio.to_thread(
                        self._record_persist, recording, alias, result
                    )
                    self.metrics.inc(
                        "zerocost_recordings_total",
                        outcome=headers.get("X-ZeroCost-Recording-Reason", "recorded"),
                    )
                    if response_headers is not None:
                        response_headers.update(headers)
                return response
            finally:
                if recording is not None:
                    with self._recording_lock:
                        self._recording_inflight.discard(recording[1].digest)
        except GatewayError as exc:
            outcome = exc.code
            raise
        except Exception:
            outcome = "provider_unavailable"
            raise ProviderUnavailableError() from None
        finally:
            logger.info(
                json.dumps(
                    {
                        "request_id": request_id,
                        "model": getattr(request, "model", None)
                        if getattr(request, "model", None) == self.model.public_model_id
                        else None,
                        "provider": "groq" if self.target.provider_id == "groq" else None,
                        "duration_ms": round((time.monotonic() - started) * 1000),
                        "outcome": outcome,
                    }
                )
            )

    async def _live_complete(
        self, request, owner_attested_local, request_id, stream_sink, client_identity
    ):
        """The unchanged LIVE pipeline; returns the public response alias and the result."""
        if self.registry is not None:
            if any(v.id == request.model for v in self.registry.config.virtual_models):
                result, selected = await self._virtual_complete(
                    request, owner_attested_local, request_id, stream_sink, client_identity
                )
                return selected, result
            result = await self._registry_complete(
                request,
                owner_attested_local,
                request_id,
                stream_sink=stream_sink,
                client_identity=client_identity,
            )
            return request.model, result
        if not self.model.public_model_id or request.model != self.model.public_model_id:
            raise ModelNotFoundError()
        if request.stream:
            raise InvalidRequestError()
        enforce(
            self.settings,
            self.model,
            self.target,
            request,
            owner_attested_local=owner_attested_local,
        )

        def authorize():
            enforce(
                self.settings,
                self.model,
                self.target,
                request,
                owner_attested_local=owner_attested_local,
            )

        result = await self._execute(
            request,
            request_id,
            self.target,
            self.provider,
            lambda: self.resolver(self.target.secret_reference),
            authorize,
        )
        return self.model.public_model_id, result

    # --- M07.4 exact cache (LIVE only) ---------------------------------------------

    async def _cached_complete(
        self,
        request,
        owner_attested_local,
        request_id,
        stream_sink,
        client_identity,
        principal,
        response_headers,
    ):
        """Exact cache around the unchanged LIVE pipeline.

        Hit: only after the current authorization of the alias and target; no reservation,
        credential, upstream call, retry, cooldown or routing-statistics change. Miss: the
        normal LIVE pipeline, then a store only of an eligible, COMMITTED result. Lookup
        failures other than "not found" or "expired" fail closed with no dispatch.
        """
        from zerocost_gateway.core import cache

        def emit(values):
            if response_headers is not None:
                response_headers.update(values)

        async def live():
            return await self._live_complete(
                request, owner_attested_local, request_id, stream_sink, client_identity
            )

        def decided(outcome):
            self.metrics.inc("zerocost_cache_lookups_total", outcome=outcome)

        try:
            reason = "request_ineligible" if stream_sink is not None else None
            if reason is None:
                reason = cache.cache_bypass_reason(request)  # fails closed on contract drift
            if reason is None:
                if self.store is None or principal is None:
                    raise CacheUnavailableError()
                candidates = await asyncio.to_thread(
                    self._cache_candidates, request, owner_attested_local, request_id
                )
                keyed = await asyncio.to_thread(self._cache_keys, request, principal, candidates)
                if keyed is None:
                    reason = "request_ineligible"
            if reason is None:
                started = time.monotonic()
                try:
                    hit = await asyncio.to_thread(self._cache_lookup, request, principal, keyed)
                finally:
                    self.metrics.observe(
                        "zerocost_cache_lookup_duration_seconds", time.monotonic() - started
                    )
        except CacheIntegrityError:
            decided("integrity_error")
            raise
        except CacheUnavailableError:
            decided("unavailable")
            raise
        if reason is not None:
            decided("bypass")
            alias, result = await live()
            emit({cache.CACHE_HEADER: cache.BYPASS, cache.CACHE_REASON_HEADER: reason})
            return self._response(alias, result)
        if hit is not None:
            decided("hit")  # a hit is never a provider attempt or provider success
            emit({cache.CACHE_HEADER: cache.HIT})
            return hit
        decided("miss")
        writable = await asyncio.to_thread(self._cache_writable)
        alias, result = await live()
        response = self._response(alias, result)
        outcome = await asyncio.to_thread(
            self._cache_store, request, principal, alias, result, writable
        )
        self.metrics.inc(
            "zerocost_cache_writes_total",
            outcome=outcome.get(cache.CACHE_REASON_HEADER, cache.STORED),
        )
        emit({cache.CACHE_HEADER: cache.MISS, **outcome})
        return response

    def _authorize_cached_target(self, request, target, manager, owner_attested_local):
        """The current LIVE authorization of one physical alias, without a reservation.

        Same checks as before a dispatch (zero-cost policy, pricing and billing evidence,
        alias and target authorization, capabilities, request bounds, quota policy
        configuration) except quota availability and cooldowns, which govern dispatch and
        not the reuse of an already accounted completion. No secret is resolved.
        """
        require_live_dispatch(self.settings, request.model)
        if self.registry is None:
            enforce(
                self.settings,
                self.model,
                self.target,
                request,
                owner_attested_local=owner_attested_local,
            )
        else:
            require_live_dispatch(self.settings, target.public_model_alias)
            enforce_registry(
                self.settings,
                self.registry,
                target,
                request,
                owner_attested_local=owner_attested_local,
            )
        enforce_capabilities(self.settings, self.registry, target, request, manager.estimator)
        scopes, verified = target_scopes(self.registry, target, self.settings)
        manager.policies(scopes, verified)

    def _cache_candidates(self, request, owner_attested_local, request_id):
        """Authorized ``(physical alias, target)`` pairs that may serve a hit, in order.

        Physical and legacy aliases: the alias itself. Virtual aliases: the normal routing
        selection first (eligible candidates in ranked order), then candidates excluded
        only for quota exhaustion or cooldown, in configured order. Any authorization
        failure yields no candidate: the normal LIVE path then raises its usual error.
        """
        from zerocost_gateway.core.cache import target_cacheable

        registry = self.registry
        try:
            manager = self._get_quota_manager()
            if registry is None:
                if not self.model.public_model_id or request.model != self.model.public_model_id:
                    return []
                self._authorize_cached_target(request, self.target, manager, owner_attested_local)
                return [(self.model.public_model_id, self.target)]
            virtuals = registry.config.virtual_models
            virtual = next((v for v in virtuals if v.id == request.model), None)
            if virtual is None:
                target = registry.resolve_public_model(request.model)
                self._authorize_cached_target(request, target, manager, owner_attested_local)
                return [(request.model, target)] if target_cacheable(registry, target) else []
            if not virtual.enabled:
                return []
            planner = RoutingPlanner(self.settings, registry, manager, self.routing_stats)
            decision = planner.evaluate(
                virtual, request, request_id, owner_attested_local=owner_attested_local
            )
        except GatewayError:
            return []
        ordered = [item.candidate for item in decision.ordered_candidates]
        ordered += [
            item.candidate
            for item in decision.evaluations
            if item.exclusion_reasons == ("quota_exhausted",)
        ]
        candidates = []
        for candidate in ordered:
            physical = request.model_copy(update={"model": candidate.public_alias})
            try:
                target = registry.resolve_public_model(candidate.public_alias)
                if target.id != candidate.target_id or not target_cacheable(registry, target):
                    continue
                self._authorize_cached_target(physical, target, manager, owner_attested_local)
            except GatewayError:
                continue
            candidates.append((candidate.public_alias, target))
        return candidates

    def _cache_fingerprint(self, request, principal, alias, target):
        from zerocost_gateway.core.cache import (
            CACHE_CATEGORY,
            canonical_cache_document,
            target_identity,
        )

        identity = target_identity(self.settings, self.registry, target)
        document = canonical_cache_document(request, alias, identity)
        return self.store.keys.fingerprint(principal, CACHE_CATEGORY, document)

    def _cache_keys(self, request, principal, candidates):
        """Keyed fingerprints for every candidate, or ``None`` if the request is unkeyable."""
        from zerocost_gateway.storage.errors import StorageError, StorageFormatError

        try:
            return [
                (alias, target, self._cache_fingerprint(request, principal, alias, target))
                for alias, target in candidates
            ]
        except (RecordingUnsupportedError, StorageFormatError):
            return None  # e.g. a canonical document above the fingerprint input bound
        except StorageError:
            raise CacheUnavailableError() from None

    def _cache_lookup(self, request, principal, keyed):
        from zerocost_gateway.core.cache import CACHE_CATEGORY, CACHE_FINGERPRINT
        from zerocost_gateway.storage.errors import (
            StorageEntryExpired,
            StorageEntryNotFound,
            StorageError,
            StorageFormatError,
            StorageIntegrityError,
            StorageKeyError,
            StorageUnavailableError,
        )

        for alias, _target, fingerprint in keyed:
            try:
                stored_alias, payload = self.store.get(principal, CACHE_CATEGORY, fingerprint)
            except (StorageEntryNotFound, StorageEntryExpired):
                continue  # an ordinary miss or expiry: try the next candidate, then go live
            except (StorageIntegrityError, StorageFormatError, StorageKeyError):
                raise CacheIntegrityError() from None
            except StorageUnavailableError as exc:
                if exc.reason == "database_substituted":
                    raise CacheIntegrityError() from None
                raise CacheUnavailableError() from None
            except StorageError:
                raise CacheUnavailableError() from None
            # The authenticated alias must be the authorized candidate it was keyed for.
            if (
                stored_alias != alias
                or payload.finish_reason != "stop"
                or not payload.content
                or payload.usage is not None
            ):
                raise CacheIntegrityError()
            result = CompletionResult(
                f"chatcmpl-cache-{uuid.uuid4().hex}",
                int(time.time()),
                payload.content,
                "stop",
                None,
            )
            try:
                self._post_check(request, result, None)  # the request's response contract
            except ProviderResponseError:
                raise CacheIntegrityError() from None
            response = self._response(alias, result)
            response["system_fingerprint"] = CACHE_FINGERPRINT
            return response
        return None

    def _cache_writable(self) -> bool:
        """Whether one more maximal entry fits the budget; checked before the dispatch."""
        from zerocost_gateway.core.recording import ENVELOPE_OVERHEAD_BYTES
        from zerocost_gateway.storage.errors import StorageError

        try:
            needed = self.settings.storage_max_entry_bytes + ENVELOPE_OVERHEAD_BYTES
            return self.store.available_bytes() >= needed
        except StorageError:
            raise CacheUnavailableError() from None

    def _cache_store(self, request, principal, alias, result, writable) -> dict:
        """Store an eligible, COMMITTED live result; never raises, never re-dispatches."""
        from zerocost_gateway.core.cache import (
            CACHE_CATEGORY,
            CACHE_REASON_HEADER,
            CACHE_WRITE_HEADER,
            NOT_STORED,
            STORED,
            target_cacheable,
        )
        from zerocost_gateway.core.recording import ineligibility
        from zerocost_gateway.storage.errors import (
            StorageBudgetExhausted,
            StorageConflictError,
            StoragePayloadTooLarge,
        )
        from zerocost_gateway.storage.payload import StoredCompletion

        reason = ineligibility(result)
        try:
            if reason is None:
                target = self.target if self.registry is None else None
                if self.registry is not None:
                    target = self.registry.resolve_public_model(alias)
                    if not target_cacheable(self.registry, target):
                        reason = "target_ineligible"
            if reason is None and not writable:
                reason = "storage_budget_exhausted"
            if reason is None:
                fingerprint = self._cache_fingerprint(request, principal, alias, target)
                # Text and finish reason only: no usage, provider metadata or identifiers.
                payload = StoredCompletion(content=result.content, finish_reason="stop")
                self.store.put(principal, CACHE_CATEGORY, fingerprint, alias, payload)
        except StorageConflictError:
            reason = "cache_entry_exists"  # a concurrent miss stored it first; kept as is
        except StoragePayloadTooLarge:
            reason = "payload_too_large"
        except StorageBudgetExhausted:
            reason = "storage_budget_exhausted"
        except Exception:
            reason = "storage_unavailable"
        if reason is None:
            return {CACHE_WRITE_HEADER: STORED}
        diagnostics.warning(json.dumps({"event": "cache_not_stored", "reason": reason}))
        return {CACHE_WRITE_HEADER: NOT_STORED, CACHE_REASON_HEADER: reason}

    # --- M07.3 RECORD and REPLAY ---------------------------------------------------

    def _recording_fingerprint(self, request, principal):
        from zerocost_gateway.core.recording import RECORDING_CATEGORY, canonical_request
        from zerocost_gateway.storage.errors import StorageError, StorageFormatError

        canonical = canonical_request(request)
        try:
            return self.store.keys.fingerprint(principal, RECORDING_CATEGORY, canonical)
        except StorageFormatError:
            raise RecordingUnsupportedError() from None
        except StorageError:
            raise StorageServiceUnavailableError() from None

    def _record_prepare(self, request, principal):
        """Pre-dispatch RECORD checks; returns ``(principal, fingerprint)`` or raises.

        Nothing has been reserved or dispatched when this raises.
        """
        from zerocost_gateway.core.recording import (
            ENVELOPE_OVERHEAD_BYTES,
            RECORDING_CATEGORY,
            check_recordable_request,
        )
        from zerocost_gateway.storage.errors import StorageError

        check_recordable_request(request)
        if self.store is None or principal is None or not self.settings.recording_consent:
            raise RecordingDisabledError()
        try:
            fingerprint = self._recording_fingerprint(request, principal)
        except StorageServiceUnavailableError:
            raise RecordingUnavailableError() from None
        try:
            if self.store.exists(principal, RECORDING_CATEGORY, fingerprint):
                raise RecordingExistsError()
            needed = self.settings.storage_max_entry_bytes + ENVELOPE_OVERHEAD_BYTES
            if self.store.available_bytes() < needed:
                raise RecordingBudgetExhaustedError()
        except StorageError:
            raise RecordingUnavailableError() from None
        with self._recording_lock:
            if fingerprint.digest in self._recording_inflight:
                raise RecordingInProgressError()
            self._recording_inflight.add(fingerprint.digest)
        return principal, fingerprint

    def _record_persist(self, recording, alias, result) -> dict:
        """Persist an eligible, COMMITTED live result; never raises, never re-dispatches.

        The live completion and its accounting are final here. A storage failure only
        changes the sanitized outcome headers.
        """
        from zerocost_gateway.core.recording import (
            NOT_RECORDED,
            RECORDED,
            RECORDING_CATEGORY,
            RECORDING_HEADER,
            RECORDING_REASON_HEADER,
            ineligibility,
        )
        from zerocost_gateway.storage.errors import (
            StorageBudgetExhausted,
            StorageConflictError,
            StoragePayloadTooLarge,
        )
        from zerocost_gateway.storage.payload import StoredCompletion

        principal, fingerprint = recording
        reason = ineligibility(result)
        if reason is None:
            try:
                # Data minimization: text and finish reason only. Historical usage is not
                # stored, so a replay can never report it as new usage.
                payload = StoredCompletion(content=result.content, finish_reason="stop")
                self.store.put(principal, RECORDING_CATEGORY, fingerprint, alias, payload)
            except StorageConflictError:
                reason = "recording_exists"
            except StoragePayloadTooLarge:
                reason = "payload_too_large"
            except StorageBudgetExhausted:
                reason = "storage_budget_exhausted"
            except Exception:
                reason = "storage_unavailable"
        if reason is None:
            return {RECORDING_HEADER: RECORDED}
        diagnostics.warning(json.dumps({"event": "recording_not_persisted", "reason": reason}))
        return {RECORDING_HEADER: NOT_RECORDED, RECORDING_REASON_HEADER: reason}

    async def _replay_complete(self, request, principal):
        """REPLAY with its observed outcome (M08.1); see ``_replay_serve``."""
        try:
            response = await self._replay_serve(request, principal)
        except GatewayError as exc:
            self.metrics.inc(
                "zerocost_replay_lookups_total", outcome=REPLAY_OUTCOMES.get(exc.code, "other")
            )
            raise
        self.metrics.inc("zerocost_replay_lookups_total", outcome="hit")
        return response

    async def _replay_serve(self, request, principal):
        """Serve an exact protected recording: no provider, credential, quota or routing."""
        from zerocost_gateway.core.recording import (
            RECORDING_CATEGORY,
            REPLAY_FINGERPRINT,
            check_recordable_request,
        )
        from zerocost_gateway.storage.errors import (
            StorageEntryExpired,
            StorageEntryNotFound,
            StorageError,
            StorageFormatError,
            StorageIntegrityError,
        )

        check_recordable_request(request)
        authorized = self.settings.replay_aliases
        if is_reserved_mock_alias(request.model) or request.model not in authorized:
            raise ModelNotFoundError()
        enforce_request_limits(self.settings, request)
        if self.store is None or principal is None:
            raise StorageServiceUnavailableError()
        fingerprint = self._recording_fingerprint(request, principal)
        started = time.monotonic()
        try:
            alias, payload = await asyncio.to_thread(
                self.store.get, principal, RECORDING_CATEGORY, fingerprint
            )
        except StorageEntryNotFound:
            raise ReplayNotFoundError() from None
        except StorageEntryExpired:
            raise ReplayExpiredError() from None
        except (StorageIntegrityError, StorageFormatError):
            raise RecordingIntegrityError() from None
        except StorageError:
            raise StorageServiceUnavailableError() from None
        finally:
            self.metrics.observe(
                "zerocost_replay_lookup_duration_seconds", time.monotonic() - started
            )
        # A stored alias is data, never authorization: it must be authorized here too.
        if is_reserved_mock_alias(alias) or alias not in authorized:
            raise ReplayAliasUnauthorizedError()
        if payload.finish_reason != "stop" or not payload.content:
            raise RecordingIntegrityError()
        result = CompletionResult(
            f"chatcmpl-replay-{uuid.uuid4().hex}", int(time.time()), payload.content, "stop", None
        )
        try:
            self._post_check(request, result, None)  # the request's response contract
        except ProviderResponseError:
            raise RecordingIntegrityError() from None
        response = self._response(alias, result)
        response["system_fingerprint"] = REPLAY_FINGERPRINT
        return response

    async def _registry_complete(
        self,
        request,
        owner_attested_local,
        request_id,
        attempt=None,
        deadline_at=None,
        logical_request_id=None,
        stream_sink=None,
        client_identity=None,
    ):
        from zerocost_gateway.providers.factory import create_provider

        require_live_dispatch(self.settings, request.model)
        registry = self.registry
        target = registry.resolve_public_model(request.model)
        require_live_dispatch(self.settings, target.public_model_alias)
        if attempt is None:
            attempt = ExecutionAttempt(uuid.uuid4().hex, request_id, target.id)
        elif not (
            logical_request_id
            and attempt.parent_request_id == logical_request_id
            and attempt.attempt_id == request_id
            and attempt.target_id == target.id
        ):
            raise InvalidReservationError()
        enforce_registry(
            self.settings, registry, target, request, owner_attested_local=owner_attested_local
        )
        model = registry.get_model(target.model_id)
        route = RoutingTarget(
            target.provider_id,
            target.public_model_alias,
            target.account_id,
            target.project_id,
            target.credential_id,
            target.quota_scope_ids,
            registry.get_credential(target.credential_id).secret_reference,
        )
        provider = self.provider
        if request.stream:
            if stream_sink is None:
                raise UnsupportedCapabilityError()
            from zerocost_gateway.providers.streaming import StreamingProvider

            if target.provider_id not in {"groq", "gemini", "openrouter"}:
                raise UnsupportedCapabilityError()
            provider = StreamingProvider(
                target.provider_id,
                model.external_model_id,
                self.settings.provider_timeout_seconds,
                target.openrouter_provider,
                stream_sink,
                self.stream_transport,
                self.settings.max_tool_calls,
                self.settings.max_tool_arguments_bytes,
                all(
                    c.multiple_tool_calls is True
                    for c in (model.upstream_capabilities, model.gateway_capabilities)
                )
                and request.parallel_tool_calls is not False,
                reasoning_exclude=model.openrouter_reasoning == "exclude",
            )
        elif self.provider_factory is not None:
            provider = self.provider_factory(target, model)
        if provider is None:
            provider = create_provider(target, model, self.settings.provider_timeout_seconds)

        native_provider = None
        if (
            target.provider_id == "gemini"
            and not request.stream
            and model.gemini_signature_policy is not None
        ):
            from zerocost_gateway.providers.gemini_native import GeminiNativeProvider
            from zerocost_gateway.providers.http_adapter import HTTPProvider

            if type(provider) is not HTTPProvider or provider.provider_id != "gemini":
                raise UnsupportedCapabilityError()
            manager = await asyncio.to_thread(self._get_quota_manager)
            enforce_capabilities(self.settings, registry, target, request, manager.estimator)
            scopes, _ = target_scopes(registry, target, self.settings)
            target_binding = binding_for(self.settings, registry, target, scopes, "", "")
            provider = GeminiNativeProvider(
                model.external_model_id,
                self.settings.provider_timeout_seconds,
                provider.transport,
                self.continuations,
                client_identity,
                (target.id, target_binding.target_fingerprint),
                model.gemini_signature_policy,
                model.upstream_capabilities.multiple_tool_calls is True
                and model.gateway_capabilities.multiple_tool_calls is True
                and request.parallel_tool_calls is not False,
                self.settings.max_request_bytes,
            )
            provider.prepare(request)
            native_provider = provider

        def authorize():
            enforce_registry(
                self.settings,
                registry,
                target,
                request,
                owner_attested_local=owner_attested_local,
            )

        try:
            return await self._execute(
                request,
                request_id,
                target,
                provider,
                lambda: (
                    CredentialManager(registry, self.resolver).resolve(target).get_secret_value()
                ),
                authorize,
                route=route,
                attempt=attempt,
                deadline_at=deadline_at,
            )
        finally:
            if native_provider is not None:
                native_provider.release_slot()

    async def _virtual_complete(
        self, request, owner_attested_local, request_id, stream_sink=None, client_identity=None
    ):
        # Tool histories can contain provider-specific opaque state; pin to a physical alias.
        if any(m.role == "tool" or m.tool_calls for m in request.messages):
            raise UnsupportedCapabilityError()
        virtual = self.registry.get_virtual_model(request.model)
        if not virtual.enabled:
            raise ModelNotFoundError()
        profile = self.registry.get_routing_profile(virtual.routing_profile_id)
        deadline_at = self._clock() + profile.deadline_seconds
        try:
            async with asyncio.timeout(profile.deadline_seconds):
                manager = await asyncio.to_thread(self._get_quota_manager)
                planner = RoutingPlanner(self.settings, self.registry, manager, self.routing_stats)
                decision = await asyncio.to_thread(
                    planner.evaluate,
                    virtual,
                    request,
                    request_id,
                    owner_attested_local=owner_attested_local,
                )
                if not decision.ordered_candidates:
                    self._raise_no_candidates(decision)
                attempts = 0
                last_error = None
                blocked = []
                for evaluation in decision.ordered_candidates:
                    if self._clock() >= deadline_at:
                        raise RoutingBudgetError()
                    candidate = evaluation.candidate
                    if blocked and not all(
                        self._independent(profile, failed, candidate) for failed in blocked
                    ):
                        continue
                    if attempts >= profile.max_provider_attempts:
                        raise RoutingBudgetError()
                    attempt = ExecutionAttempt(uuid.uuid4().hex, request_id, candidate.target_id)
                    if attempts:  # an earlier attempt was dispatched and failed
                        self.metrics.inc("zerocost_routing_fallback_attempts_total")
                    physical = request.model_copy(update={"model": candidate.public_alias})
                    try:
                        result = await self._registry_complete(
                            physical,
                            owner_attested_local,
                            attempt.attempt_id,
                            attempt,
                            deadline_at,
                            logical_request_id=request_id,
                            stream_sink=stream_sink,
                            client_identity=client_identity,
                        )
                        return result, candidate.public_alias
                    except (
                        LocalQuotaExhausted,
                        ZeroCostPolicyError,
                        QuotaConfigurationError,
                    ) as exc:
                        if attempt.dispatched:
                            raise
                        last_error = exc
                        continue
                    except ProviderRateLimitError as exc:
                        if not attempt.dispatched:
                            raise
                        attempts += 1
                        last_error = exc
                        if not profile.allow_rate_limit_fallback:
                            raise
                        blocked.append(candidate)
                if last_error is not None:
                    raise last_error
                raise RoutingUnavailableError()
        except TimeoutError:
            raise RoutingBudgetError() from None

    @staticmethod
    def _independent(profile, first, second):
        pair = frozenset((first.target_id, second.target_id))
        return bool(
            first.provider_id != second.provider_id
            and first.account_id != second.account_id
            and not set(first.quota_scope_ids).intersection(second.quota_scope_ids)
            and any(frozenset(item) == pair for item in profile.independent_target_pairs)
        )

    @staticmethod
    def _raise_no_candidates(decision):
        reasons = {reason for item in decision.evaluations for reason in item.exclusion_reasons}
        if "quota_exhausted" in reasons and not reasons.intersection(
            {"quota_configuration", "unsupported_capability"}
        ):
            raise LocalQuotaExhausted()
        if "quota_configuration" in reasons:
            raise QuotaConfigurationError()
        if "unsupported_capability" in reasons:
            raise UnsupportedCapabilityError()
        if "security_policy" in reasons:
            raise NoAuthorizedTargetError()
        raise RoutingUnavailableError()

    async def _execute(
        self,
        request,
        request_id,
        target,
        provider,
        resolve,
        authorize,
        *,
        route=None,
        attempt=None,
        deadline_at=None,
    ):
        # The routed public alias: RoutingTarget.model_id (legacy) or the registry route.
        require_live_dispatch(self.settings, request.model)
        require_live_dispatch(self.settings, (route or target).model_id)
        manager = await asyncio.to_thread(self._get_quota_manager)
        scopes, verified = target_scopes(self.registry, target, self.settings)
        enforce_adapter(
            self.settings,
            self.registry,
            target,
            provider,
            allow_injected=self.provider is not None or self.provider_factory is not None,
        )
        enforce_capabilities(self.settings, self.registry, target, request, manager.estimator)
        attempt_id = attempt.attempt_id if attempt is not None else uuid.uuid4().hex
        logical_id = attempt.parent_request_id if attempt is not None else request_id
        binding = binding_for(self.settings, self.registry, target, scopes, logical_id, attempt_id)
        request_digest = request_fingerprint(request)
        if self.audit is not None:
            # M08.2: deliver pending audit events at a safe boundary (no quota transaction
            # and no provider call of this request in progress); throttled, never raises.
            await asyncio.to_thread(self.audit.drain_if_due)
        reservation, limits = await self._quota(
            "reserve", manager.reserve, scopes, verified, request, attempt_id, binding=binding
        )
        if attempt is not None:
            attempt.reservation_id = reservation
        try:
            with manager.repository.execution_lock(reservation):
                return await self._execute_reserved_logged(
                    manager,
                    scopes,
                    verified,
                    reservation,
                    limits,
                    request,
                    target,
                    provider,
                    resolve,
                    authorize,
                    route,
                    attempt,
                    deadline_at,
                    binding,
                    request_digest,
                )
        except OSError:
            from zerocost_gateway.domain.errors import QuotaPersistenceError

            try:
                await self._quota("release", manager.repository.release, reservation)
            except GatewayError:
                pass
            raise QuotaPersistenceError() from None

    async def _quota(self, kind, operation, *args, **kwargs):
        """Run one quota-ledger operation in a thread and observe its reported result.

        Only what the ledger reports is counted: a raised error records no transition.
        The operation, its arguments and its errors are unchanged.
        """
        try:
            result = await asyncio.to_thread(operation, *args, **kwargs)
        except LocalQuotaExhausted:
            if kind in {"reserve", "cooldown"}:
                reason = "cooldown" if kind == "cooldown" else "quota_exhausted"
                self.metrics.inc("zerocost_quota_refusals_total", reason=reason)
            raise
        except AuditBackpressureError:
            self.metrics.inc("zerocost_audit_backpressure_refusals_total")
            raise
        self.metrics.quota_event(kind, result)
        return result

    @staticmethod
    def _attempt_outcome(exc):
        if isinstance(exc, asyncio.CancelledError):
            return "cancelled"
        if isinstance(exc, ProviderRateLimitError):
            return "rate_limited"
        if isinstance(exc, (ProviderTimeoutError, TimeoutError)):
            return "timeout"
        if isinstance(exc, ProviderResponseError):
            return "invalid_response"
        if isinstance(exc, ProviderAuthenticationError):
            return "authentication_error"
        return "error"

    def _get_quota_manager(self):
        with self._quota_init_lock:
            if self._quota_manager is None:
                self._quota_manager = manager_for(self.settings, self.registry)
            return self._quota_manager

    async def _execute_reserved_logged(self, manager, scopes, verified, reservation, *args):
        target, streaming = args[2], bool(getattr(args[1], "stream", False))

        def log(event, accounting, reason, upstream_status=None, detail=None, **extra):
            diagnostics.warning(
                json.dumps(
                    {
                        "event": event,
                        "provider": target.provider_id,
                        "target_id": getattr(target, "id", None),
                        "reservation_id": reservation,
                        "reason": reason,
                        "upstream_status": upstream_status,
                        "detail": detail,
                        "accounting": accounting,
                        **extra,
                    },
                    sort_keys=True,
                )
            )

        try:
            return await self._execute_reserved(manager, scopes, verified, reservation, *args)
        except ProviderResponseError as exc:
            committed = exc.reason.startswith("post_check_")
            log(
                "provider_response_rejected",
                "committed" if committed else "unknown",
                exc.reason,
                exc.upstream_status,
                exc.detail,
            )
            raise
        except asyncio.CancelledError:
            if streaming:
                log("provider_stream_failed", "unknown", "client_cancelled")
            raise
        except GatewayError as exc:
            diagnostic = getattr(exc, "diagnostic", None)
            if streaming and isinstance(diagnostic, dict):
                log(
                    "provider_stream_failed",
                    "unknown",
                    diagnostic.get("reason"),
                    diagnostic.get("upstream_status"),
                    diagnostic.get("detail"),
                    code=exc.code,
                    events=diagnostic.get("events"),
                    content_delivered=diagnostic.get("content_delivered"),
                )
            raise

    async def _execute_reserved(
        self,
        manager,
        scopes,
        verified,
        reservation,
        limits,
        request,
        target,
        provider,
        resolve,
        authorize,
        route,
        attempt,
        deadline_at,
        binding,
        request_digest,
    ):
        def recheck():
            if request_fingerprint(request) != request_digest:
                raise InvalidReservationError()
            authorize()
            from zerocost_gateway.providers.gemini_native import GeminiNativeProvider

            if isinstance(provider, GeminiNativeProvider):
                provider.recheck(request)
            enforce_adapter(
                self.settings,
                self.registry,
                target,
                provider,
                allow_injected=self.provider is not None or self.provider_factory is not None,
            )
            enforce_capabilities(self.settings, self.registry, target, request, manager.estimator)
            current_scopes, current_verified = target_scopes(self.registry, target, self.settings)
            current = binding_for(
                self.settings,
                self.registry,
                target,
                current_scopes,
                binding.logical_request_id,
                binding.attempt_id,
            )
            if current != binding:
                raise InvalidReservationError()
            current_limits = manager.policies(current_scopes, current_verified)
            return current_limits, manager.demand(current_limits, request)

        try:
            recheck()
            await self._quota("cooldown", manager.repository.check_cooldowns, scopes)
            credential = resolve()
            current_limits, demand = recheck()
            # H04.1: an adapter that transforms requests builds and authorizes the exact
            # outbound request now, while the reservation is still RESERVED. Its preflight
            # has no transport, so a refusal here proves that no provider request was
            # attempted, and the reservation is released below (RESERVED -> RELEASED).
            outbound = None
            if isinstance(provider, LiteLLMProvider):
                outbound = await provider.authorize_outbound(request, route or target, credential)
            if deadline_at is not None and self._clock() >= deadline_at:
                raise RoutingBudgetError()
            await self._quota(
                "dispatch",
                manager.repository.dispatch,
                reservation,
                binding.target_id,
                binding=binding,
                limits=current_limits,
                demand=demand,
            )
            if attempt is not None:
                attempt.dispatched = True
        except BaseException:
            try:
                await self._quota("release", manager.repository.release, reservation)
            except GatewayError:
                pass
            raise
        try:
            # A database lock wait can outlast an attestation; recheck after it.
            recheck()
        except BaseException:
            await self._quota(
                "finish",
                manager.repository.finish,
                reservation,
                limits,
                None,
                unknown=True,
                inflight=False,
                binding=binding,
            )
            raise
        if deadline_at is not None and self._clock() >= deadline_at:
            await self._quota(
                "finish",
                manager.repository.finish,
                reservation,
                limits,
                None,
                unknown=True,
                inflight=False,
                binding=binding,
            )
            raise RoutingBudgetError()
        started = time.monotonic()
        try:
            if outbound is not None:
                result = await provider.complete(
                    request, route or target, credential, authorized=outbound
                )
            else:
                result = await provider.complete(request, route or target, credential)
        except BaseException as exc:
            self.metrics.provider_attempt(
                target.provider_id, self._attempt_outcome(exc), time.monotonic() - started
            )
            if attempt is not None and isinstance(exc, GatewayError):
                self.routing_stats.observe(attempt.target_id, False, time.monotonic() - started)
                attempt.outcome = exc.code
            completed = isinstance(
                exc, (ProviderAuthenticationError, ProviderRateLimitError, ProviderResponseError)
            )
            retry_after = (
                max(exc.retry_after or 0, exc.cooldown_seconds or 0)
                if isinstance(exc, ProviderRateLimitError)
                else None
            )
            await self._quota(
                "finish",
                manager.repository.finish,
                reservation,
                limits,
                None,
                unknown=True,
                inflight=not completed,
                retry_after=retry_after,
                target_id=binding.target_id,
                binding=binding,
            )
            raise
        self.metrics.provider_attempt(target.provider_id, "success", time.monotonic() - started)
        if attempt is not None:
            self.routing_stats.observe(attempt.target_id, True, time.monotonic() - started)
            attempt.outcome = "success"
        accounting = await self._quota(
            "finish",
            manager.repository.finish,
            reservation,
            limits,
            result.usage,
            retry_after=result.cooldown_seconds,
            target_id=binding.target_id,
            binding=binding,
        )
        # The ledger's own final state (M07.3 records only COMMITTED results).
        result = dataclasses.replace(result, accounting=accounting)
        if accounting == "COMMITTED" and result.usage is not None:
            self.metrics.confirmed_usage(target.provider_id, result.usage)
        # Validate completed tool calls only after actual usage has been reconciled.
        self._post_check(request, result, target)
        from zerocost_gateway.providers.gemini_native import GeminiNativeProvider

        if isinstance(provider, GeminiNativeProvider):
            if request_fingerprint(request) != request_digest:
                raise InvalidReservationError()
            provider.commit(request)
        return result

    def _post_check(self, request, result, target):
        """Request-bound checks on a completed result; shared by live and the offline mock."""
        if result.tool_calls:
            names = {tool.function.name for tool in request.tools or []}
            if (
                request.tool_choice == "none"
                or len(result.tool_calls) > self.settings.max_tool_calls
                or any(
                    call.function.name not in names
                    or len(call.function.arguments.encode())
                    > self.settings.max_tool_arguments_bytes
                    for call in result.tool_calls
                )
            ):
                raise ProviderResponseError("post_check_tool_calls")
            if isinstance(request.tool_choice, NamedToolChoice) and any(
                call.function.name != request.tool_choice.function.name
                for call in result.tool_calls
            ):
                raise ProviderResponseError("post_check_tool_calls")
            if len(result.tool_calls) > 1:
                # H02: an explicit ``parallel_tool_calls: false`` is enforced here on every
                # path, whether or not the provider received the field (usage is kept).
                if self.registry is None or request.parallel_tool_calls is False:
                    raise ProviderResponseError("post_check_tool_calls")
                model = self.registry.get_model(target.model_id)
                if not all(
                    c.multiple_tool_calls is True
                    for c in (model.upstream_capabilities, model.gateway_capabilities)
                ):
                    raise ProviderResponseError("post_check_tool_calls")
        elif request.tool_choice == "required" or isinstance(request.tool_choice, NamedToolChoice):
            raise ProviderResponseError("post_check_tool_calls")
        if request.response_format and request.response_format.type in {
            "json_object",
            "json_schema",
        }:
            try:

                def reject_constant(_):
                    raise ValueError

                value = json.loads(result.content, parse_constant=reject_constant)
                if not isinstance(value, dict):
                    raise ValueError
                if request.response_format.type == "json_schema":
                    schema = request.response_format.json_schema.schema_definition
                    Draft202012Validator(schema).validate(value)
            except (TypeError, ValueError, RecursionError, JSONSchemaValidationError):
                raise ProviderResponseError("post_check_json_output") from None

    def _mock_complete(self, request):
        from zerocost_gateway.core.mock import MOCK_SCENARIOS, SYNTHETIC_FINGERPRINT, MockEngine

        if request.model not in MOCK_SCENARIOS:
            if self._is_live_alias(request.model):
                # A configured live alias is never served, and never dispatched, offline.
                raise ZeroCostPolicyError("dispatch_denied")
            raise ModelNotFoundError()
        try:
            result = MockEngine(self.settings).complete(request)
        except GatewayError:
            # A synthetic scenario error: never a provider attempt or provider failure.
            self.metrics.inc("zerocost_mock_completions_total", outcome="scenario_error")
            raise
        self._post_check(request, result, None)
        self.metrics.inc("zerocost_mock_completions_total", outcome="success")
        response = self._response(request.model, result)
        response["system_fingerprint"] = SYNTHETIC_FINGERPRINT
        return response

    def _is_live_alias(self, alias):
        if self.registry is not None and (
            alias in self.registry.list_public_models()
            or any(v.id == alias for v in self.registry.config.virtual_models)
        ):
            return True
        return bool(self.model.public_model_id) and alias == self.model.public_model_id

    @staticmethod
    def _response(alias, result):
        usage = (
            None
            if result.usage is None
            else {
                "prompt_tokens": result.usage.prompt_tokens,
                "completion_tokens": result.usage.completion_tokens,
                "total_tokens": result.usage.total_tokens,
            }
        )
        message = {"role": "assistant", "content": result.content}
        if result.tool_calls:
            message["tool_calls"] = [call.model_dump() for call in result.tool_calls]
        return {
            "id": result.id,
            "object": "chat.completion",
            "created": result.created,
            "model": alias,
            "choices": [
                {
                    "index": 0,
                    "message": message,
                    "finish_reason": result.finish_reason,
                }
            ],
            "usage": usage,
        }


def build_service(settings: Settings) -> CompletionService:
    service = _build_service(settings)
    if service.audit is not None:
        # M08.2: open (or create) the audit database now, so an unsafe path, a foreign
        # database or an unsupported schema fails at startup; then deliver pending events.
        service.audit.startup()
    return service


def _build_service(settings: Settings) -> CompletionService:
    validate_mode_configuration(settings)
    # M07.2: fail closed on an enabled but misconfigured protected store. Nothing is
    # created and nothing is wired into requests; disabled storage is a no-op.
    from zerocost_gateway.storage.config import validate_storage_settings

    validate_storage_settings(settings)
    store = None
    if settings.execution_mode in {"record", "replay"} or settings.cache_enabled:
        # M07.3/M07.4: open (or create) the protected store now, so a missing, wrong or
        # unsafe key, path or database fails at startup. LIVE opens it only for the
        # opt-in exact cache (validated above as LIVE-only).
        from zerocost_gateway.storage.config import open_protected_store

        store = open_protected_store(settings)
    if settings.execution_mode in {"mock", "replay"}:
        # Offline modes load no registry, quota database, provider adapter or credential.
        return CompletionService(settings, None, store=store)
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

    if settings.registry_file:
        registry = load_config(settings.registry_file)
        if any(limit.enabled for limit in registry.config.quota_limits):
            manager_for(settings, registry)
        return CompletionService(settings, None, registry=registry, store=store)
    if settings.quota_policy_file:
        manager_for(settings, None)
    return CompletionService(
        settings,
        LiteLLMProvider(settings.provider_model, settings.provider_timeout_seconds),
        store=store,
    )
