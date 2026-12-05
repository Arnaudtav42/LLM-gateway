"""M08.3 operator diagnostics and safe UNKNOWN recovery (offline, synthetic data only)."""

import base64
import hashlib
import io
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from zerocost_gateway import doctor
from zerocost_gateway.audit import delivery
from zerocost_gateway.audit.store import AuditStore
from zerocost_gateway.diagnostics import checks
from zerocost_gateway.domain.contracts import CompletionRequest, TokenUsage
from zerocost_gateway.domain.errors import (
    AuditError,
    QuotaPersistenceError,
    QuotaRecoveryRefused,
)
from zerocost_gateway.quotas import admin as quota_admin
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage.config import open_protected_store
from zerocost_gateway.storage.crypto import CATEGORIES
from zerocost_gateway.storage.payload import StoredCompletion


def encode(raw):
    return "zgk1_" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


STORAGE_KEY, OTHER_STORAGE_KEY = encode(bytes(range(32))), encode(bytes(range(100, 132)))
SECRET_TEXT = "SYNTHETIC-DOCTOR-CONTENT-7c1d"
USAGE = TokenUsage(prompt_tokens=7, completion_tokens=5, total_tokens=12)
CANARIES = (
    "gateway-test-secret",
    STORAGE_KEY,
    "TEST_PROVIDER_KEY",
    "synthetic-test-evidence",
    "example-account",
    "example-credential",
    "legacy-requests",
    "legacy-tokens",
    SECRET_TEXT,
)


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


@pytest.fixture
def live(verified_settings, base):
    """The synthetic legacy LIVE configuration, with its ledger under ``base``."""
    return verified_settings.model_copy(update={"quota_database": str(base / "quota.sqlite3")})


def report_for(settings, now=None, **options):
    return checks.run(settings, now=now, **options)


def check(report, check_id):
    matches = [item for item in report["checks"] if item["id"] == check_id]
    assert len(matches) == 1, [item["id"] for item in report["checks"]]
    return matches[0]


def durable(directory):
    """Database and WAL bytes; SQLite readers may only touch ``-shm`` read marks."""
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(Path(directory).rglob("*.sqlite3*"))
        if not p.name.endswith("-shm")
    }


def unchanged(before, after):
    empty = hashlib.sha256(b"").hexdigest()
    return all(after.get(name) == digest for name, digest in before.items()) and all(
        digest == empty for name, digest in after.items() if name not in before
    )


def limits_of(settings):
    return limits_from(settings)


def request():
    return CompletionRequest(
        model="example-model", messages=[{"role": "user", "content": "x"}], max_tokens=16
    )


def ledger(settings, clock=None, **options):
    if clock is not None:
        options["clock"] = clock
    return QuotaRepository(settings.quota_database, **options)


def demand(limits):
    amounts = {"REQUESTS": 1, "TOKENS": 400, "CONCURRENT_REQUESTS": 1}
    return {item.id: amounts[item.metric] for item in limits}


def reserve(repo, limits):
    return repo.reserve(limits, demand(limits), uuid.uuid4().hex)


def committed(repo, limits):
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, USAGE)
    return rid


def unknown(repo, limits, inflight=True):
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, None, unknown=True, inflight=inflight)
    return rid


def policy_file(base, limits):
    path = base / "policy.yaml"
    path.write_text(yaml.safe_dump({"quota_limits": limits}))
    return str(path)


def concurrent_limits(scope="legacy", requests=10):
    return [
        {
            "id": f"{scope}-requests",
            "scope_id": scope,
            "metric": "REQUESTS",
            "capacity": requests,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
        },
        {
            "id": f"{scope}-tokens",
            "scope_id": scope,
            "metric": "TOKENS",
            "capacity": 1_000_000,
            "window": {
                "type": "fixed",
                "duration_seconds": 86400,
                "anchor": "2026-01-01T00:00:00+00:00",
            },
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": True,
            "enabled": True,
        },
        {
            "id": f"{scope}-slots",
            "scope_id": scope,
            "metric": "CONCURRENT_REQUESTS",
            "capacity": 4,
            "window": {"type": "concurrent"},
            "accounting_basis": "reserved_maximum",
            "source": "local",
            "enabled": True,
        },
    ]


@pytest.fixture
def slots(live, base):
    """LIVE settings whose policy has rolling, fixed and concurrent limits."""
    return live.model_copy(update={"quota_policy_file": policy_file(base, concurrent_limits())})


def populate(store, count=1):
    principal = store.keys.principal_for_authenticated_bearer("gateway-test-secret")
    for index in range(count):
        fingerprint = store.keys.fingerprint(principal, "exact_cache", f"p-{index}".encode())
        payload = StoredCompletion(content=f"{SECRET_TEXT}-{index}", finish_reason="stop")
        store.put(principal, "exact_cache", fingerprint, "example-model", payload)


