"""Safe error types; messages never contain upstream exception data."""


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


class ProviderResponseError(GatewayError):
    status, code, message = 502, "provider_response", "Provider returned an invalid response."
    error_type = "provider_error"


class QuotaConfigurationError(GatewayError):
    status, code, message = (
        503,
        "quota_configuration",
        "Quota configuration is unavailable or invalid.",
    )
    error_type = "server_error"


class QuotaPersistenceError(GatewayError):
    status, code, message = 503, "quota_persistence", "Quota accounting is unavailable."
    error_type = "server_error"


class InvalidReservationError(GatewayError):
    status, code, message = 503, "invalid_reservation", "Dispatch authorization is unavailable."
    error_type = "server_error"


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
