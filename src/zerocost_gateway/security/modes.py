"""Execution-mode policy (M07.1, M07.3): trusted operator configuration only, fail closed.

The mode comes from ``Settings.execution_mode`` (``ZEROCOST_EXECUTION_MODE``). No request
header, body field, tool argument or alias can select or change it.

- ``mock``   (default): deterministic synthetic responses; never reaches the live path.
- ``replay``: offline. Serves only exact protected recordings of this principal, for
  operator-authorized replay aliases; no provider, credential, quota or routing access.
- ``record``: the unchanged LIVE pipeline (every M05/M06 check, bound reservation and
  accounting) plus controlled persistence of eligible completions. It needs explicit
  operator recording consent and protected storage.
- ``live``:  the M06 behaviour, unchanged. It never records. With the explicit M07.4
  opt-in (``cache_enabled`` and ``cache_consent``, protected storage required) it may
  serve exact cached completions after re-authorizing them; see ``core/cache.py``.

No mode falls back to another.
"""

from zerocost_gateway.domain.contracts import is_reserved_mock_alias
from zerocost_gateway.domain.errors import ZeroCostPolicyError

OFFLINE_MODES = frozenset({"mock", "replay"})
# Modes allowed through the live dispatch boundary: RECORD is an authorized LIVE execution.
LIVE_EXECUTION_MODES = frozenset({"live", "record"})


class ExecutionModeConfigurationError(ValueError):
    """Startup refusal for a contradictory configuration; the message names no value."""


def is_live_execution(settings) -> bool:
    return settings.execution_mode in LIVE_EXECUTION_MODES


def validate_mode_configuration(settings) -> None:
    """Refuse, at startup, configurations that contradict the selected execution mode.

    Offline modes never silently enable live behaviour, so live switches and live target
    files are refused instead of being ignored. RECORD and REPLAY settings are refused
    outside their own mode, so that no setting looks effective when it is not. In every
    mode, the legacy public alias may not use the reserved ``mock-`` namespace (registry
    aliases are checked at load).
    """
    mode = settings.execution_mode
    if is_reserved_mock_alias(settings.public_model):
        raise ExecutionModeConfigurationError(
            "ZEROCOST_PUBLIC_MODEL uses the reserved mock- alias namespace"
        )
    if settings.paid_fallback_enabled:
        if mode != "live":  # LIVE keeps its own M05/M06 refusal at the authorization guard
            raise ExecutionModeConfigurationError("paid fallback is never allowed")
    if settings.recording_consent and mode != "record":
        raise ExecutionModeConfigurationError(
            "ZEROCOST_RECORDING_CONSENT applies only to ZEROCOST_EXECUTION_MODE=record"
        )
    if settings.replay_aliases and mode != "replay":
        raise ExecutionModeConfigurationError(
            "ZEROCOST_REPLAY_ALIASES applies only to ZEROCOST_EXECUTION_MODE=replay"
        )
    if settings.cache_enabled or settings.cache_consent:
        _validate_cache_configuration(settings)
    if settings.audit_enabled:
        _validate_audit_configuration(settings)
    if mode == "record":
        if not settings.live_inference_enabled:
            raise ExecutionModeConfigurationError(
                "record mode is a live execution and requires ZEROCOST_LIVE_INFERENCE_ENABLED"
            )
        if not settings.recording_consent:
            raise ExecutionModeConfigurationError(
                "record mode requires explicit ZEROCOST_RECORDING_CONSENT=true"
            )
        if not settings.storage_enabled:
            raise ExecutionModeConfigurationError(
                "record mode requires protected storage (ZEROCOST_STORAGE_ENABLED=true)"
            )
        return
    if mode not in OFFLINE_MODES:
        return
    if settings.live_inference_enabled:
        raise ExecutionModeConfigurationError(
            "ZEROCOST_LIVE_INFERENCE_ENABLED=true contradicts an offline execution mode"
        )
    if settings.registry_file or settings.quota_policy_file:
        raise ExecutionModeConfigurationError(
            "live target files (ZEROCOST_REGISTRY_FILE, ZEROCOST_QUOTA_POLICY_FILE) are not "
            "loaded in an offline execution mode; unset them or select live explicitly"
        )
    if mode == "replay":
        if not settings.storage_enabled:
            raise ExecutionModeConfigurationError(
                "replay mode requires protected storage (ZEROCOST_STORAGE_ENABLED=true)"
            )
        if not settings.replay_aliases:
            raise ExecutionModeConfigurationError(
                "replay mode requires explicit offline alias authorization "
                "(ZEROCOST_REPLAY_ALIASES)"
            )
        if len(set(settings.replay_aliases)) != len(settings.replay_aliases):
            raise ExecutionModeConfigurationError("ZEROCOST_REPLAY_ALIASES has duplicates")
        if any(is_reserved_mock_alias(alias) for alias in settings.replay_aliases):
            raise ExecutionModeConfigurationError(
                "ZEROCOST_REPLAY_ALIASES uses the reserved mock- alias namespace"
            )


def _validate_cache_configuration(settings) -> None:
    """M07.4: the exact cache exists only in LIVE, with both opt-ins and protected storage."""
    if settings.execution_mode != "live":
        raise ExecutionModeConfigurationError(
            "ZEROCOST_CACHE_ENABLED and ZEROCOST_CACHE_CONSENT apply only to "
            "ZEROCOST_EXECUTION_MODE=live; MOCK, REPLAY and RECORD never cache"
        )
    if not (settings.cache_enabled and settings.cache_consent):
        raise ExecutionModeConfigurationError(
            "the exact cache requires both ZEROCOST_CACHE_ENABLED=true and "
            "ZEROCOST_CACHE_CONSENT=true"
        )
    if not settings.storage_enabled:
        raise ExecutionModeConfigurationError(
            "the exact cache requires protected storage (ZEROCOST_STORAGE_ENABLED=true)"
        )
    if not settings.live_inference_enabled:
        raise ExecutionModeConfigurationError(
            "the exact cache serves LIVE aliases and requires ZEROCOST_LIVE_INFERENCE_ENABLED"
        )
    if settings.paid_fallback_enabled:
        raise ExecutionModeConfigurationError(
            "the exact cache requires the zero-cost policy; paid fallback is never allowed"
        )


def _validate_audit_configuration(settings) -> None:
    """M08.2: quota audit history observes the live quota ledger, LIVE and RECORD only."""
    if settings.execution_mode not in {"live", "record"}:
        raise ExecutionModeConfigurationError(
            "ZEROCOST_AUDIT_ENABLED applies only to ZEROCOST_EXECUTION_MODE=live or record; "
            "MOCK and REPLAY have no quota ledger to audit"
        )
    if not settings.audit_database:
        raise ExecutionModeConfigurationError(
            "quota audit history requires an explicit ZEROCOST_AUDIT_DATABASE path"
        )
    from zerocost_gateway.audit.config import validate_audit_settings
    from zerocost_gateway.domain.errors import AuditError

    try:
        validate_audit_settings(settings)
    except AuditError as exc:
        raise ExecutionModeConfigurationError(
            f"ZEROCOST_AUDIT_DATABASE is refused ({exc.reason})"
        ) from None


def require_live_dispatch(settings, alias=None) -> None:
    """Structural guard at every live dispatch boundary, independent of evidence checks.

    Only LIVE and RECORD may dispatch. ``alias`` is the public alias about to be
    dispatched: a reserved mock alias never reaches a live provider, whatever the
    configuration.
    """
    if not is_live_execution(settings) or is_reserved_mock_alias(alias):
        raise ZeroCostPolicyError("dispatch_denied")