def limits_from(settings):
    data = yaml.safe_load(Path(settings.quota_policy_file).read_text())
    return tuple(QuotaLimit.model_validate(item) for item in data["quota_limits"])


# --- doctor: read-only guarantees ---------------------------------------------------------


def test_mock_diagnostic_is_healthy_and_creates_nothing(base, monkeypatch):
    monkeypatch.chdir(base)
    settings = Settings(_env_file=None, gateway_api_key=SecretStr("gateway-test-secret"))
    report = report_for(settings)
    assert report["summary"]["status"] == "OK" and report["read_only"] is True
    assert check(report, "quota.applicability")["status"] == "NOT_APPLICABLE"
    assert check(report, "storage.protected_store")["status"] == "DISABLED"
    assert check(report, "audit.configuration")["status"] == "NOT_APPLICABLE"
    assert list(base.iterdir()) == []  # no quota database, data directory or sidecar


def test_missing_ledger_is_reported_and_never_created(live, base):
    report = report_for(live)
    item = check(report, "quota.ledger")
    assert item["status"] == "WARNING" and item["details"] == {"exists": False}
    assert not any(base.glob("quota.sqlite3*")) and not (base / ".quota-locks").exists()


def test_doctor_leaves_a_v4_ledger_with_expired_lease_and_orphan_unchanged(live, base):
    limits = limits_of(live)
    start = datetime.now(timezone.utc) - timedelta(minutes=20)
    repo = ledger(live, Clock(start))
    committed(repo, limits)
    reserve(repo, limits)  # lease of 300 s, expired by now
    orphan = reserve(repo, limits)
    repo.dispatch(orphan)  # no execution lock: an orphan
    before = durable(base)
    with closing(sqlite3.connect(live.quota_database)) as db:
        states = sorted(db.execute("SELECT id,state,inflight,expires FROM reservations"))
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    report = report_for(live)
    reservations = check(report, "quota.reservations")
    assert reservations["status"] == "WARNING"
    assert reservations["details"]["expired_leases"] == 1
    assert "1 DISPATCHED without a running local worker" in reservations["summary"]
    assert check(report, "quota.ledger")["details"]["integrity_ok"] is True
    assert unchanged(before, durable(base))
    with closing(sqlite3.connect(live.quota_database)) as db:
        assert sorted(db.execute("SELECT id,state,inflight,expires FROM reservations")) == states
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4  # no migration
    assert not (base / ".quota-locks" / orphan).exists()  # no lock file created


