"""M08.4 offline demonstration: cross-component failures keep accounting conservative.

One LIVE gateway (synthetic target and key) with quota auditing, protected storage and the
exact cache enabled, against an in-process simulated provider. Failures are injected
narrowly (a provider timeout, an unavailable audit destination, a crash before the outbox
acknowledgment, a failed storage write, a broken metrics collector, a clock behind the
ledger); the system clock is never changed. Sockets and DNS are blocked.

Actual process termination (SIGKILL at each lifecycle point, during recovery, during
audit activation and deactivation) is demonstrated by the dedicated regression tests in
``tests/integration/test_reliability_m08.py``, not here.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/reliability_offline.py

It refuses to run if any ZEROCOST_* variable is set. All files live in a new temporary
directory that is removed at the end.
"""

import base64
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

NETWORK_ATTEMPTS = []


def block_network():
    def forbidden(*args, **kwargs):
        NETWORK_ATTEMPTS.append(1)
        raise RuntimeError("network access is not allowed in this offline demonstration")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    socket.getaddrinfo = forbidden


GATEWAY_KEY = "synthetic-demo-gateway-key"
STORAGE_KEY = "zgk1_" + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
ALIAS = "demo-model"
PROMPT = "SYNTHETIC-DEMO-PROMPT: name one primary colour."
ANSWER = "SYNTHETIC-DEMO-ANSWER: green."
SENTINEL = "SYNTHETIC-DEMO-SENTINEL private failure detail"
STEP = timedelta(microseconds=55754)  # the backward step observed on the owner's machine


class SimulatedProvider:
    """Answers, or times out once (an ambiguous outcome: the request may have run)."""

    def __init__(self):
        self.calls = 0
        self.time_out_next = False

    async def complete(self, request, target, credential):
        from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage
        from zerocost_gateway.domain.errors import ProviderTimeoutError

        self.calls += 1
        if self.time_out_next:
            self.time_out_next = False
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
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity, window in (
            ("REQUESTS", 10, {"type": "rolling", "duration_seconds": 3600}),
            ("TOKENS", 100000, {"type": "rolling", "duration_seconds": 3600}),
            ("CONCURRENT_REQUESTS", 4, {"type": "concurrent"}),
        )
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
        storage_enabled=True,
        storage_database=str(work / "store" / "protected.sqlite3"),
        storage_key=SecretStr(STORAGE_KEY),
        cache_enabled=True,
        cache_consent=True,
    )


def gateway(settings, provider):
    """One gateway instance on the given files: service, startup audit drain, HTTP app."""
    from fastapi.testclient import TestClient

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.main import create_app
    from zerocost_gateway.storage.config import open_protected_store

    store = open_protected_store(settings)
    service = CompletionService(settings, provider, lambda ref: "synthetic-credential", store=store)
    service.audit.startup()
    return service, TestClient(create_app(settings, service))


def ask(client, prompt=PROMPT):
    return client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={"model": ALIAS, "messages": [{"role": "user", "content": prompt}], "max_tokens": 32},
    )


def reservations(path):
    with closing(sqlite3.connect(path)) as db:
        return [
            tuple(row)
            for row in db.execute("SELECT id,state,inflight FROM reservations ORDER BY created")
        ]


def charges(path, rid):
    with closing(sqlite3.connect(path)) as db:
        return sorted(
            db.execute(
                "SELECT limit_id,reserved,consumed FROM entries WHERE reservation_id=?", (rid,)
            )
        )


def pending(path):
    with closing(sqlite3.connect(path)) as db:
        return [row[0] for row in db.execute("SELECT kind FROM audit_outbox ORDER BY seq")]


