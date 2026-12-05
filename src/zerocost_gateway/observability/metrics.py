"""Process-local, bounded, observational gateway metrics (M08.1).

A small in-process collector with a fixed metric inventory. Every label has a closed set
of allowed values declared here; any other value is recorded as ``other``. Memory is
therefore bounded by the declarations, whatever the input. No request text, alias, key,
identifier, path or exception message can become a label.

Semantics:

- Strictly observational: nothing in the gateway reads these values to authorize,
  route, reserve, retry or dispatch. They are not the quota ledger and not billing
  evidence.
- Process-local: counters start at zero when the process starts. Each worker process has
  its own collector; there is no durable or distributed aggregation (persistent history
  is M08.2).
- Isolated: a failure inside the collector is counted in
  ``zerocost_metrics_errors_total`` and never propagates to the request path. Only
  ``Exception`` is caught, so cancellation is never swallowed. Counting a failure is a
  plain integer update under the lock: it never re-enters the guarded path, so one
  failure cannot trigger another. Every public observation method is guarded as a whole,
  so an observation placed before mandatory quota reconciliation cannot prevent it.
- In-flight requests are a plain integer under the lock, outside the label machinery: the
  increment and its decrement cannot fail independently, so the gauge cannot drift.
- Concurrency-safe: one lock guards all updates; rendering copies a consistent snapshot.
- Durations use ``time.monotonic`` and fixed histogram buckets (seconds); no individual
  samples are kept.
"""

import math
import threading
import time

from zerocost_gateway.domain.errors import GatewayError

OTHER = "other"
MODES = ("mock", "replay", "record", "live")
PROVIDERS = ("groq", "gemini", "openrouter")
# Seconds. Fixed upper bounds; +Inf is implicit.
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 120.0)
# Error codes produced outside GatewayError subclasses.
EXTRA_ERROR_CODES = ("request_too_large", "invalid_request", "internal_error")

REQUEST_OUTCOMES = ("success", "error", "cancelled", "interrupted")
STATUS_CLASSES = ("2xx", "3xx", "4xx", "5xx")
STREAM_OUTCOMES = ("success", "error", "interrupted")
AUTH_ENDPOINTS = ("completions", "models", "metrics")
ATTEMPT_OUTCOMES = (
    "success",
    "rate_limited",
    "timeout",
    "invalid_response",
    "authentication_error",
    "error",
    "cancelled",
)
QUOTA_STATES = ("DISPATCHED", "COMMITTED", "UNKNOWN", "RELEASED")
QUOTA_REFUSALS = ("quota_exhausted", "cooldown")
TOKEN_KINDS = ("prompt", "completion")
CACHE_LOOKUPS = ("hit", "miss", "bypass", "integrity_error", "unavailable")
CACHE_WRITES = (
    "stored",
    "response_ineligible",
    "accounting_unconfirmed",
    "target_ineligible",
    "cache_entry_exists",
    "payload_too_large",
    "storage_budget_exhausted",
    "storage_unavailable",
)
REPLAY_OUTCOMES = (
    "hit",
    "not_found",
    "expired",
    "integrity_error",
    "alias_unauthorized",
    "unavailable",
    "unsupported",
    "model_not_found",
)
RECORDING_OUTCOMES = (
    "recorded",
    "response_ineligible",
    "accounting_unconfirmed",
    "recording_exists",
    "payload_too_large",
    "storage_budget_exhausted",
    "storage_unavailable",
    "refused_duplicate",
    "refused_in_progress",
    "refused_unsupported",
    "refused_unavailable",
    "refused_budget",
    "refused_disabled",
)
MOCK_OUTCOMES = ("success", "scenario_error")
AUDIT_FAILURES = (
    "destination_busy",
    "destination_unavailable",
    "destination_full",
    "integrity_conflict",
    "ledger_unavailable",
    "not_active",
    "unspecified",
)


def _error_codes():
    codes, pending = set(EXTRA_ERROR_CODES), [GatewayError]
    while pending:
        cls = pending.pop()
        code = getattr(cls, "code", None)
        if isinstance(code, str):
            codes.add(code)
        pending.extend(cls.__subclasses__())
    return codes


