"""M08.3 offline demonstration: read-only operator diagnostics and safe slot recovery.

Synthetic configuration, synthetic keys and temporary databases only. No provider, no
credential and no network: sockets and DNS are blocked, and the demonstration checks that
no provider or credential module was imported.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/doctor_offline.py

It refuses to run if any ZEROCOST_* variable is set. All files live in a new temporary
directory that is removed at the end.
"""

import base64
import hashlib
import io
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

ATTEMPTS = []


def block_network():
    def forbidden(*args, **kwargs):
        ATTEMPTS.append(1)
        raise RuntimeError("network access is not allowed in this offline demonstration")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    socket.getaddrinfo = forbidden


GATEWAY_KEY = "synthetic-doctor-gateway-key"
STORAGE_KEY = "zgk1_" + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
ALIAS = "demo-model"
CONTENT = "SYNTHETIC-DOCTOR-COMPLETION"
TERMINAL = "CONFIRMED_TERMINAL_PROVIDER_REQUEST"


def settings_for(work, **changes):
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
            "accounting_basis": basis,
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity, window, basis in (
            ("REQUESTS", 3, {"type": "rolling", "duration_seconds": 3600}, "actual"),
            ("TOKENS", 100000, {"type": "calendar_day", "timezone": "UTC"}, "actual"),
            ("CONCURRENT_REQUESTS", 4, {"type": "concurrent"}, "reserved_maximum"),
        )
    ]
    policy.write_text(json.dumps({"quota_limits": limits}))  # JSON is valid YAML
    values = {
        "gateway_api_key": SecretStr(GATEWAY_KEY),
        "execution_mode": "live",
        "live_inference_enabled": True,
        "public_model": ALIAS,
        "provider_id": "groq",
        "provider_model": "groq/openai/gpt-oss-20b",
        "account_id": "demo-account",
        "credential_id": "demo-credential",
        "credential_env": "SYNTHETIC_DEMO_PROVIDER_KEY",
        "target_authorized": True,
        "model_approved": True,
        "legacy_pricing_verified": True,
        "legacy_context_window": 4096,
        "legacy_verified_account_id": "demo-account",
        "legacy_verified_credential_id": "demo-credential",
        "legacy_verified_provider_model": "groq/openai/gpt-oss-20b",
        "verification_source": "provider_verified",
        "account_eligibility": "verified",
        "billing_policy": "free_only",
        "billing_protection": "verified",
        "owner_evidence_reference": "synthetic-demo-evidence-only",
        "verification_reference": "https://console.groq.com/docs/rate-limits",
        "verified_at": now - timedelta(minutes=5),
        "verification_expires_at": now + timedelta(days=1),
        "quota_policy_file": str(policy),
        "quota_database": str(work / "quotas.sqlite3"),
        "quota_scope_ids": ("demo-scope",),
        "quota_scopes_verified": True,
        "audit_enabled": True,
        "audit_database": str(work / "audit" / "audit.sqlite3"),
        "storage_enabled": True,
        "storage_key": SecretStr(STORAGE_KEY),
        "storage_database": str(work / "store" / "protected.sqlite3"),
    }
    values.update(changes)
    return Settings(_env_file=None, **values)


def doctor_json(settings):
    from zerocost_gateway import doctor

    out = io.StringIO()
    code = doctor.main(["--json"], settings_factory=lambda: settings, out=out)
    return code, json.loads(out.getvalue()), out.getvalue()


def item(report, check_id):
    return next(check for check in report["checks"] if check["id"] == check_id)


def quota_admin(settings, *argv):
    from zerocost_gateway.quotas.admin import _parser, run

    return run(_parser().parse_args(list(argv)), settings)


def durable(directory):
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(directory).rglob("*.sqlite3*"))
        if not p.name.endswith("-shm")
    }


