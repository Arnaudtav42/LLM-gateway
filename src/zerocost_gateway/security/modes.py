"""Execution-mode policy (M07.1): trusted operator configuration only, fail closed.

The mode comes from ``Settings.execution_mode`` (``ZEROCOST_EXECUTION_MODE``). No request
header, body field, tool argument or alias can select or change it.

- ``mock``   (default): deterministic synthetic responses; never reaches the live path.
- ``replay`` / ``record``: not available until M07.3; every request is refused with
  ``ExecutionModeUnavailableError``. Neither falls back to ``mock`` or ``live``.
- ``live``:  the M06 behaviour, unchanged.
"""

from zerocost_gateway.domain.contracts import is_reserved_mock_alias
from zerocost_gateway.domain.errors import ZeroCostPolicyError

OFFLINE_MODES = frozenset({"mock", "replay", "record"})
UNAVAILABLE_MODES = frozenset({"replay", "record"})


class ExecutionModeConfigurationError(ValueError):
    """Startup refusal for a contradictory configuration; the message names no value."""


def validate_mode_configuration(settings) -> None:
    """Refuse, at startup, configurations that contradict the selected execution mode.

    Offline modes never silently enable live behaviour, so live switches and live target
    files are refused instead of being ignored. In every mode, the legacy public alias may
    not use the reserved ``mock-`` namespace (registry aliases are checked at load).
    """
    if is_reserved_mock_alias(settings.public_model):
        raise ExecutionModeConfigurationError(
            "ZEROCOST_PUBLIC_MODEL uses the reserved mock- alias namespace"
        )
    if settings.execution_mode not in OFFLINE_MODES:
        return
    if settings.live_inference_enabled:
        raise ExecutionModeConfigurationError(
            "ZEROCOST_LIVE_INFERENCE_ENABLED=true contradicts an offline execution mode"
        )
    if settings.paid_fallback_enabled:
        raise ExecutionModeConfigurationError("paid fallback is never allowed")
    if settings.registry_file or settings.quota_policy_file:
        raise ExecutionModeConfigurationError(
            "live target files (ZEROCOST_REGISTRY_FILE, ZEROCOST_QUOTA_POLICY_FILE) are not "
            "loaded in an offline execution mode; unset them or select live explicitly"
        )


def require_live_dispatch(settings, alias=None) -> None:
    """Structural guard at every live dispatch boundary, independent of evidence checks.

    ``alias`` is the public alias about to be dispatched: a reserved mock alias never
    reaches a live provider, whatever the configuration.
    """
    if settings.execution_mode != "live" or is_reserved_mock_alias(alias):
        raise ZeroCostPolicyError("dispatch_denied")
