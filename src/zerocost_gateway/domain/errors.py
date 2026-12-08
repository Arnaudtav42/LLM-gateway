"""Safe error types; messages never contain upstream exception data."""

import re


class GatewayError(Exception):
    status = 400
    code = "invalid_request"
    message = "Invalid request."
    error_type = "invalid_request_error"


class AuthenticationError(GatewayError):
    status, code, message = 401, "authentication_error", "Invalid gateway authentication."
    error_type = "authentication_error"


class InvalidRequestError(GatewayError):
    status, code, message = 400, "invalid_request", "Invalid or unsupported request parameters."


class ModelNotFoundError(GatewayError):
    status, code, message = 404, "model_not_found", "The requested model is unavailable."


class ZeroCostPolicyError(GatewayError):
    status, code, message = 403, "zero_cost_policy", "Live execution is not authorized by policy."
    error_type = "permission_error"

    def __init__(self, reason: str = "target_unauthorized"):
        super().__init__()
        allowed = {
            "target_unauthorized",
            "credential_unavailable",
            "billing_unknown",
            "billing_evidence_expired",
            "model_not_approved",
            "unsafe_request_bounds",
            "dispatch_denied",
            "outbound_destination_denied",
            # H04.1: the exact outbound request was refused before durable dispatch.
            "outbound_request_denied",
        }
        self.reason = reason if reason in allowed else "dispatch_denied"


class ProviderAuthenticationError(GatewayError):
    status, code, message = 502, "provider_authentication", "Provider authentication failed."
    error_type = "provider_error"


class ProviderRateLimitError(GatewayError):
    status, code, message = 429, "provider_rate_limit", "Provider rate limit reached."
    error_type = "provider_error"

    def __init__(self, retry_after: int | None = None, cooldown_seconds: int | None = None):
        super().__init__()
        self.retry_after = retry_after
        self.cooldown_seconds = cooldown_seconds


class ProviderTimeoutError(GatewayError):
    status, code, message = 504, "provider_timeout", "Provider request timed out."
    error_type = "provider_error"


class ProviderUnavailableError(GatewayError):
    status, code, message = 503, "provider_unavailable", "Provider is unavailable."
    error_type = "provider_error"


_SAFE_DETAIL = re.compile(r"[a-z][a-z0-9_,]{0,95}")


class ProviderResponseError(GatewayError):
    """Public response stays generic; ``reason``/``upstream_status``/``detail`` are local only.

    ``reason`` is one of ``REASONS``; ``detail`` is a short lowercase identifier list chosen
    by the gateway (for example rejected metadata field names from a fixed allowlist), never
    a body, prompt, tool argument, reasoning text, header or secret.
    """

    status, code, message = 502, "provider_response", "Provider returned an invalid response."
    error_type = "provider_error"
    REASONS = frozenset(
        {
            "unspecified",
            "upstream_http_rejection",
            "malformed_json",
            "unsupported_response_schema",
            "tool_calls_with_provider_metadata",
            "invalid_tool_call",
            "duplicate_tool_call_id",
            "too_many_tool_calls",
            "unexpected_parallel_tool_calls",
            "unsupported_finish_reason",
            "finish_reason_mismatch",
            "missing_content",
            "invalid_content",
            "invalid_role",
            "legacy_function_call",
            "invalid_identity",
            "invalid_usage",
            "unexpected_tool_calls",
            "post_check_tool_calls",
            "post_check_json_output",
            "post_check_continuation",
            "response_too_large",
            "unsupported_content_encoding",
        }
    )

    def __init__(self, reason="unspecified", upstream_status=None, detail=None):
        self.reason = reason if reason in self.REASONS else "unspecified"
        self.upstream_status = (
            upstream_status
            if type(upstream_status) is int and 100 <= upstream_status <= 599
            else None
        )
        self.detail = detail if isinstance(detail, str) and _SAFE_DETAIL.fullmatch(detail) else None
        super().__init__(self.reason)