def test_doctor_never_delivers_cleans_or_activates_audit(live, base):
    audited = live.model_copy(
        update={"audit_enabled": True, "audit_database": str(base / "audit" / "audit.sqlite3")}
    )
    limits = limits_of(live)
    clock = Clock(datetime.now(timezone.utc) - timedelta(days=40))
    repo = ledger(audited, clock, audit=True)
    committed(repo, limits)
    store = AuditStore(
        audited.audit_database,
        quota_database=audited.quota_database,
        clock=lambda: clock().timestamp(),
    )
    delivery.drain(audited.quota_database, store)
    clock.now += timedelta(days=39)
    committed(repo, limits)  # pending, not delivered
    before = durable(base)
    report = report_for(audited)
    assert check(report, "audit.outbox")["details"]["pending_events"] == 3
    assert check(report, "audit.retention")["status"] == "WARNING"  # expired, not removed
    assert unchanged(before, durable(base))
    with closing(sqlite3.connect(audited.quota_database)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert db.execute("SELECT count(*) FROM audit_outbox").fetchone()[0] == 3


def test_doctor_and_quota_admin_load_no_provider_credential_or_network_code(live, base):
    limits = limits_of(live)
    unknown(ledger(live), limits)
    env = {
        "PATH": "/usr/bin:/bin",
        "ZEROCOST_EXECUTION_MODE": "live",
        "ZEROCOST_LIVE_INFERENCE_ENABLED": "true",
        "ZEROCOST_QUOTA_POLICY_FILE": live.quota_policy_file,
        "ZEROCOST_QUOTA_DATABASE": live.quota_database,
        "ZEROCOST_QUOTA_SCOPE_IDS": '["legacy"]',
        "ZEROCOST_QUOTA_SCOPES_VERIFIED": "true",
        "ZEROCOST_GATEWAY_API_KEY": "gateway-test-secret",
        "ZEROCOST_PUBLIC_MODEL": "example-model",
        "ZEROCOST_PROVIDER_ID": "groq",
        "ZEROCOST_CREDENTIAL_ENV": "TEST_PROVIDER_KEY",
        "TEST_PROVIDER_KEY": "provider-secret-canary",
    }
    script = (
        "import socket, sys\n"
        "def no(*a, **k): raise SystemExit('network')\n"
        "socket.socket.connect = no; socket.create_connection = no; socket.getaddrinfo = no\n"
        "from zerocost_gateway import doctor\n"
        "from zerocost_gateway.quotas import admin\n"
        "code = doctor.main(['--json'])\n"
        "admin.main(['unresolved'])\n"
        "bad = sorted(m for m in sys.modules if m.startswith(('zerocost_gateway.providers',"
        " 'zerocost_gateway.credentials', 'zerocost_gateway.security.credentials',"
        " 'zerocost_gateway.core', 'litellm', 'httpx', 'openai')))\n"
        "print('MODULES', bad, code)\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr
    assert "MODULES [] " in result.stdout
    assert "provider-secret-canary" not in result.stdout + result.stderr


def test_doctor_never_cleans_or_decrypts_protected_storage(live, base):
    settings = live.model_copy(
        update={
            "storage_enabled": True,
            "storage_key": SecretStr(STORAGE_KEY),
            "storage_database": str(base / "store" / "protected.sqlite3"),
        }
    )
    created = int(datetime.now(timezone.utc).timestamp()) - 100_000
    store = open_protected_store(settings, clock=lambda: created)
    populate(store)
    before = durable(base)
    item = check(report_for(settings), "storage.protected_store")
    assert item["status"] == "WARNING" and item["details"]["expired_pending_cleanup"] == 1
    assert item["details"]["key_binding"] == "verified"
    assert unchanged(before, durable(base))
    assert open_protected_store(settings, read_only=True).stats()["entries"]["exact_cache"] == 1


# --- configuration and evidence -----------------------------------------------------------


def test_valid_live_configuration_and_recorded_evidence(live):
    report = report_for(live)
    assert check(report, "configuration.mode")["status"] == "OK"
    evidence = check(report, "evidence.example-model")
    assert evidence["status"] == "OK" and evidence["basis"] == "recorded_evidence"
    assert evidence["details"]["authorization"] == "authorized"
    assert evidence["details"]["expires_at"].endswith("+00:00")
    provider = check(report, "evidence.provider_side")
    assert (provider["status"], provider["basis"]) == ("NOT_VERIFIED", "not_verified")
    # Never a locally verified billing claim: evidence is recorded or attested, not proven.
    assert all(
        item["basis"] != "local_fact"
        for item in report["checks"]
        if item["component"] == "evidence"
    )


def test_owner_attested_evidence_is_labelled_as_attested(owner_settings, base):
    settings = owner_settings.model_copy(update={"quota_database": str(base / "q.sqlite3")})
    evidence = check(report_for(settings), "evidence.example-model")
    assert evidence["basis"] == "owner_attested"
    assert "loopback" in evidence["details"]["evaluated_as"]


def test_expired_and_expiring_evidence(live):
    now = datetime.now(timezone.utc)
    expired = live.model_copy(
        update={
            "verified_at": now - timedelta(days=2),
            "verification_expires_at": now - timedelta(hours=1),
        }
    )
    item = check(report_for(expired), "evidence.example-model")
    assert item["status"] == "ERROR" and item["details"]["validity_state"] == "expired"
    assert item["details"]["authorization"] == "refused:billing_evidence_expired"
    assert "never renews" in item["action"] and item["details"]["expires_at_in"].endswith("ago")
    expiring = live.model_copy(
        update={
            "verified_at": now - timedelta(days=9),
            "verification_expires_at": now + timedelta(days=1),
        }
    )
    item = check(report_for(expiring), "evidence.example-model")
    assert (item["status"], item["details"]["validity_state"]) == ("WARNING", "expiring")


def test_missing_target_and_missing_storage_configuration(live):
    no_target = live.model_copy(update={"public_model": "", "provider_id": ""})
    assert check(report_for(no_target), "evidence.targets")["status"] == "ERROR"
    no_key = live.model_copy(
        update={
            "storage_enabled": True,
            "storage_database": str(Path(live.quota_database).parent / "s" / "p.sqlite3"),
        }
    )
    item = check(report_for(no_key), "storage.protected_store")
    assert item["status"] == "ERROR" and "storage_key_invalid" in item["summary"]


def test_registry_targets_are_evaluated_by_the_authoritative_guard(live, base, registry_data):
    now = datetime.now(timezone.utc)
    registry_data["verification_evidence"][1]["expires_at"] = (
        now - timedelta(minutes=1)
    ).isoformat()
    registry_data["verification_evidence"][1]["verified_at"] = (now - timedelta(days=1)).isoformat()
    path = base / "registry.yaml"
    path.write_text(yaml.safe_dump(registry_data))
    settings = live.model_copy(
        update={"registry_file": str(path), "quota_policy_file": None, "public_model": ""}
    )
    report = report_for(settings)
    assert check(report, "configuration.registry")["status"] == "OK"
    assert check(report, "evidence.g-one")["details"]["authorization"] == "authorized"
    assert check(report, "evidence.g-two")["status"] == "ERROR"
    assert check(report, "quota.ledger")["status"] == "WARNING"  # not created


def test_contradictory_and_invalid_configuration(base):
    contradictory = Settings(
        _env_file=None,
        execution_mode="mock",
        live_inference_enabled=True,
        quota_database=str(base / "q.sqlite3"),
    )
    item = check(report_for(contradictory), "configuration.mode")
    assert item["status"] == "ERROR" and "ZEROCOST_LIVE_INFERENCE_ENABLED" in item["summary"]
    out = io.StringIO()
    code = doctor.main(
        ["--json"],
        settings_factory=lambda: Settings(_env_file=None, max_output_tokens="CANARY-VALUE-123"),
        out=out,
    )
    report = json.loads(out.getvalue())
    assert code == doctor.EXIT_ERROR
    assert check(report, "configuration.settings")["details"]["invalid_settings"] == [
        "ZEROCOST_MAX_OUTPUT_TOKENS"
    ]
    assert "CANARY-VALUE-123" not in out.getvalue()


def test_disabled_features_are_reported_as_disabled(live, base):
    limits = limits_of(live)
    committed(ledger(live), limits)
    report = report_for(live)
    assert check(report, "storage.protected_store")["status"] == "DISABLED"
    assert check(report, "audit.configuration")["status"] == "DISABLED"


# --- quota diagnostics --------------------------------------------------------------------


def test_available_quota_with_rolling_and_fixed_renewal(live, base):
    slots = live.model_copy(
        update={"quota_policy_file": policy_file(base, concurrent_limits(requests=2))}
    )
    limits = limits_from(slots)
    start = datetime.now(timezone.utc) - timedelta(minutes=10)
    clock = Clock(start)
    repo = ledger(slots, clock)
    committed(repo, limits)
    clock.now += timedelta(minutes=5)
    committed(repo, limits)  # REQUESTS: 2 of 2 used -> exhausted
    before = durable(Path(slots.quota_database).parent)
    item = check(report_for(slots), "quota.example-model")
    assert item["status"] == "WARNING" and "REQUESTS" in item["summary"]
    by_metric = {entry["metric"]: entry for entry in item["details"]["limits"]}
    requests = by_metric["REQUESTS"]
    assert (requests["committed"], requests["remaining"], requests["available"]) == (2, 0, False)
    assert requests["earliest_release_at"] == (start + timedelta(hours=1)).isoformat()
    assert requests["full_release_at"] == (start + timedelta(minutes=65)).isoformat()
    assert "no single reset" in requests["renewal"]
    tokens = by_metric["TOKENS"]
    assert tokens["committed"] == 24 and tokens["window_reset_at"].endswith("+00:00")
    assert tokens["window_reset_at_in_seconds"] > 0
    assert "in-flight" in by_metric["CONCURRENT_REQUESTS"]["renewal"]
    assert unchanged(before, durable(Path(slots.quota_database).parent))


def test_unknown_charges_and_concurrent_slots_are_distinguished(slots):
    limits = limits_from(slots)
    repo = ledger(slots)
    committed(repo, limits)
    unknown(repo, limits, inflight=True)
    report = report_for(slots)
    by_metric = {
        entry["metric"]: entry
        for entry in check(report, "quota.example-model")["details"]["limits"]
    }
    assert (by_metric["REQUESTS"]["committed"], by_metric["REQUESTS"]["conservative_unknown"]) == (
        1,
        1,
    )
    assert by_metric["TOKENS"]["conservative_unknown"] == 400  # the reserved estimate
    assert by_metric["CONCURRENT_REQUESTS"]["in_flight_reserved"] == 1  # the held slot
    reservations = check(report, "quota.reservations")
    assert reservations["details"]["unknown_with_concurrent_slot"] == 1
    assert "release-slot" in reservations["action"]


def test_cooldowns_and_clock_rollback_are_reported(live):
    limits = limits_of(live)
    repo = ledger(live)
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, USAGE, retry_after=600)
    report = report_for(live)
    cooldowns = check(report, "quota.cooldowns")
    assert cooldowns["status"] == "WARNING" and cooldowns["details"]["scope_cooldowns"] == 1
    assert 0 < cooldowns["details"]["latest_cooldown_until_in_seconds"] <= 600
    past = report_for(live, now=datetime.now(timezone.utc) - timedelta(hours=1))
    assert check(past, "quota.ledger")["status"] == "ERROR"
    assert "clock" in check(past, "quota.ledger")["summary"]


# --- protected storage and audit ----------------------------------------------------------


def storage_settings(live, base, **changes):
    return live.model_copy(
        update={
            "storage_enabled": True,
            "storage_key": SecretStr(STORAGE_KEY),
            "storage_database": str(base / "store" / "protected.sqlite3"),
            **changes,
        }
    )


def test_protected_storage_valid_wrong_key_unsafe_and_missing(live, base):
    settings = storage_settings(live, base, cache_enabled=True, cache_consent=True)
    missing = check(report_for(settings), "storage.protected_store")
    assert missing["status"] == "WARNING" and not (base / "store").exists()
    open_protected_store(settings)
    ok = check(report_for(settings), "storage.protected_store")
    assert ok["status"] == "OK" and set(ok["details"]["entries"]) == set(CATEGORIES)
    wrong = storage_settings(live, base, storage_key=SecretStr(OTHER_STORAGE_KEY))
    item = check(report_for(wrong), "storage.protected_store")
    assert item["status"] == "ERROR" and "key_mismatch" in item["summary"]
    os.chmod(base / "store", 0o750)
    assert stat.S_IMODE(os.lstat(base / "store").st_mode) == 0o750
    item = check(report_for(settings), "storage.protected_store")
    assert item["status"] == "ERROR" and "unsafe_permissions" in item["summary"]
    assert stat.S_IMODE(os.lstat(base / "store").st_mode) == 0o750  # never repaired


def audited_settings(live, base, **changes):
    return live.model_copy(
        update={
            "audit_enabled": True,
            "audit_database": str(base / "audit" / "audit.sqlite3"),
            **changes,
        }
    )


def test_audit_pending_backpressure_and_destination_states(live, base):
    settings = audited_settings(live, base, audit_outbox_max_events=100)
    limits = limits_of(live)
    repo = ledger(settings, audit=True, audit_capacity=100)
    missing = check(report_for(settings), "audit.destination")
    assert missing["status"] == "WARNING" and not (base / "audit").exists()
    from zerocost_gateway.domain.errors import AuditBackpressureError

    with pytest.raises(AuditBackpressureError):
        for _ in range(40):
            committed(repo, limits)  # until admission is refused
    report = report_for(settings)
    item = check(report, "audit.outbox")
    assert item["status"] == "ERROR" and "audit_backpressure" in item["summary"]
    assert "audit.admin drain" in item["action"]
    AuditStore(settings.audit_database, quota_database=settings.quota_database)
    os.chmod(base / "audit", 0o750)
    item = check(report_for(settings), "audit.destination")
    assert item["status"] == "ERROR" and "audit unavailable" in item["summary"]
    os.chmod(base / "audit", 0o700)
    full = audited_settings(live, base, audit_max_events=1000)
    store = AuditStore(full.audit_database, quota_database=full.quota_database, max_events=40)
    delivery.drain(full.quota_database, store)
    destination = check(report_for(full), "audit.destination")
    assert destination["status"] == "OK"
    outbox_item = check(report_for(full), "audit.outbox")
    assert outbox_item["details"]["last_delivery_failure"] == "destination_full"
    assert outbox_item["status"] == "ERROR"
    small = audited_settings(live, base, audit_max_events=1000)
    with closing(sqlite3.connect(small.audit_database)) as db:
        stored = db.execute("SELECT count(*) FROM events").fetchone()[0]
    assert stored == 40


def test_audit_destination_saturation_and_incomplete_coverage(live, base):
    settings = audited_settings(live, base, audit_max_events=1000)
    limits = limits_of(live)
    repo = ledger(settings, audit=True)
    unknown(repo, limits)
    store = AuditStore(settings.audit_database, quota_database=settings.quota_database)
    delivery.drain(settings.quota_database, store)
    repo.deactivate_audit(accept_uncovered_unknown=True)
    ledger(settings, audit=True)
    delivery.drain(settings.quota_database, store)
    coverage = check(report_for(settings), "audit.coverage")
    assert coverage["status"] == "WARNING" and "incomplete" in coverage["summary"]
    assert [p["epoch"] for p in coverage["details"]["periods"]] == [1, 2]
    with closing(sqlite3.connect(settings.audit_database)) as db:
        for _ in range(1000):
            db.execute(
                "INSERT INTO events SELECT lower(hex(randomblob(16))),source_seq,ledger_id,version,"
                "epoch,occurred,kind,reservation_id,from_state,to_state,reason,inflight,"
                "quantities,detail,delivered,late,retain_until FROM events LIMIT 1"
            )
        db.commit()
    destination = check(report_for(settings), "audit.destination")
    assert destination["status"] == "ERROR" and "destination full" in destination["summary"]
    assert "never delete" in destination["action"]


def test_disabled_configuration_on_an_active_ledger_is_an_error(live, base):
    ledger(audited_settings(live, base), audit=True)
    item = check(report_for(live), "audit.configuration")
    assert item["status"] == "ERROR" and "active_on_ledger" in item["summary"]


def test_doctor_output_discloses_no_secret_identifier_or_path(live, base, registry_data):
    limits = limits_of(live)
    repo = ledger(audited_settings(live, base), audit=True)
    unknown(repo, limits)
    settings = storage_settings(audited_settings(live, base), base)
    populate(open_protected_store(settings), count=2)
    for argv in (["--json"], []):
        out = io.StringIO()
        doctor.main(argv, settings_factory=lambda: settings, out=out)
        text = out.getvalue()
        for canary in (*CANARIES, str(base), "quota.sqlite3", "protected.sqlite3"):
            assert canary not in text, canary
        with closing(sqlite3.connect(settings.quota_database)) as db:
            for (rid,) in db.execute("SELECT id FROM reservations"):
                assert rid not in text  # reservation ids only in the recovery workflow


# --- output contract and exit codes -------------------------------------------------------


def test_json_contract_human_output_and_exit_codes(live, base, monkeypatch):
    out = io.StringIO()
    code = doctor.main(["--json"], settings_factory=lambda: live, out=out)
    report = json.loads(out.getvalue())
    assert set(report) == {
        "checks",
        "doctor_version",
        "generated_at",
        "label",
        "read_only",
        "summary",
    }
    assert report["doctor_version"] == 1 and report["generated_at"].endswith("+00:00")
    for item in report["checks"]:
        assert set(item) == {"id", "component", "status", "basis", "summary", "details", "action"}
        assert item["status"] in checks.STATUSES and item["basis"] in checks.BASES
    assert code == doctor.EXIT_WARNING  # the ledger does not exist yet
    human = io.StringIO()
    doctor.main([], settings_factory=lambda: live, out=human)
    assert "Overall: WARNING" in human.getvalue() and "WARN" in human.getvalue()
    healthy = Settings(
        _env_file=None, gateway_api_key=SecretStr("k" * 16), quota_database=str(base / "q.sqlite3")
    )
    assert doctor.main([], settings_factory=lambda: healthy, out=io.StringIO()) == doctor.EXIT_OK

    def broken(*args):
        raise RuntimeError("SECRET-INTERNAL-DETAIL")

    monkeypatch.setattr(checks, "_storage", broken)
    out = io.StringIO()
    assert (
        doctor.main(["--json"], settings_factory=lambda: healthy, out=out) == doctor.EXIT_INTERNAL
    )
    assert "SECRET-INTERNAL-DETAIL" not in out.getvalue()
    assert check(json.loads(out.getvalue()), "storage.internal_error")["status"] == "ERROR"
    with pytest.raises(SystemExit) as usage:
        doctor.main(["--unknown-flag"])
    assert usage.value.code == doctor.EXIT_USAGE


def test_diagnostic_output_is_bounded(live, base, registry_data):
    template = registry_data["targets"][0]
    evidence = registry_data["verification_evidence"][0]
    for index in range(checks.MAX_TARGETS + 6):
        registry_data["targets"].append(
            {**template, "id": f"extra-{index}", "public_model_alias": f"extra-{index}"}
        )
    path = base / "registry.yaml"
    path.write_text(yaml.safe_dump(registry_data))
    assert evidence["id"] == template["verification_evidence_id"]
    settings = live.model_copy(update={"registry_file": str(path), "quota_policy_file": None})
    report = report_for(settings)
    evidence_checks = [
        i
        for i in report["checks"]
        if i["id"].startswith("evidence.")
        and i["id"] not in {"evidence.provider_side", "evidence.targets"}
    ]
    assert len(evidence_checks) == checks.MAX_TARGETS
    assert "not shown" in check(report, "evidence.targets")["summary"]


# --- recovery -----------------------------------------------------------------------------


def admin(settings, *argv, clock=None):
    parser = quota_admin._parser()
    options = {} if clock is None else {"clock": clock}
    return quota_admin.run(parser.parse_args(list(argv)), settings, **options)


def availability(settings, limits):
    repo = QuotaRepository(settings.quota_database, read_only=True)
    return {
        item["metric"]: (item["used"], item["reserved"], item["unknown"])
        for item in repo.availability(limits, demand(limits))
    }


def rows(settings):
    with closing(sqlite3.connect(settings.quota_database)) as db:
        return sorted(db.execute("SELECT id,state,inflight,ended FROM reservations")), sorted(
            db.execute("SELECT * FROM entries")
        )


def test_unresolved_and_preview_are_read_only(slots, base):
    limits = limits_from(slots)
    repo = ledger(slots)
    target = unknown(repo, limits)
    before = durable(base)
    locks = sorted(p.name for p in (base / ".quota-locks").iterdir())
    listing = admin(slots, "unresolved")
    assert listing["count"] == 1 and listing["reservations"][0]["reservation_id"] == target
    assert listing["reservations"][0]["created"].endswith("+00:00")
    preview = admin(slots, "preview", "--reservation", target)
    assert preview["operation"] == "release-slot" and preview["permitted_now"] is True
    assert preview["expected_change"]["state"] == "UNKNOWN (unchanged)"
    assert {item["limit"]: item["reserved"] for item in preview["remains_charged"]} == demand(
        limits
    )
    assert "no durable audit event" in preview["audit"]
    assert unchanged(before, durable(base))
    assert sorted(p.name for p in (base / ".quota-locks").iterdir()) == locks  # none created
    assert rows(slots)[0][0][2] == 1


def test_recovery_refuses_unconfirmed_invalid_and_ineligible_requests(slots):
    limits = limits_from(slots)
    repo = ledger(slots)
    done = committed(repo, limits)
    no_slot = unknown(repo, limits, inflight=False)
    target = unknown(repo, limits)
    snapshot = rows(slots)
    cases = [
        (("release-slot", "--reservation", target, "--confirm", "yes"), "not_confirmed"),
        (
            ("release-slot", "--reservation", "XYZ", "--confirm", quota_admin.TERMINAL_PHRASE),
            "invalid_reservation_id",
        ),
        (
            ("release-slot", "--reservation", "0" * 32, "--confirm", quota_admin.TERMINAL_PHRASE),
            "not_found",
        ),
        (
            ("release-slot", "--reservation", done, "--confirm", quota_admin.TERMINAL_PHRASE),
            "not_unknown",
        ),
        (
            ("release-slot", "--reservation", no_slot, "--confirm", quota_admin.TERMINAL_PHRASE),
            "no_concurrent_slot",
        ),
        (("recover-orphans", "--confirm", "yes"), "not_confirmed"),
        (("preview", "--reservation", "not-an-id"), "invalid_reservation_id"),
    ]
    for argv, reason in cases:
        with pytest.raises(QuotaRecoveryRefused) as refused:
            admin(slots, *argv)
        assert refused.value.reason == reason, argv
    assert rows(slots) == snapshot


def test_active_work_is_never_recovered(slots):
    limits = limits_from(slots)
    repo = ledger(slots)
    target = unknown(repo, limits)
    running = reserve(repo, limits)
    with repo.execution_lock(running):  # a gateway worker is executing this request
        repo.dispatch(running)
        snapshot = rows(slots)
        preview = admin(slots, "preview", "--reservation", target)
        assert (preview["permitted_now"], preview["refusal"]) == (False, "gateway_active")
        with pytest.raises(QuotaRecoveryRefused) as refused:
            admin(
                slots,
                "release-slot",
                "--reservation",
                target,
                "--confirm",
                quota_admin.TERMINAL_PHRASE,
            )
        assert refused.value.reason == "gateway_active"
        admin(slots, "recover-orphans", "--confirm", quota_admin.ORPHANS_PHRASE)
        assert rows(slots) == snapshot  # the running dispatch is not touched
        running_preview = admin(slots, "preview", "--reservation", running)
        assert running_preview["refusal"] == "in_progress"
    with repo.execution_lock(target):  # its own worker still holds the lock
        with pytest.raises(QuotaRecoveryRefused) as refused:
            repo.release_concurrent_marker(target)
        assert refused.value.reason in {"in_progress", "gateway_active"}


def test_valid_recovery_releases_only_the_slot_and_keeps_charges(slots):
    limits = limits_from(slots)
    repo = ledger(slots)
    target = unknown(repo, limits)
    other = unknown(repo, limits)
    before = availability(slots, limits)
    entries_before = rows(slots)[1]
    result = admin(
        slots, "release-slot", "--reservation", target, "--confirm", quota_admin.TERMINAL_PHRASE
    )
    assert result["state"] == "UNKNOWN" and result["concurrent_slot"] is False
    after = availability(slots, limits)
    assert after["REQUESTS"] == before["REQUESTS"] and after["TOKENS"] == before["TOKENS"]
    assert after["CONCURRENT_REQUESTS"][1] == before["CONCURRENT_REQUESTS"][1] - 1
    reservations, entries = rows(slots)
    assert entries == entries_before  # amounts untouched, nothing consumed or zeroed
    states = {rid: (state, inflight) for rid, state, inflight, _ in reservations}
    assert states[target] == ("UNKNOWN", 0) and states[other] == ("UNKNOWN", 1)
    with pytest.raises(QuotaRecoveryRefused) as again:  # repetition cannot reset anything
        admin(
            slots, "release-slot", "--reservation", target, "--confirm", quota_admin.TERMINAL_PHRASE
        )
    assert again.value.reason == "no_concurrent_slot"
    assert availability(slots, limits) == after


def test_concurrent_recovery_succeeds_exactly_once(slots):
    limits = limits_from(slots)
    target = unknown(ledger(slots), limits)
    outcomes, barrier = [], threading.Barrier(6)

    def attempt():
        barrier.wait()
        try:
            QuotaRepository(slots.quota_database).release_concurrent_marker(target)
            outcomes.append("released")
        except QuotaRecoveryRefused as exc:
            outcomes.append(exc.reason)
        except QuotaPersistenceError:
            outcomes.append("busy")

    threads = [threading.Thread(target=attempt) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("released") == 1
    assert set(outcomes) - {"released"} <= {"no_concurrent_slot", "in_progress", "busy"}


def test_recovery_records_its_audit_event_and_respects_claims(slots, base):
    settings = audited_settings(slots, base)
    limits = limits_from(settings)
    repo = ledger(settings, audit=True)
    target = unknown(repo, limits)
    orphan = reserve(repo, limits)
    repo.dispatch(orphan)
    with closing(sqlite3.connect(settings.quota_database)) as db:
        pending, claims = outbox.pressure(db)
    assert "same transaction" in admin(settings, "preview", "--reservation", target)["audit"]
    admin(settings, "recover-orphans", "--confirm", quota_admin.ORPHANS_PHRASE)
    admin(
        settings, "release-slot", "--reservation", target, "--confirm", quota_admin.TERMINAL_PHRASE
    )
    with closing(sqlite3.connect(settings.quota_database)) as db:
        events = [
            (kind, rid)
            for kind, rid in db.execute("SELECT kind,reservation_id FROM audit_outbox ORDER BY seq")
        ][-2:]
        after_pending, after_claims = outbox.pressure(db)
        state = db.execute(
            "SELECT state,inflight FROM reservations WHERE id=?", (target,)
        ).fetchone()
    assert events == [("reservation_unknown", orphan), ("concurrent_marker_cleared", target)]
    assert after_pending + after_claims <= pending + claims  # only claimed room was used
    assert state == ("UNKNOWN", 0)


def test_failed_recovery_leaves_accounting_unchanged(slots, monkeypatch):
    limits = limits_from(slots)
    repo = ledger(slots)
    target = unknown(repo, limits)
    snapshot = rows(slots)

    def fail(self, reservation_id):
        raise OSError("disk failure")

    monkeypatch.setattr(QuotaRepository, "execution_lock", fail)
    with pytest.raises(QuotaPersistenceError):
        admin(
            slots, "release-slot", "--reservation", target, "--confirm", quota_admin.TERMINAL_PHRASE
        )
    assert rows(slots) == snapshot


def test_recovery_refuses_missing_and_unsupported_ledgers(slots, base):
    with pytest.raises(QuotaRecoveryRefused) as missing:
        admin(slots, "unresolved")
    assert missing.value.reason == "ledger_missing" and not Path(slots.quota_database).exists()
    with closing(sqlite3.connect(slots.quota_database)) as db:
        db.execute("PRAGMA user_version=3")
    with pytest.raises(QuotaRecoveryRefused) as old:
        admin(slots, "recover-orphans", "--confirm", quota_admin.ORPHANS_PHRASE)
    assert old.value.reason == "ledger_schema_unsupported"


def test_quota_admin_cli_errors_are_sanitized(slots, monkeypatch, capsys):
    for name, value in {
        "ZEROCOST_QUOTA_DATABASE": slots.quota_database,
    }.items():
        monkeypatch.setenv(name, value)
    assert quota_admin.main(["preview", "--reservation", "0" * 32]) == quota_admin.EXIT_ERROR
    captured = capsys.readouterr()
    assert "quota_recovery_refused (ledger_missing)" in captured.err
    assert slots.quota_database not in captured.err + captured.out


def test_open_only_audit_store_refuses_a_shared_directory(live, base):
    """The doctor and the audit CLI apply the gateway's own directory rule (M08.3)."""
    settings = audited_settings(live, base)
    AuditStore(settings.audit_database, quota_database=settings.quota_database)
    os.chmod(base / "audit", 0o750)
    assert stat.S_IMODE(os.lstat(base / "audit").st_mode) == 0o750
    for options in ({"read_only": True}, {"create": False}):
        with pytest.raises(AuditError) as refused:
            AuditStore(settings.audit_database, quota_database=settings.quota_database, **options)
        assert refused.value.reason == "unsafe_permissions"
    assert stat.S_IMODE(os.lstat(base / "audit").st_mode) == 0o750  # never repaired


ROOT = Path(__file__).resolve().parents[2]


def test_offline_example_demonstrates_every_step(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "doctor_offline.py")],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "doctor_offline: PASS" in result.stdout
    for step in range(1, 16):
        assert f"ok  {step}." in result.stdout
    refused = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "doctor_offline.py")],
        env={"PATH": "/usr/bin:/bin", "ZEROCOST_EXECUTION_MODE": "live"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
    )
    assert refused.returncode != 0 and "ZEROCOST_" in refused.stdout + refused.stderr
