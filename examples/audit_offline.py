"""M08.2 offline demonstration: durable, sanitized quota audit history.

One LIVE gateway with quota auditing enabled, against a counting in-process provider (no
network), a synthetic quota policy, a synthetic gateway key and temporary databases. The
audit destination is made unavailable by holding its write lock; window expiry and
retention use injected clocks only (the system clock is never changed). Sockets and DNS
are blocked.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/audit_offline.py

It refuses to run if any ZEROCOST_* variable is set. All files live in a new temporary
directory that is removed at the end.
"""

import io
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


def block_network():
    def forbidden(*args, **kwargs):
        raise RuntimeError("network access is not allowed in this offline demonstration")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    socket.getaddrinfo = forbidden


GATEWAY_KEY = "synthetic-demo-gateway-key"
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
ALIAS = "demo-model"
PROMPT = "SYNTHETIC-DEMO-PROMPT: name one primary colour."
ANSWER = "SYNTHETIC-DEMO-ANSWER: green."
TABLES = ("reservations", "entries", "definitions", "policy_revisions", "scope_revisions")


class SimulatedProvider:
    """Succeeds, then times out once (an ambiguous upstream outcome: UNKNOWN)."""

    def __init__(self):
        self.calls = 0
        self.fail_next = False

    async def complete(self, request, target, credential):
        from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage
        from zerocost_gateway.domain.errors import ProviderTimeoutError

        self.calls += 1
        if self.fail_next:
            self.fail_next = False
            raise ProviderTimeoutError()
        return CompletionResult("chatcmpl-demo", 1, ANSWER, "stop", TokenUsage(12, 6, 18))


def settings_for(work):
    from pydantic import SecretStr

    from zerocost_gateway.settings import Settings

    now = datetime.now(timezone.utc)
    policy = work / "quota-policy.yaml"
    limits = [
        {
            "id": f"demo-{metric.lower()}",
            "scope_id": "demo-scope",
            "metric": metric,
            "capacity": capacity,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity in (("REQUESTS", 10), ("TOKENS", 100000))
    ]
    policy.write_text(json.dumps({"quota_limits": limits}))  # JSON is valid YAML
    return Settings(
        _env_file=None,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        execution_mode="live",
        live_inference_enabled=True,
        public_model=ALIAS,
        provider_id="groq",
        provider_model="groq/openai/gpt-oss-20b",
        account_id="demo-account",
        credential_id="demo-credential",
        credential_env="SYNTHETIC_DEMO_PROVIDER_KEY",
        target_authorized=True,
        model_approved=True,
        legacy_pricing_verified=True,
        legacy_context_window=4096,
        legacy_verified_account_id="demo-account",
        legacy_verified_credential_id="demo-credential",
        legacy_verified_provider_model="groq/openai/gpt-oss-20b",
        verification_source="provider_verified",
        account_eligibility="verified",
        billing_policy="free_only",
        billing_protection="verified",
        owner_evidence_reference="synthetic-demo-evidence-only",
        verification_reference="https://console.groq.com/docs/rate-limits",
        verified_at=now - timedelta(minutes=5),
        verification_expires_at=now + timedelta(hours=1),
        quota_policy_file=str(policy),
        quota_database=str(work / "quotas.sqlite3"),
        quota_scope_ids=("demo-scope",),
        quota_scopes_verified=True,
        audit_enabled=True,
        audit_database=str(work / "audit" / "audit.sqlite3"),
        audit_drain_interval_seconds=3600,  # drains in this demo are explicit
    )


def gateway(settings, provider):
    """One gateway process: service, startup audit drain, HTTP app."""
    from fastapi.testclient import TestClient

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.main import create_app

    service = CompletionService(settings, provider, lambda ref: "synthetic-credential")
    startup = service.audit.startup()
    return service, startup, TestClient(create_app(settings, service))


def ask(client, prompt=PROMPT):
    return client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={"model": ALIAS, "messages": [{"role": "user", "content": prompt}], "max_tokens": 32},
    )