class QuotaConfigurationError(GatewayError):
    """The HTTP response stays generic; ``reason`` and ``subject`` are local diagnostics only.

    ``reason`` is one of ``REASONS``. ``subject`` is a validated configuration identifier
    (limit or scope ID), never a secret, value, capacity or evidence reference.
    """

    status, code, message = (
        503,
        "quota_configuration",
        "Quota configuration is unavailable or invalid.",
    )
    error_type = "server_error"
    REASONS = frozenset(
        {
            "invalid",
            "active_limit_modified",
            "active_scope_modified",
            "incomplete_pin",
            "no_limits",
            "duplicate_limit",
            "policy_file_invalid",
            "scope_not_verified",
            "limit_disabled",
            "scope_without_limits",
            "required_metrics_missing",
            "limit_evidence_not_current",
            "token_estimates_not_allowed",
            "demand_invalid",
            # M06.2 renewable evidence and v4 pin migration.
            "limit_evidence_regressed",
            "limit_evidence_not_reverified",
            "legacy_pin_mismatch",
            "unsupported_pin_format",
        }
    )

    def __init__(self, reason: str = "invalid", subject: str | None = None):
        self.reason = reason if reason in self.REASONS else "invalid"
        self.subject = (
            subject
            if isinstance(subject, str)
            and 0 < len(subject) <= 128
            and subject.replace("-", "").replace("_", "").replace(".", "").isalnum()
            and subject.isascii()
            else None
        )
        super().__init__(f"{self.reason}: {self.subject}" if self.subject else self.reason)


class QuotaPersistenceError(GatewayError):
    status, code, message = 503, "quota_persistence", "Quota accounting is unavailable."
    error_type = "server_error"


class InvalidReservationError(GatewayError):
    status, code, message = 503, "invalid_reservation", "Dispatch authorization is unavailable."
    error_type = "server_error"


class QuotaRecoveryRefused(GatewayError):
    """M08.3 local operator recovery refused; never exposed over HTTP.

    ``reason`` is one of ``REASONS``: a fixed, sanitized code naming why the selected
    reservation is not eligible right now. Nothing was changed.
    """

    status, code, message = 409, "quota_recovery_refused", "Quota recovery was refused."
    REASONS = frozenset(
        {
            "unspecified",
            "invalid_reservation_id",
            "not_found",
            "not_unknown",
            "no_concurrent_slot",
            "in_progress",
            "gateway_active",
            "not_confirmed",
            "ledger_missing",
            "ledger_schema_unsupported",
        }
    )

    def __init__(self, reason: str = "unspecified"):
        self.reason = reason if reason in self.REASONS else "unspecified"
        super().__init__(self.reason)


class LocalQuotaExhausted(GatewayError):
    status, code, message = 429, "local_quota_exhausted", "Configured quota capacity exhausted"
    error_type = "rate_limit_error"

    def __init__(self, retry_after: int | None = None):
        super().__init__()
        self.retry_after = retry_after


class UnsupportedCapabilityError(GatewayError):
    status, code, message = (
        400,
        "unsupported_capability",
        "No configured target supports the request.",
    )


class ContinuationError(GatewayError):
    status, code, message = (
        400,
        "continuation_unavailable",
        "Gemini continuation state is missing, expired, or incompatible.",
    )


class NoAuthorizedTargetError(GatewayError):
    status, code, message = (
        403,
        "no_authorized_target",
        "No authorized execution target is available.",
    )
    error_type = "permission_error"


class RoutingUnavailableError(GatewayError):
    status, code, message = 503, "routing_unavailable", "No eligible execution target is available."
    error_type = "server_error"


class RoutingBudgetError(GatewayError):
    status, code, message = 504, "routing_budget_exhausted", "Routing execution budget exhausted."
    error_type = "server_error"


# --- M07.3 RECORD and REPLAY ---------------------------------------------------------
# Stable sanitized errors. None reveals whether another principal holds a recording:
# every lookup is filtered by the caller's own principal first.


class RecordingDisabledError(GatewayError):
    """RECORD without protected storage or operator consent (normally refused at startup)."""

    status, code, message = 503, "recording_disabled", "Recording is not enabled."
    error_type = "server_error"