def delivered(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT count(*), count(DISTINCT event_id) FROM events").fetchone()


def check(condition, label):
    if not condition:
        raise SystemExit(f"reliability_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from zerocost_gateway.audit import delivery
    from zerocost_gateway.domain.errors import QuotaPersistenceError
    from zerocost_gateway.quotas.admin import _parser
    from zerocost_gateway.quotas.admin import run as admin_run
    from zerocost_gateway.quotas.repository import QuotaRepository
    from zerocost_gateway.storage.errors import StorageUnavailableError

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-reliability-")))
    try:
        settings = settings_for(work)
        ledger = settings.quota_database
        provider = SimulatedProvider()
        print("LIVE gateway: audit, protected storage and exact cache (simulated upstream)")
        service, client = gateway(settings, provider)
        with client:
            provider.time_out_next = True
            lost = ask(client)
            ((rid, state, inflight),) = reservations(ledger)
            check(
                lost.status_code >= 500 and provider.calls == 1,
                "1. simulated provider interruption (timeout): one attempt, no retry",
            )
            charged = charges(ledger, rid)
            check(
                (state, inflight) == ("UNKNOWN", 1)
                and all(reserved > 0 and consumed is None for _, reserved, consumed in charged),
                "2. conservative UNKNOWN accounting (estimate charged, slot kept)",
            )
        # A new gateway instance on the same files (an application restart).
        service, client = gateway(settings, provider)
        manager = service._get_quota_manager()
        policies = manager.policies(("demo-scope",), True)
        snapshot = manager.repository.availability(policies, {p.id: 1 for p in policies})
        unknown = {item["metric"]: item["unknown"] for item in snapshot}
        check(
            reservations(ledger) == [(rid, "UNKNOWN", 1)]
            and charges(ledger, rid) == charged
            and unknown["REQUESTS"] == 1,
            "3. restart preserves the UNKNOWN charge and the held slot",
        )
        store = service.audit.open()
        os.chmod(store.path, 0o000)  # the audit destination becomes unavailable
        try:
            with client:
                during = ask(client, prompt="SYNTHETIC-DEMO-PROMPT: a third colour.")
            failure = service.audit.drain()["failure"]
        finally:
            os.chmod(store.path, 0o600)
        check(
            during.status_code == 200 and failure is not None,
            f"4. audit destination unavailable ({failure}); the request is still served",
        )
        check(
            pending(ledger)[-3:]
            == ["reservation_created", "reservation_dispatched", "reservation_committed"],
            "5. its events are retained in the ledger outbox (nothing lost)",
        )
        acknowledge = delivery._acknowledge

        def crash(*args, **kwargs):  # after the destination commit, before acknowledgment
            raise RuntimeError(SENTINEL)

        delivery._acknowledge = crash
        try:
            interrupted = service.audit.drain()
        finally:
            delivery._acknowledge = acknowledge
        reached, _ = delivered(store.path)
        check(
            interrupted["failure"] is not None and reached > 0 and pending(ledger),
            "6. destination restored; a delivery committed there but not acknowledged",
        )
        service.audit.drain()
        total, distinct = delivered(store.path)
        again = service.audit.drain()
        check(
            pending(ledger) == [] and total == distinct and again["delivered"] == 0,
            f"7. idempotent delivery ({total} events, no duplicate, nothing re-sent)",
        )
        with client:

            def broken_put(*args, **kwargs):
                raise StorageUnavailableError("database")

            put, service.store.put = service.store.put, broken_put
            calls = provider.calls
            stored = ask(client)
            service.store.put = put
            last = reservations(ledger)[-1]
            check(
                stored.status_code == 200
                and stored.headers["x-zerocost-cache-write"] == "not_stored"
                and last[1] == "COMMITTED",
                "8. protected-storage write failure after COMMITTED accounting",
            )
            check(provider.calls == calls + 1, "9. no repeated provider call after the failure")

            def broken_key(*args, **kwargs):
                raise RuntimeError("synthetic collector failure")

            key, service.metrics._key = service.metrics._key, broken_key
            measured = ask(client, prompt="SYNTHETIC-DEMO-PROMPT: another colour.")
            service.metrics._key = key
            last = reservations(ledger)[-1]
            check(
                measured.status_code == 200
                and last[1] == "COMMITTED"
                and "reservation_committed" in pending(ledger),
                "10. metrics failure does not prevent accounting or audit capture",
            )
            metrics = client.get("/metrics", headers=AUTH).text
        args = _parser().parse_args
        refused = None
        try:
            admin_run(args(["release-slot", "--reservation", rid, "--confirm", "yes"]), settings)
        except Exception as exc:  # the refusal is the point
            refused = getattr(exc, "reason", None)
        released = admin_run(
            args(
                [
                    "release-slot",
                    "--reservation",
                    rid,
                    "--confirm",
                    "CONFIRMED_TERMINAL_PROVIDER_REQUEST",
                ]
            ),
            settings,
        )
        state = dict((r[0], r[1:]) for r in reservations(ledger))[rid]
        check(
            refused == "not_confirmed"
            and released["concurrent_slot"] is False
            and state == ("UNKNOWN", 0),
            "11. safe recovery releases only the confirmed concurrent slot",
        )
        check(charges(ledger, rid) == charged, "12. the UNKNOWN charges remain unchanged")
        with closing(sqlite3.connect(ledger)) as db:
            (last_time,) = db.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
            before = sorted(db.execute("SELECT id,state,inflight FROM reservations"))
        behind = datetime.fromtimestamp(last_time, timezone.utc) - STEP
        rewound = QuotaRepository(ledger, clock=lambda: behind)
        try:
            rewound.availability(policies, {p.id: 1 for p in policies})
            clock_refused = False
        except QuotaPersistenceError:
            clock_refused = True
        with closing(sqlite3.connect(ledger)) as db:
            after = sorted(db.execute("SELECT id,state,inflight FROM reservations"))
        check(
            clock_refused and before == after,
            "13. a genuine backward clock step (55.754 ms) is refused; nothing changes",
        )
        check(
            not NETWORK_ATTEMPTS and "litellm" not in sys.modules and "openai" not in sys.modules,
            "14. no network attempt and no provider SDK loaded",
        )
        service.audit.drain()
        exposed = [metrics, json.dumps(released), lost.text, stored.text, json.dumps(interrupted)]
        for path in (ledger, store.path, settings.storage_database):
            for suffix in ("", "-wal"):
                if Path(path + suffix).exists():
                    exposed.append(Path(path + suffix).read_bytes().decode("latin-1"))
        joined = "\n".join(exposed)
        check(
            not any(
                secret in joined
                for secret in (
                    PROMPT,
                    GATEWAY_KEY,
                    STORAGE_KEY,
                    SENTINEL,
                    "synthetic-credential",
                    "demo-account",
                    str(work),
                )
            )
            and ANSWER not in "\n".join(exposed[4:]),  # stored only encrypted
            "15. no prompt, answer, key, credential, account or failure detail exposed",
        )
        print("reliability_offline: PASS")
    finally:
        shutil.rmtree(work)  # only the directory this run created


if __name__ == "__main__":
    sys.exit(main())