# name: (type, help, {label: allowed values or "error_code"})
INVENTORY = {
    "zerocost_gateway_requests_total": (
        "counter",
        "Completion HTTP requests by final outcome (every request to /v1/chat/completions, "
        "authenticated or not).",
        {"mode": MODES, "outcome": REQUEST_OUTCOMES},
    ),
    "zerocost_gateway_responses_total": (
        "counter",
        "Completion HTTP responses by status class.",
        {"mode": MODES, "status_class": STATUS_CLASSES},
    ),
    "zerocost_gateway_errors_total": (
        "counter",
        "Completion requests that ended with a sanitized gateway error code.",
        {"mode": MODES, "code": "error_code"},
    ),
    "zerocost_gateway_requests_in_flight": (
        "gauge",
        "Completion HTTP requests currently being processed (until the last body byte).",
        {"mode": MODES},
    ),
    "zerocost_gateway_request_duration_seconds": (
        "histogram",
        "Completion request duration from receipt to the last response byte (streams "
        "included), monotonic clock.",
        {"mode": MODES, "outcome": REQUEST_OUTCOMES},
    ),
    "zerocost_gateway_streams_total": (
        "counter",
        "Started SSE completion streams by terminal outcome.",
        {"mode": MODES, "outcome": STREAM_OUTCOMES},
    ),
    "zerocost_authentication_failures_total": (
        "counter",
        "Requests refused by gateway authentication, by endpoint.",
        {"endpoint": AUTH_ENDPOINTS},
    ),
    "zerocost_provider_attempts_total": (
        "counter",
        "Actual upstream provider invocations (after a bound dispatch), by outcome.",
        {"provider": PROVIDERS, "outcome": ATTEMPT_OUTCOMES},
    ),
    "zerocost_provider_attempt_duration_seconds": (
        "histogram",
        "Duration of one upstream provider invocation (full stream for streaming).",
        {"provider": PROVIDERS, "outcome": ATTEMPT_OUTCOMES},
    ),
    "zerocost_routing_fallback_attempts_total": (
        "counter",
        "Virtual-alias attempts started after an earlier dispatched attempt failed.",
        {},
    ),
    "zerocost_quota_reservations_total": (
        "counter",
        "Quota reservations created (RESERVED).",
        {},
    ),
    "zerocost_quota_refusals_total": (
        "counter",
        "Local quota refusals observed by the gateway, by reason.",
        {"reason": QUOTA_REFUSALS},
    ),
    "zerocost_quota_transitions_total": (
        "counter",
        "Reservation transitions reported by the quota ledger, by resulting state.",
        {"state": QUOTA_STATES},
    ),
    "zerocost_provider_confirmed_tokens_total": (
        "counter",
        "Provider-reported tokens of completions whose reservation was COMMITTED.",
        {"provider": PROVIDERS, "kind": TOKEN_KINDS},
    ),
    "zerocost_cache_lookups_total": (
        "counter",
        "Exact cache decisions per cache-enabled request.",
        {"outcome": CACHE_LOOKUPS},
    ),
    "zerocost_cache_writes_total": (
        "counter",
        "Exact cache write outcomes after a live miss.",
        {"outcome": CACHE_WRITES},
    ),
    "zerocost_cache_lookup_duration_seconds": (
        "histogram",
        "Protected-store lookup duration for cache candidates (no provider time).",
        {},
    ),
    "zerocost_replay_lookups_total": (
        "counter",
        "REPLAY request outcomes.",
        {"outcome": REPLAY_OUTCOMES},
    ),
    "zerocost_replay_lookup_duration_seconds": (
        "histogram",
        "Protected-store lookup duration for REPLAY (no provider time).",
        {},
    ),
    "zerocost_recordings_total": (
        "counter",
        "RECORD outcomes: persisted, not persisted (with reason) or refused before dispatch.",
        {"outcome": RECORDING_OUTCOMES},
    ),
    "zerocost_mock_completions_total": (
        "counter",
        "MOCK synthetic completions; synthetic errors are never provider failures.",
        {"outcome": MOCK_OUTCOMES},
    ),
    "zerocost_audit_events_delivered_total": (
        "counter",
        "Quota audit events delivered to the audit database by this process (M08.2).",
        {},
    ),
    "zerocost_audit_delivery_failures_total": (
        "counter",
        "Failed audit drains by this process, by sanitized reason; events stay pending.",
        {"reason": AUDIT_FAILURES},
    ),
    "zerocost_audit_outbox_pending": (
        "gauge",
        "Pending ledger audit events observed after this process's last drain.",
        {},
    ),
    "zerocost_audit_backpressure_refusals_total": (
        "counter",
        "New reservations refused because the audit outbox had no room (before dispatch).",
        {},
    ),
    "zerocost_metrics_errors_total": (
        "counter",
        "Internal metrics-collector failures (isolated from the request path).",
        {},
    ),
    "zerocost_process_start_time_seconds": (
        "gauge",
        "Unix time at which this collector started; counters reset with it.",
        {},
    ),
}