class RecordingUnsupportedError(GatewayError):
    """The request is outside the recordable scope (tools, streaming, ...): not dispatched."""

    status, code, message = (
        400,
        "recording_unsupported",
        "This request cannot be recorded or replayed.",
    )


class RecordingExistsError(GatewayError):
    """An unexpired recording already exists for this exact request: not dispatched."""

    status, code, message = 409, "recording_exists", "A recording already exists for this request."


class RecordingInProgressError(GatewayError):
    """The same request is being recorded by this gateway process: not dispatched."""

    status, code, message = (
        409,
        "recording_in_progress",
        "The same request is already being recorded.",
    )


class RecordingUnavailableError(GatewayError):
    """Protected storage failed its pre-dispatch check: nothing was dispatched."""

    status, code, message = 503, "recording_unavailable", "Recording storage is unavailable."
    error_type = "server_error"


class RecordingBudgetExhaustedError(GatewayError):
    """The storage budget cannot hold another recording: nothing was dispatched."""

    status, code, message = (
        507,
        "storage_budget_exhausted",
        "Protected storage budget exhausted.",
    )
    error_type = "server_error"


class ReplayNotFoundError(GatewayError):
    """No recording for this principal and exact request (or another principal's)."""

    status, code, message = 404, "replay_not_found", "No recording matches this request."


class ReplayExpiredError(GatewayError):
    status, code, message = 404, "replay_expired", "The matching recording has expired."


class ReplayAliasUnauthorizedError(GatewayError):
    """The recording's response alias is not authorized for offline replay."""

    status, code, message = (
        403,
        "replay_alias_unauthorized",
        "The recorded response alias is not authorized for replay.",
    )
    error_type = "permission_error"


class RecordingIntegrityError(GatewayError):
    """A recording failed authentication, format or response-contract validation."""

    status, code, message = (
        500,
        "recording_integrity",
        "The stored recording failed integrity verification.",
    )
    error_type = "server_error"


class StorageServiceUnavailableError(GatewayError):
    status, code, message = 503, "storage_unavailable", "Protected storage is unavailable."
    error_type = "server_error"


# --- M07.4 exact cache -----------------------------------------------------------------
# Raised before any dispatch: a cache failure never triggers a hidden upstream call.


class CacheUnavailableError(GatewayError):
    """The cache could not be consulted safely (storage or identity contract): not dispatched."""

    status, code, message = 503, "cache_unavailable", "The completion cache is unavailable."
    error_type = "server_error"


class CacheIntegrityError(GatewayError):
    """A cache entry failed authentication, binding, format or response validation."""

    status, code, message = (
        500,
        "cache_integrity",
        "A cached completion failed integrity verification.",
    )
    error_type = "server_error"


# --- M08.2 durable quota audit history ---------------------------------------------------
# Audit failures never trigger a provider retry, a fallback, a quota reset or fabricated
# accounting. ``reason`` is a local diagnostic from a fixed allowlist.


class AuditError(GatewayError):
    status, code, message = 503, "audit_unavailable", "Audit history is unavailable."
    error_type = "server_error"
    REASONS = frozenset(
        {
            "unspecified",
            "configuration",
            "active_on_ledger",
            "not_active",
            "ledger_missing",
            "ledger_unavailable",
            "unsafe_path",
            "unsafe_permissions",
            "path_collision",
            "platform",
            "foreign_database",
            "unsupported_schema",
            "database_missing",
            "destination_busy",
            "destination_unavailable",
            "destination_full",
            "integrity_check",
            "deactivation_pending_events",
            "deactivation_open_reservations",
            "deactivation_unknown_reservations",
        }
    )

    def __init__(self, reason: str = "unspecified"):
        self.reason = reason if reason in self.REASONS else "unspecified"
        super().__init__(self.reason)


class AuditBackpressureError(AuditError):
    """New live work refused before reservation: the audit outbox has no room for it."""

    code, message = (
        "audit_backpressure",
        "Audit history capacity is exhausted; the operator must deliver pending audit events.",
    )


class AuditIntegrityError(AuditError):
    """A delivered event id already exists in the audit database with different content."""

    status, code, message = 500, "audit_integrity", "Audit history failed integrity verification."