def admin(settings, *argv):
    """The operator CLI (``python -m zerocost_gateway.audit.admin``), in process."""
    from zerocost_gateway.audit.admin import _parser, run

    out = io.StringIO()
    result = run(_parser().parse_args(list(argv)), settings, out=out)
    return result, out.getvalue()


def ledger_rows(path):
    with closing(sqlite3.connect(path)) as db:
        return {t: sorted(map(tuple, db.execute(f"SELECT * FROM {t}"))) for t in TABLES}


def pending(path):
    with closing(sqlite3.connect(path)) as db:
        return [r for (r,) in db.execute("SELECT kind FROM audit_outbox ORDER BY seq")]


def check(condition, label):
    if not condition:
        raise SystemExit(f"audit_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from zerocost_gateway.audit import delivery
    from zerocost_gateway.audit.store import AuditStore
    from zerocost_gateway.quotas.manager import manager_for
    from zerocost_gateway.quotas.repository import QuotaRepository

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-audit-")))
    try:
        settings = settings_for(work)
        ledger = settings.quota_database
        provider = SimulatedProvider()
        print("LIVE gateway with quota auditing (synthetic target, simulated upstream)")
        service, _, client = gateway(settings, provider)
        with client:
            first = ask(client)
            with closing(sqlite3.connect(ledger)) as db:
                rid, state = db.execute("SELECT id,state FROM reservations").fetchone()
            check(
                first.status_code == 200 and provider.calls == 1,
                "1. one simulated provider reservation and attempt",
            )
            check(state == "COMMITTED", "2. COMMITTED accounting in the quota ledger")
            result, _ = admin(settings, "drain")
            history, _ = admin(settings, "history", "--reservation", rid)
            check(
                result["delivered"] == 4
                and [e["kind"] for e in reversed(history["events"])]
                == ["reservation_created", "reservation_dispatched", "reservation_committed"],
                "3. durable audit events in the separate audit database",
            )
            provider.fail_next = True
            uncertain = ask(client, PROMPT + " (second)")
            with closing(sqlite3.connect(ledger)) as db:
                states = dict(db.execute("SELECT state,count(*) FROM reservations GROUP BY state"))
            check(
                uncertain.status_code == 504 and states == {"COMMITTED": 1, "UNKNOWN": 1},
                "4. a separate UNKNOWN reservation (simulated upstream timeout)",
            )
        accounted = ledger_rows(ledger)

        print("Audit destination unavailable (its write lock is held)")
        holder = sqlite3.connect(settings.audit_database, isolation_level=None)
        holder.execute("BEGIN IMMEDIATE")
        blocked, _ = admin(settings, "drain")
        check(
            blocked["failure"] == "destination_busy" and blocked["delivered"] == 0,
            "5. delivery fails while the audit destination is unavailable",
        )
        retained = pending(ledger)
        check(
            retained == ["reservation_created", "reservation_dispatched", "reservation_unknown"],
            "6. the pending events are retained in the ledger outbox",
        )
        service, startup, client = gateway(settings, provider)  # a gateway restart
        with client:
            client.get("/health")
        check(
            startup["failure"] == "destination_busy" and pending(ledger) == retained,
            "7. after a gateway restart the events are still pending",
        )
        holder.rollback()
        holder.close()

        print("Audit destination restored")
        crash = sqlite3.OperationalError("simulated failure between commit and acknowledgment")

        def crash_before_acknowledgment(*args, **kwargs):
            raise crash

        original = delivery._acknowledge
        delivery._acknowledge = crash_before_acknowledgment
        try:
            interrupted, _ = admin(settings, "drain")
        finally:
            delivery._acknowledge = original
        store = AuditStore(settings.audit_database, quota_database=ledger)
        stored = store.stats()["events"]
        check(
            interrupted["failure"] == "ledger_unavailable"
            and stored == 7
            and pending(ledger) == retained,
            "8. destination restored: events committed there (acknowledgment interrupted)",
        )
        again, _ = admin(settings, "drain")
        check(
            again["delivered"] == 3 and again["failure"] is None and not pending(ledger),
            "9. idempotent re-delivery, then acknowledgment",
        )
        with closing(sqlite3.connect(settings.audit_database)) as db:
            total, distinct = db.execute(
                "SELECT count(*), count(DISTINCT event_id) FROM events"
            ).fetchone()
        check(total == distinct == 7, "10. no duplicate audit entries (7 distinct events)")
        audited_rows = ledger_rows(ledger)
        committed_event = next(
            e for e in store.history(kind="reservation_committed", limit=10) if e["detail"]
        )

        print("Operational pruning and retention (injected clocks; system clock unchanged)")
        later = datetime.now(timezone.utc) + timedelta(hours=2)  # beyond the 1 h windows
        manager = manager_for(settings, None)
        pruner = QuotaRepository(
            ledger,
            clock=lambda: later,
            audit=True,
            audit_capacity=manager.repository.audit_capacity,
        )
        removed = pruner.cleanup(manager.limits)
        with closing(sqlite3.connect(ledger)) as db:
            left = db.execute("SELECT count(*) FROM reservations").fetchone()[0]
        check(removed == 2 and left == 0, "11. operational pruning removed both ledger rows")
        admin(settings, "drain")
        unknown_rid = next(
            e["reservation_id"]
            for e in store.history(kind="reservation_unknown", limit=10)
            if e["reason"] == "outcome_uncertain"
        )
        trail = [e["kind"] for e in reversed(store.history(reservation_id=unknown_rid))]
        check(
            trail
            == [
                "reservation_created",
                "reservation_dispatched",
                "reservation_unknown",
                "reservation_pruned",
            ],
            "12. the UNKNOWN history is still in the audit database",
        )
        dry, _ = admin(settings, "cleanup")
        expiry = datetime.now(timezone.utc) + timedelta(days=30, hours=1)
        expired_store = AuditStore(
            settings.audit_database, quota_database=ledger, clock=expiry.timestamp
        )
        removed = expired_store.cleanup(max_events=1000)
        kept = [e["kind"] for e in expired_store.export(limit=100)]
        check(
            dry["expired"] == 0
            and removed == 6
            and kept == ["coverage_started", "reservation_pruned", "reservation_pruned"],
            "13. bounded retention cleanup removed only expired history (coverage kept)",
        )
        status, _ = admin(settings, "status")
        _, exported = admin(settings, "export")
        header, *lines = [json.loads(line) for line in exported.splitlines()]
        secrets = (PROMPT, ANSWER, GATEWAY_KEY, "synthetic-credential", "demo-account", ALIAS)
        raw = json.dumps(status) + exported
        check(
            status["ledger_outbox"]["pending_events"] == 0
            and header["record"] == "coverage"
            and [p["ended"] for p in header["periods"]] == [None]
            and header["history_removed_through"] is not None
            and len(lines) == 3
            and all(line["occurred"].endswith("+00:00") for line in lines)
            and not any(secret in raw for secret in secrets),
            "14. sanitized status and export (no prompt, answer, key, account or alias)",
        )
        tokens = {i["limit"]: i["consumed"] for i in committed_event["quantities"]}
        check(
            audited_rows == accounted
            and {row[1]: row[4] for row in accounted["entries"] if row[4] is not None} == tokens
            and tokens["demo-tokens"] == 18
            and committed_event["detail"]["provider_usage"]["total_tokens"] == 18,
            "15. ledger totals unchanged by auditing and matched by the audit history",
        )
        print("audit_offline: PASS")
    finally:
        shutil.rmtree(work)  # only the directory this run created


if __name__ == "__main__":
    sys.exit(main())