def provider_family(provider_id) -> str:
    return provider_id if provider_id in PROVIDERS else OTHER


def status_class(status) -> str:
    if isinstance(status, int) and 200 <= status < 600:
        return f"{status // 100}xx"
    return OTHER


class Metrics:
    def __init__(self, mode: str, *, clock=time.time):
        self.mode = mode if mode in MODES else OTHER
        self._lock = threading.Lock()
        self._values = {name: {} for name in INVENTORY}
        self._errors = 0
        self._in_flight = 0
        self._codes = _error_codes()
        self._values["zerocost_process_start_time_seconds"][()] = float(clock())

    # --- label handling ------------------------------------------------------------

    def _known_code(self, code):
        if code in self._codes:
            return code
        self._codes = _error_codes()  # a lazily imported module may add error classes
        return code if code in self._codes else OTHER

    def _key(self, name, labels):
        declared = INVENTORY[name][2]
        if set(labels) != set(declared):
            raise ValueError("undeclared labels")
        key = []
        for label, allowed in declared.items():
            value = labels[label]
            if allowed == "error_code":
                key.append(self._known_code(value) if isinstance(value, str) else OTHER)
            else:
                key.append(value if value in allowed else OTHER)
        return tuple(key)

    # --- isolated primitives -------------------------------------------------------

    def _guard(self, operation, *args):
        try:
            operation(*args)
        except Exception:
            with self._lock:
                self._errors += 1

    def inc(self, name, amount=1, **labels):
        def update():
            kind = INVENTORY[name][0]
            if kind not in {"counter", "gauge"} or (kind == "counter" and amount < 0):
                raise ValueError("invalid update")
            if not math.isfinite(amount):
                raise ValueError("invalid amount")
            key = self._key(name, labels)
            with self._lock:
                series = self._values[name]
                series[key] = series.get(key, 0) + amount

        self._guard(update)

    def observe(self, name, seconds, **labels):
        def update():
            if INVENTORY[name][0] != "histogram":
                raise ValueError("not a histogram")
            value = max(float(seconds), 0.0)
            if not math.isfinite(value):
                raise ValueError("invalid duration")
            key = self._key(name, labels)
            with self._lock:
                series = self._values[name]
                buckets, total, count = series.get(key, ((0,) * len(BUCKETS), 0.0, 0))
                buckets = tuple(b + (value <= bound) for b, bound in zip(buckets, BUCKETS))
                series[key] = (buckets, total + value, count + 1)

        self._guard(update)

    # --- gateway lifecycle -----------------------------------------------------------

    def request_started(self):
        with self._lock:
            self._in_flight += 1

    def request_finished(self, outcome, status, code, seconds):
        """Exactly one call per completion request (the middleware's ``finally``)."""
        with self._lock:
            self._in_flight -= 1
        self._guard(self._request_finished, outcome, status, code, seconds)

    def _request_finished(self, outcome, status, code, seconds):
        self.inc("zerocost_gateway_requests_total", mode=self.mode, outcome=outcome)
        if status is not None:
            self.inc(
                "zerocost_gateway_responses_total",
                mode=self.mode,
                status_class=status_class(status),
            )
        if code is not None:
            self.inc("zerocost_gateway_errors_total", mode=self.mode, code=code)
        self.observe(
            "zerocost_gateway_request_duration_seconds", seconds, mode=self.mode, outcome=outcome
        )

    def stream_finished(self, outcome):
        self.inc("zerocost_gateway_streams_total", mode=self.mode, outcome=outcome)

    def authentication_failed(self, endpoint):
        self.inc("zerocost_authentication_failures_total", endpoint=endpoint)

    # --- provider, routing and quota -------------------------------------------------

    def provider_attempt(self, provider_id, outcome, seconds):
        self._guard(self._provider_attempt, provider_id, outcome, seconds)

    def _provider_attempt(self, provider_id, outcome, seconds):
        family = provider_family(provider_id)
        self.inc("zerocost_provider_attempts_total", provider=family, outcome=outcome)
        self.observe(
            "zerocost_provider_attempt_duration_seconds", seconds, provider=family, outcome=outcome
        )

    def quota_event(self, kind, result=None):
        self._guard(self._quota_event, kind, result)

    def _quota_event(self, kind, result):
        if kind == "reserve":
            self.inc("zerocost_quota_reservations_total")
        elif kind == "dispatch":
            self.inc("zerocost_quota_transitions_total", state="DISPATCHED")
        elif kind == "release":
            self.inc("zerocost_quota_transitions_total", state="RELEASED")
        elif kind == "finish":
            self.inc("zerocost_quota_transitions_total", state=result)

    def confirmed_usage(self, provider_id, usage):
        self._guard(self._confirmed_usage, provider_id, usage)

    def _confirmed_usage(self, provider_id, usage):
        family = provider_family(provider_id)
        for kind, value in (
            ("prompt", usage.prompt_tokens),
            ("completion", usage.completion_tokens),
        ):
            if isinstance(value, int) and value >= 0:
                self.inc(
                    "zerocost_provider_confirmed_tokens_total", value, provider=family, kind=kind
                )

    def audit_drained(self, result):
        self._guard(self._audit_drained, result)

    def _audit_drained(self, result):
        if result["delivered"]:
            self.inc("zerocost_audit_events_delivered_total", result["delivered"])
        if result["failure"] is not None:
            self.inc("zerocost_audit_delivery_failures_total", reason=result["failure"])
        pending = result.get("pending_events")
        if isinstance(pending, int):
            with self._lock:
                self._values["zerocost_audit_outbox_pending"][()] = pending

    # --- rendering -------------------------------------------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            values = {name: dict(series) for name, series in self._values.items()}
            values["zerocost_metrics_errors_total"] = {(): self._errors}
            values["zerocost_gateway_requests_in_flight"] = {(self.mode,): self._in_flight}
        return values

    def render(self) -> str:
        """Prometheus text exposition format 0.0.4 of one consistent snapshot."""
        values = self.snapshot()
        lines = []
        for name, (kind, help_text, declared) in INVENTORY.items():
            lines.append(f"# HELP {name} {help_text}")
            lines.append(f"# TYPE {name} {kind}")
            series = values[name]
            if not declared and not series and kind != "histogram":
                series = {(): 0}
            for key in sorted(series):
                labels = list(zip(declared, key))
                if kind == "histogram":
                    buckets, total, count = series[key]
                    for bound, value in zip(BUCKETS, buckets):
                        lines.append(_line(f"{name}_bucket", labels + [("le", repr(bound))], value))
                    lines.append(_line(f"{name}_bucket", labels + [("le", "+Inf")], count))
                    lines.append(_line(f"{name}_sum", labels, total))
                    lines.append(_line(f"{name}_count", labels, count))
                else:
                    lines.append(_line(name, labels, series[key]))
        return "\n".join(lines) + "\n"


def _line(name, labels, value):
    rendered = ",".join(f'{label}="{text}"' for label, text in labels)
    number = repr(float(value)) if isinstance(value, float) else str(value)
    return f"{name}{{{rendered}}} {number}" if rendered else f"{name} {number}"