def check(condition, label):
    if not condition:
        raise SystemExit(f"doctor_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from pydantic import SecretStr

    from zerocost_gateway.audit import delivery
    from zerocost_gateway.audit.store import AuditStore
    from zerocost_gateway.domain.contracts import TokenUsage
    from zerocost_gateway.domain.errors import AuditBackpressureError
    from zerocost_gateway.quotas.manager import manager_for
    from zerocost_gateway.quotas.repository import QuotaRepository
    from zerocost_gateway.settings import Settings
    from zerocost_gateway.storage.config import open_protected_store
    from zerocost_gateway.storage.payload import StoredCompletion

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-doctor-")))
    outputs = []
    try:
        print("Read-only operator diagnostics (synthetic configuration, no provider)")
        mock = Settings(
            _env_file=None,
            gateway_api_key=SecretStr(GATEWAY_KEY),
            quota_database=str(work / "mock" / "quotas.sqlite3"),
        )
        code, report, text = doctor_json(mock)
        outputs.append(text)
        check(code == 0 and report["summary"]["status"] == "OK", "1. healthy MOCK diagnostic")
        check(
            not (work / "mock").exists() and list(work.iterdir()) == [],
            "2. the MOCK diagnostic created no quota database",
        )

        settings = settings_for(work)
        limits = manager_for(settings, None).limits  # the gateway's own startup creates it
        repo = QuotaRepository(settings.quota_database, audit=True)
        code, report, text = doctor_json(settings)
        outputs.append(text)
        evidence = item(report, f"evidence.{ALIAS}")
        check(
            item(report, "configuration.mode")["status"] == "OK"
            and evidence["details"]["authorization"] == "authorized"
            and evidence["basis"] == "recorded_evidence"
            and item(report, "evidence.provider_side")["status"] == "NOT_VERIFIED",
            "3. simulated LIVE configuration inspected (provider billing NOT_VERIFIED)",
        )
        now = datetime.now(timezone.utc)
        expired = settings_for(
            work,
            verified_at=now - timedelta(days=3),
            verification_expires_at=now - timedelta(hours=2),
        )
        _, report, text = doctor_json(expired)
        outputs.append(text)
        check(
            item(report, f"evidence.{ALIAS}")["details"]["authorization"]
            == "refused:billing_evidence_expired",
            "4. expired evidence identified (never renewed)",
        )

        demand = {"demo-requests": 1, "demo-tokens": 400, "demo-concurrent_requests": 1}
        usage = TokenUsage(prompt_tokens=7, completion_tokens=5, total_tokens=12)
        for _ in range(2):
            rid = repo.reserve(limits, demand, uuid.uuid4().hex)
            with repo.execution_lock(rid):
                repo.dispatch(rid)
                repo.finish(rid, limits, usage)
        timed_out = repo.reserve(limits, demand, uuid.uuid4().hex)
        with repo.execution_lock(timed_out):
            repo.dispatch(timed_out)
            repo.finish(timed_out, limits, None, unknown=True, inflight=True)
        _, report, text = doctor_json(settings)
        outputs.append(text)
        quota = item(report, f"quota.{ALIAS}")
        metrics = {entry["metric"]: entry for entry in quota["details"]["limits"]}
        check(
            quota["status"] == "WARNING" and metrics["REQUESTS"]["available"] is False,
            "5. local quota exhaustion identified (3 of 3 requests)",
        )
        check(
            (metrics["REQUESTS"]["committed"], metrics["REQUESTS"]["conservative_unknown"])
            == (2, 1)
            and metrics["TOKENS"]["committed"] == 24
            and metrics["TOKENS"]["conservative_unknown"] == 400,
            "6. UNKNOWN consumption distinguished from committed usage",
        )

        outbox = item(report, "audit.outbox")
        (work / "busy").mkdir()
        busy = settings_for(
            work / "busy",
            audit_outbox_max_events=100,
            storage_enabled=False,
            storage_key=None,
            storage_database=None,
        )
        busy_limits = manager_for(busy, None).limits
        busy_repo = QuotaRepository(busy.quota_database, audit=True, audit_capacity=100)
        refused = False
        try:
            for _ in range(60):  # each admitted-then-released request leaves 2 events
                busy_repo.release(busy_repo.reserve(busy_limits, demand, uuid.uuid4().hex))
        except AuditBackpressureError:
            refused = True
        _, busy_report, text = doctor_json(busy)
        outputs.append(text)
        check(
            outbox["details"]["pending_events"] > 0
            and refused
            and item(busy_report, "audit.outbox")["status"] == "ERROR"
            and "audit_backpressure" in item(busy_report, "audit.outbox")["summary"],
            "7. pending audit events and outbox backpressure reported",
        )

        store = open_protected_store(settings)
        principal = store.keys.principal_for_authenticated_bearer(GATEWAY_KEY)
        fingerprint = store.keys.fingerprint(principal, "exact_cache", b"demo")
        store.put(
            principal,
            "exact_cache",
            fingerprint,
            ALIAS,
            StoredCompletion(content=CONTENT, finish_reason="stop"),
        )
        _, report, text = doctor_json(settings)
        outputs.append(text)
        storage = item(report, "storage.protected_store")
        check(
            storage["status"] == "OK"
            and storage["details"]["key_binding"] == "verified"
            and storage["details"]["entries"]["exact_cache"] == 1
            and CONTENT not in text,
            "8. protected storage inspected read-only (key verified, nothing decrypted)",
        )

        before = durable(work)
        preview = quota_admin(settings, "preview", "--reservation", timed_out)
        recovery_output = json.dumps(preview)
        check(
            preview["operation"] == "release-slot"
            and preview["permitted_now"] is True
            and durable(work) == before,
            "9. the recovery preview changed nothing",
        )
        reader = QuotaRepository(settings.quota_database, read_only=True)
        charges_before = {
            e["metric"]: (e["used"], e["reserved"]) for e in reader.availability(limits, demand)
        }
        recovery_output += json.dumps(
            quota_admin(settings, "release-slot", "--reservation", timed_out, "--confirm", TERMINAL)
        )
        charges_after = {
            e["metric"]: (e["used"], e["reserved"]) for e in reader.availability(limits, demand)
        }
        check(
            charges_after["CONCURRENT_REQUESTS"][1] == charges_before["CONCURRENT_REQUESTS"][1] - 1,
            "10. explicit recovery released only the concurrent slot",
        )
        with closing(sqlite3.connect(settings.quota_database)) as db:
            state = db.execute(
                "SELECT state FROM reservations WHERE id=?", (timed_out,)
            ).fetchone()[0]
            events = [
                row
                for row in db.execute(
                    "SELECT kind,reservation_id FROM audit_outbox ORDER BY seq DESC LIMIT 1"
                )
            ]
        check(
            state == "UNKNOWN"
            and charges_after["REQUESTS"] == charges_before["REQUESTS"]
            and charges_after["TOKENS"] == charges_before["TOKENS"],
            "11. UNKNOWN consumption remains conservatively charged",
        )
        check(
            events == [("concurrent_marker_cleared", timed_out)],
            "12. the recovery audit event exists in the same ledger transaction",
        )
        audit_store = AuditStore(settings.audit_database, quota_database=settings.quota_database)
        delivery.drain(settings.quota_database, audit_store)

        code, report, text = doctor_json(settings)
        outputs.append(text)
        check(
            code in (0, 1, 2)
            and report["doctor_version"] == 1
            and all(
                set(c) == {"id", "component", "status", "basis", "summary", "details", "action"}
                for c in report["checks"]
            ),
            "13. machine-readable diagnostic output (stable JSON, documented exit code)",
        )
        doctor_text = "\n".join(outputs)
        everything = doctor_text + recovery_output  # the recovery workflow shows its own id
        secrets = (
            GATEWAY_KEY,
            STORAGE_KEY,
            "SYNTHETIC_DEMO_PROVIDER_KEY",
            "synthetic-demo-evidence-only",
            "demo-account",
            "demo-credential",
            CONTENT,
        )
        check(
            not any(secret in everything for secret in secrets)
            and str(work) not in everything
            and "demo-requests" not in doctor_text
            and timed_out not in doctor_text,
            "14. no secret, payload, identifier or path in the output",
        )
        loaded = [
            name
            for name in sys.modules
            if name.startswith(("zerocost_gateway.providers", "zerocost_gateway.credentials"))
            or name.split(".")[0] in {"litellm", "httpx", "openai"}
        ]
        check(not ATTEMPTS and not loaded, "15. no provider module and no network activity")
        print("doctor_offline: PASS")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
