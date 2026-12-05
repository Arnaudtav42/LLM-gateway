"""Composition of durable quota audit history from trusted settings (M08.2).

Disabled by default. When disabled the gateway creates, opens and requires nothing: no
audit database, no outbox, no drain, no path, and the quota ledger keeps schema v4. When
enabled (LIVE or RECORD only, refused elsewhere at startup by ``security/modes.py``):

- the audit path is validated (fail closed) and the audit database is opened or created
  at startup;
- the quota ledger activates its outbox (``QuotaRepository(audit=True)``);
- pending events are drained at startup and then opportunistically, at most once per
  ``audit_drain_interval_seconds``, just before a new reservation (no quota transaction
  and no provider call of that request are in progress). There is no background worker.

A drain failure is recorded and counted; it never fails, retries or re-routes a request.
Only the outbox admission check (``AuditBackpressureError``) can refuse new work.
"""

import threading
import time

from zerocost_gateway.audit import delivery
from zerocost_gateway.audit.store import AuditStore, check_path
from zerocost_gateway.domain.errors import AuditError

AUDIT_MODES = frozenset({"live", "record"})


def audit_active(settings) -> bool:
    return bool(settings.audit_enabled) and settings.execution_mode in AUDIT_MODES


def validate_audit_settings(settings) -> str | None:
    """The validated audit path, or ``None`` when auditing is disabled (nothing checked)."""
    if not settings.audit_enabled:
        return None
    if not settings.audit_database:
        raise AuditError("configuration")
    return check_path(
        settings.audit_database,
        quota_database=settings.quota_database,
        storage_database=settings.storage_database if settings.storage_enabled else None,
    )


def open_audit_store(settings, *, clock=None, create=True, read_only=False) -> AuditStore:
    if not settings.audit_database:
        raise AuditError("configuration")
    check_path(
        settings.audit_database,
        quota_database=settings.quota_database,
        storage_database=settings.storage_database,
    )
    options = {} if clock is None else {"clock": clock}
    return AuditStore(
        settings.audit_database,
        quota_database=settings.quota_database,
        storage_database=settings.storage_database,
        retention_seconds=settings.audit_retention_days * 86400,
        max_events=settings.audit_max_events,
        create=create,
        read_only=read_only,
        **options,
    )


class AuditDelivery:
    """The gateway process's audit delivery: startup drain plus throttled drains."""

    STARTUP_MAX_EVENTS = delivery.MAX_DRAIN

    def __init__(self, settings, metrics, *, monotonic=time.monotonic):
        self.settings, self.metrics, self.monotonic = settings, metrics, monotonic
        self.interval = settings.audit_drain_interval_seconds
        self.store = None
        self._lock = threading.Lock()
        self._last = None

    def open(self):
        """Validate and open (or create) the audit database; fail closed."""
        if self.store is None:
            self.store = open_audit_store(self.settings)
        return self.store

    def drain(self, max_events=delivery.BATCH) -> dict | None:
        """One bounded drain; failures are recorded and counted, never raised.

        Only ``Exception`` is caught, so cancellation is never swallowed. Returns ``None``
        when another drain of this process is already running.
        """
        if not self._lock.acquire(blocking=False):
            return None
        try:
            self._last = self.monotonic()
            try:
                result = delivery.drain(
                    self.settings.quota_database, self.open(), max_events=max_events
                )
            except AuditError as exc:
                result = {"delivered": 0, "failure": exc.reason, "pending_events": None}
            except Exception:
                result = {"delivered": 0, "failure": "unspecified", "pending_events": None}
            self.metrics.audit_drained(result)
            return result
        finally:
            self._lock.release()

    def drain_if_due(self) -> dict | None:
        last = self._last
        if last is not None and self.monotonic() - last < self.interval:
            return None
        return self.drain()

    def startup(self) -> dict | None:
        self.open()
        return self.drain(self.STARTUP_MAX_EVENTS)
