"""M08.2: durable quota audit history (synthetic ledgers, clocks, keys and providers only)."""

import base64
import copy
import hashlib
import json
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import uuid
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from zerocost_gateway.audit import delivery
from zerocost_gateway.audit.admin import _parser
from zerocost_gateway.audit.admin import run as admin_run
from zerocost_gateway.audit.store import COLUMNS, AuditStore
from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage
from zerocost_gateway.domain.errors import (
    AuditBackpressureError,
    AuditError,
    AuditIntegrityError,
    LocalQuotaExhausted,
    QuotaPersistenceError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage.config import open_protected_store

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
DAY = timedelta(days=1)
USAGE = TokenUsage(12, 6, 18)
GATEWAY_KEY = "gateway-test-secret"  # the verified_settings gateway key
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
PROMPT = "SYNTHETIC-AUDIT-PROMPT-5e1d: say something."
ANSWER = "SYNTHETIC-AUDIT-ANSWER-a07c: observed text."
EXCEPTION_TEXT = "SYNTHETIC-AUDIT-EXCEPTION-3f9b private provider body"
STORAGE_KEY = "zgk1_" + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
ROOT = Path(__file__).resolve().parents[2]


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def timestamp(self):
        return self.now.timestamp()


def limit(ident, metric, capacity, window, scope="audit", **extra):
    return QuotaLimit.model_validate(
        {
            "id": ident,
            "scope_id": scope,
            "metric": metric,
            "capacity": capacity,
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
            "allow_estimates": metric == "TOKENS",
            **extra,
        }
    )


LIMITS = (
    limit("hour-requests", "REQUESTS", 1000, {"type": "rolling", "duration_seconds": 3600}),
    limit("day-tokens", "TOKENS", 1_000_000, {"type": "rolling", "duration_seconds": 86400}),
    limit("slots", "CONCURRENT_REQUESTS", 100, {"type": "concurrent"}),
)
MINUTE = {"type": "rolling", "duration_seconds": 60}
SHORT = (
    limit("minute-requests", "REQUESTS", 1000, MINUTE, scope="short"),
    limit("minute-tokens", "TOKENS", 1_000_000, MINUTE, scope="short"),
)


def demand(limits):
    amounts = {"REQUESTS": 1, "TOKENS": 400, "CONCURRENT_REQUESTS": 1}
    return {item.id: amounts[item.metric] for item in limits}


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


def ledger(base, clock, **options):
    return QuotaRepository(base / "quotas.sqlite3", clock=clock, **options)


def reserve(repo, limits=LIMITS):
    return repo.reserve(limits, demand(limits), uuid.uuid4().hex)


def committed(repo, limits=LIMITS):
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):  # held from dispatch to reconciliation, as the service does
        repo.dispatch(rid)
        repo.finish(rid, limits, USAGE)
    return rid


def unknown(repo, limits=LIMITS, inflight=True):
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, None, unknown=True, inflight=inflight)
    return rid


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def events(path):
    with closing(connect(path)) as db:
        if not outbox.has_schema(db):
            return []
        return [dict(row) for row in db.execute("SELECT * FROM audit_outbox ORDER BY seq")]


def kinds(path):
    return [(e["kind"], e["reason"]) for e in events(path)]


def version(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


LEDGER_TABLES = (
    "reservations",
    "entries",
    "definitions",
    "policy_revisions",
    "scope_revisions",
    "target_revisions",
    "evidence_revisions",
    "cooldowns",
    "target_cooldowns",
)


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            table: sorted(map(tuple, db.execute(f"SELECT * FROM {table}")))
            for table in LEDGER_TABLES
        }


def store_for(base, clock, **options):
    return AuditStore(
        base / "audit" / "audit.sqlite3",
        quota_database=str(base / "quotas.sqlite3"),
        clock=clock.timestamp,
        **options,
    )


def stored(store):
    with closing(sqlite3.connect(store.path)) as db:
        return db.execute("SELECT count(*) FROM events").fetchone()[0]


class Crash(BaseException):
    """A process crash at a chosen point (not an ordinary error)."""


# --- schema migration (v4 -> v5) ----------------------------------------------------------


def populated_v4(base, clock):
    repo = ledger(base, clock)
    rids = {"committed": committed(repo), "unknown": unknown(repo)}
    rids["released"] = reserve(repo)
    repo.release(rids["released"])
    rids["expired"] = reserve(repo)
    clock.now += timedelta(seconds=301)
    repo.recover()
    rid = reserve(repo)
    repo.dispatch(rid)
    repo.finish(rid, LIMITS, USAGE, retry_after=600)  # a scope cooldown row
    return repo, rids


def test_v4_ledger_migrates_atomically_preserving_every_row(base):
    clock = Clock()
    repo, _ = populated_v4(base, clock)
    path = base / "quotas.sqlite3"
    assert version(path) == 4 and events(path) == []
    rows, before = snapshot(path), repo.availability(LIMITS, demand(LIMITS))
    activated = ledger(base, clock, audit=True)
    assert version(path) == 5
    # Reservations, amounts, pins, scope/target fingerprints, evidence, cooldowns: unchanged.
    assert snapshot(path) == rows
    assert activated.availability(LIMITS, demand(LIMITS)) == before
    (event,) = events(path)
    assert (event["kind"], event["reason"], event["reservation_id"]) == (
        "coverage_started",
        "audit_activated",
        None,
    )
    detail = json.loads(event["detail"])
    assert detail["snapshot_not_history"] is True
    assert detail["existing_reservations"] == {
        "COMMITTED": 2,
        "UNKNOWN": 1,
        "RELEASED": 1,
        "EXPIRED": 1,
        "RESERVED": 0,
        "DISPATCHED": 0,
    }


def test_repeated_initialization_is_idempotent(base):
    clock = Clock()
    ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        first = db.execute("SELECT ledger_id,epoch,active FROM audit_state").fetchone()
    for options in ({"audit": True}, {"audit": None}, {"audit": True}):
        ledger(base, clock, **options)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT ledger_id,epoch,active FROM audit_state").fetchone() == first
    assert kinds(path) == [("coverage_started", "audit_activated")] and version(path) == 5


def test_concurrent_activation_is_safe(base):
    clock = Clock()
    populated_v4(base, clock)
    rows = snapshot(base / "quotas.sqlite3")
    errors = []

    def activate():
        try:
            ledger(base, clock, audit=True)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=activate) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    path = base / "quotas.sqlite3"
    assert kinds(path) == [("coverage_started", "audit_activated")]
    assert version(path) == 5 and snapshot(path) == rows


def test_failed_migration_rolls_back_completely(base, monkeypatch):
    clock = Clock()
    populated_v4(base, clock)
    path = base / "quotas.sqlite3"
    rows = snapshot(path)
    monkeypatch.setattr(outbox, "SCHEMA", (*outbox.SCHEMA, "INSERT INTO no_such_table VALUES(1)"))
    with pytest.raises(QuotaPersistenceError):
        ledger(base, clock, audit=True)
    assert version(path) == 4 and snapshot(path) == rows
    with closing(sqlite3.connect(path)) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert not names & {"audit_state", "audit_outbox", "audit_concurrent_marker_cleared"}
    monkeypatch.undo()
    clock.now += timedelta(seconds=601)  # after the fixture's scope cooldown
    committed(ledger(base, clock))  # the original database is still valid
    assert version(path) == 4


@pytest.mark.parametrize("future", [6, 99])
def test_unsupported_future_schema_is_refused(base, future):
    clock = Clock()
    ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA user_version={future}")
    rows = snapshot(path)
    for options in ({"audit": True}, {"audit": False}, {}):
        with pytest.raises(QuotaPersistenceError):
            ledger(base, clock, **options)
    assert version(path) == future and snapshot(path) == rows


def test_disabled_audit_never_migrates_and_refuses_an_active_ledger(base):
    clock = Clock()
    committed(ledger(base, clock, audit=False))
    path = base / "quotas.sqlite3"
    assert version(path) == 4 and events(path) == []
    ledger(base, clock, audit=True)
    with pytest.raises(AuditError) as refused:
        ledger(base, clock, audit=False)  # contradictory configuration
    assert refused.value.reason == "active_on_ledger"
    ledger(base, clock)  # trusted local tooling (M05 recovery) follows the ledger


def evidence_limit(verified_at, reference):
    return limit(
        "evidence-requests",
        "REQUESTS",
        1000,
        {"type": "rolling", "duration_seconds": 3600},
        source="provider_verified",
        source_reference=reference,
        verified_at=verified_at,
        expires_at=verified_at + 30 * DAY,
    )


def test_evidence_renewal_is_unchanged_on_an_audited_ledger(tmp_path):
    def run(directory, audit):
        directory.mkdir()
        clock = Clock()
        original = (evidence_limit(T0 - DAY, "https://example.invalid/first"), LIMITS[1])
        repo = QuotaRepository(directory / "q.sqlite3", clock=clock, audit=audit)
        committed(repo, original)
        clock.now += DAY
        renewed = (evidence_limit(T0, "https://example.invalid/second"), LIMITS[1])
        repo.cleanup(renewed)
        regressed = (evidence_limit(T0 - 2 * DAY, "https://example.invalid/old"), LIMITS[1])
        with pytest.raises(Exception) as refused:
            repo.cleanup(regressed)
        tables = snapshot(directory / "q.sqlite3")
        tables.pop("reservations")  # random ids differ between the two runs
        tables.pop("entries")
        return tables, type(refused.value), str(refused.value)

    assert run(tmp_path / "plain", None) == run(tmp_path / "audited", True)


# --- transactional capture ----------------------------------------------------------------


def test_every_lifecycle_transition_is_captured_and_agrees_with_the_ledger(base):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    rids = {"committed": committed(repo)}
    rids["released"] = reserve(repo)
    repo.release(rids["released"])
    repo.release(rids["released"])  # already released: no change, no event
    rids["expired"] = reserve(repo)
    clock.now += timedelta(seconds=301)
    repo.recover()
    rids["unknown"] = unknown(repo)
    rids["orphan"] = reserve(repo)
    repo.dispatch(rids["orphan"])
    QuotaRepository(path, clock=clock).recover()  # the M05 recovery command (audit=None)
    rids["missing"] = reserve(repo, SHORT)
    repo.dispatch(rids["missing"])
    repo.finish(rids["missing"], SHORT, None)  # actual token limits, no provider usage
    repo.finish(rids["orphan"], LIMITS, USAGE)  # a late reconciliation of an UNKNOWN row
    by_reservation = {}
    for event in events(path):
        by_reservation.setdefault(event["reservation_id"], []).append(
            (event["kind"], event["reason"], event["from_state"], event["to_state"])
        )
    assert by_reservation[None] == [("coverage_started", "audit_activated", None, None)]
    created = ("reservation_created", "admitted", None, "RESERVED")
    dispatched = ("reservation_dispatched", "dispatched", "RESERVED", "DISPATCHED")
    assert by_reservation[rids["committed"]] == [
        created,
        dispatched,
        ("reservation_committed", "usage_reconciled", "DISPATCHED", "COMMITTED"),
    ]
    assert by_reservation[rids["released"]] == [
        created,
        ("reservation_released", "released_before_dispatch", "RESERVED", "RELEASED"),
    ]
    assert by_reservation[rids["expired"]] == [
        created,
        ("reservation_expired", "lease_expired", "RESERVED", "EXPIRED"),
    ]
    assert by_reservation[rids["unknown"]] == [
        created,
        dispatched,
        ("reservation_unknown", "outcome_uncertain", "DISPATCHED", "UNKNOWN"),
    ]
    assert by_reservation[rids["orphan"]] == [
        created,
        dispatched,
        ("reservation_unknown", "orphan_recovered", "DISPATCHED", "UNKNOWN"),
        ("reservation_committed", "late_reconciliation", "UNKNOWN", "COMMITTED"),
    ]
    assert by_reservation[rids["missing"]][-1] == (
        "reservation_unknown",
        "usage_missing",
        "DISPATCHED",
        "UNKNOWN",
    )
    with closing(sqlite3.connect(path)) as db:
        states = dict(db.execute("SELECT id,state FROM reservations"))
    for rid, transitions in by_reservation.items():
        if rid is not None:
            assert transitions[-1][3] == states[rid]  # the last event is the ledger state


def test_quantities_distinguish_estimates_confirmed_usage_and_unknown(base):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    done, uncertain = committed(repo), unknown(repo)
    recorded = {(e["reservation_id"], e["kind"]): e for e in events(path)}
    created = json.loads(recorded[(done, "reservation_created")]["quantities"])
    assert {item["limit"]: item["reserved"] for item in created} == demand(LIMITS)
    assert all(item["consumed"] is None for item in created)
    final = recorded[(done, "reservation_committed")]
    charged = {item["limit"]: item for item in json.loads(final["quantities"])}
    assert charged["day-tokens"]["consumed"] == 18 and charged["day-tokens"]["basis"] == "actual"
    assert json.loads(final["detail"]) == {
        "provider_usage": {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
    }
    lost = recorded[(uncertain, "reservation_unknown")]
    assert lost["detail"] is None and lost["inflight"] == 1  # no confirmed usage at all
    assert all(item["consumed"] is None for item in json.loads(lost["quantities"]))
    with closing(sqlite3.connect(path)) as db:
        ledger_amounts = dict(
            db.execute("SELECT limit_id,reserved FROM entries WHERE reservation_id=?", (uncertain,))
        )
    assert {i["limit"]: i["reserved"] for i in json.loads(lost["quantities"])} == ledger_amounts


def test_refused_and_rolled_back_transactions_produce_no_event(base, monkeypatch):
    clock = Clock()
    hour = {"type": "rolling", "duration_seconds": 3600}
    tight = (
        limit("one-request", "REQUESTS", 1, hour, scope="tight"),
        limit("tight-tokens", "TOKENS", 1_000_000, hour, scope="tight"),
    )
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    committed(repo, tight)
    before = events(path)
    with pytest.raises(LocalQuotaExhausted):
        reserve(repo, tight)
    assert events(path) == before
    original = repo._connect

    class FailingCommit:
        def __init__(self, conn):
            self.conn = conn

        def __getattr__(self, name):
            return getattr(self.conn, name)

        def commit(self):
            raise sqlite3.OperationalError("synthetic disk failure")

    monkeypatch.setattr(repo, "_connect", lambda: FailingCommit(original()))
    rows = snapshot(path)
    with pytest.raises(QuotaPersistenceError):
        reserve(repo)
    monkeypatch.undo()
    assert events(path) == before and snapshot(path) == rows


def test_pruning_keeps_unknown_history_beyond_the_operational_window(base):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    done, uncertain = committed(repo, SHORT), unknown(repo, SHORT, inflight=True)
    clock.now += timedelta(minutes=2)
    assert repo.cleanup(SHORT) == 2
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM reservations").fetchone()[0] == 0
    pruned = {e["reservation_id"]: e for e in events(path) if e["kind"] == "reservation_pruned"}
    assert pruned[uncertain]["from_state"] == "UNKNOWN" and pruned[uncertain]["to_state"] is None
    assert pruned[done]["from_state"] == "COMMITTED"
    store = store_for(base, clock)
    assert delivery.drain(path, store, max_events=1000)["failure"] is None
    history = store.history(reservation_id=uncertain)
    assert [e["kind"] for e in reversed(history)] == [
        "reservation_created",
        "reservation_dispatched",
        "reservation_unknown",
        "reservation_pruned",
    ]
    final = history[0]["quantities"]
    assert {i["limit"]: i["reserved"] for i in final} == demand(SHORT)


def manual_marker_clear(path, rid):
    """The documented M05 procedure, step 5 (raw SQL, all gateway processes stopped)."""
    with closing(sqlite3.connect(Path(path).as_uri() + "?mode=rw", uri=True, timeout=3)) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute(
            "UPDATE reservations SET inflight=0 WHERE id=? AND state='UNKNOWN' AND inflight=1",
            (rid,),
        ).rowcount
        db.commit()
    return changed


def test_documented_manual_concurrent_marker_clear_is_captured(base):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    rid = unknown(repo)
    with closing(sqlite3.connect(path)) as db:
        _, claims_before = outbox.pressure(db)
    assert manual_marker_clear(path, rid) == 1
    event = events(path)[-1]
    assert (event["kind"], event["reason"], event["reservation_id"], event["inflight"]) == (
        "concurrent_marker_cleared",
        "manual_marker_clear",
        rid,
        0,
    )
    with closing(sqlite3.connect(path)) as db:
        _, claims_after = outbox.pressure(db)
        state = db.execute("SELECT state FROM reservations WHERE id=?", (rid,)).fetchone()[0]
    assert claims_after == claims_before - 1 and state == "UNKNOWN"  # usage untouched
    # Not audited while coverage is off.
    delivery.drain(path, store_for(base, clock))
    with pytest.raises(AuditError) as refused:
        repo.deactivate_audit()
    assert refused.value.reason == "deactivation_unknown_reservations"
    assert repo.deactivate_audit(accept_uncovered_unknown=True) is True
    other = unknown(repo)
    count = len(events(path))
    assert manual_marker_clear(path, other) == 1 and len(events(path)) == count


# --- delivery -----------------------------------------------------------------------------


def test_pending_events_survive_restart_and_are_delivered_once(base):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    committed(repo)
    pending = events(path)
    ledger(base, clock, audit=True)  # a gateway restart
    assert events(path) == pending
    store = store_for(base, clock)
    first = delivery.drain(path, store)
    assert first == {"delivered": len(pending), "failure": None, "pending_events": 0}
    assert delivery.drain(path, store) == {"delivered": 0, "failure": None, "pending_events": 0}
    assert stored(store) == len(pending)
    assert {e["event_id"] for e in store.export(limit=100)} == {e["event_id"] for e in pending}


def test_destination_failure_keeps_every_event_and_is_reported(base, monkeypatch):
    clock = Clock()
    repo = ledger(base, clock, audit=True)
    path = base / "quotas.sqlite3"
    committed(repo)
    pending = events(path)
    store = store_for(base, clock)

    def unavailable(*args, **kwargs):
        raise AuditError("destination_unavailable")

    monkeypatch.setattr(store, "insert", unavailable)
    result = delivery.drain(path, store)
    assert result["delivered"] == 0 and result["failure"] == "destination_unavailable"
    assert events(path) == pending and stored(store) == 0
    status = delivery.ledger_status(path)
    assert status["last_failure_reason"] == "destination_unavailable"
    assert status["pending_events"] == len(pending)


def test_crash_before_destination_commit_is_recoverable(base, monkeypatch):
    clock = Clock()
    path = base / "quotas.sqlite3"
    committed(ledger(base, clock, audit=True))
    pending = events(path)
    store = store_for(base, clock)
    original = AuditStore._transaction

    def crash_before_commit(self, operation, *, write):
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            operation(conn)
            raise Crash()

    monkeypatch.setattr(AuditStore, "_transaction", crash_before_commit)
    with pytest.raises(Crash):
        delivery.drain(path, store)
    monkeypatch.setattr(AuditStore, "_transaction", original)
    assert stored(store) == 0 and events(path) == pending
    assert delivery.drain(path, store)["delivered"] == len(pending) and stored(store) == len(
        pending
    )


def test_crash_after_destination_commit_before_acknowledgment_creates_no_duplicate(
    base, monkeypatch
):
    clock = Clock()
    path = base / "quotas.sqlite3"
    committed(ledger(base, clock, audit=True))
    pending = events(path)
    store = store_for(base, clock)

    def crash(*args, **kwargs):
        raise Crash()

    monkeypatch.setattr(delivery, "_acknowledge", crash)
    with pytest.raises(Crash):
        delivery.drain(path, store)
    monkeypatch.undo()
    assert stored(store) == len(pending) and events(path) == pending  # committed, not acked
    again = delivery.drain(path, store)
    assert again == {"delivered": len(pending), "failure": None, "pending_events": 0}
    assert stored(store) == len(pending)  # identical re-delivery ignored


def test_conflicting_duplicate_identity_is_an_integrity_failure(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    committed(repo)
    store = store_for(base, clock)
    delivery.drain(path, store)
    original = store.export(limit=10)[0]
    count = stored(store)
    assert events(path) == []
    with closing(sqlite3.connect(path)) as db:  # a corrupted or tampered outbox row
        db.execute(
            "INSERT INTO audit_outbox(event_id,version,epoch,occurred,kind,reason) "
            "VALUES(?,1,1,0,'reservation_released','released_before_dispatch')",
            (original["event_id"],),
        )
        db.commit()
    committed(repo)
    pending = events(path)
    result = delivery.drain(path, store)
    assert result["failure"] == "integrity_conflict" and result["delivered"] == 0
    assert stored(store) == count and events(path) == pending  # nothing overwritten or acked
    assert store.export(limit=10)[0] == original
    row = dict(pending[0])
    with pytest.raises(AuditIntegrityError):
        store.insert(delivery.ledger_status(path)["ledger_id"], [row])


HOUR = {"type": "rolling", "duration_seconds": 3600}
BIG = (
    limit("big-requests", "REQUESTS", 100_000, HOUR, scope="big"),
    limit("big-tokens", "TOKENS", 100_000_000, HOUR, scope="big"),
)


def test_concurrent_ledger_activity_and_concurrent_drains_stay_exact(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    ledger(base, clock, audit=True)
    errors = []

    def work():
        try:
            repo = ledger(base, clock, audit=True)
            for _ in range(40):
                committed(repo, BIG)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with closing(sqlite3.connect(path)) as db:
        assert (
            db.execute("SELECT count(*) FROM reservations WHERE state='COMMITTED'").fetchone()[0]
            == 160
        )
    total = len(events(path))
    assert total == 1 + 3 * 160
    stores = [store_for(base, clock), store_for(base, clock)]
    results = []
    drains = [
        threading.Thread(
            target=lambda s=s: results.append(delivery.drain(path, s, max_events=1000))
        )
        for s in stores
    ]
    for thread in drains:
        thread.start()
    for thread in drains:
        thread.join()
    for _ in range(3):  # a busy destination is reported, then drained by a later call
        delivery.drain(path, stores[0], max_events=1000)
    assert events(path) == [] and stored(stores[0]) == total
    with closing(sqlite3.connect(stores[0].path)) as db:
        assert db.execute("SELECT count(DISTINCT event_id) FROM events").fetchone()[0] == total


# --- retention and historical coverage ----------------------------------------------------


def test_retention_cleanup_removes_only_expired_history(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    committed(repo)
    store = store_for(base, clock, retention_seconds=30 * 86400)
    delivery.drain(path, store)
    early = stored(store)
    clock.now += 20 * DAY
    committed(repo)
    delivery.drain(path, store)
    total = stored(store)
    clock.now += 9 * DAY  # 29 days after the first delivery
    assert store.expired_count() == 0 and store.cleanup() == 0
    clock.now += 2 * DAY  # 31 days after the first delivery
    assert store.expired_count() == early - 1  # the coverage boundary event is kept
    assert store.cleanup() == early - 1 and stored(store) == total - early + 1
    kept = store.export(limit=100)
    assert kept[0]["kind"] == "coverage_started"
    assert all(e["occurred"] >= (T0 + 20 * DAY).isoformat() for e in kept[1:])
    coverage = store.coverage()
    assert coverage["history_removed_through"] is not None
    assert coverage["history_removed_through"] < (T0 + 20 * DAY).isoformat()


def test_late_delivery_is_kept_one_full_period_and_flagged(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    committed(ledger(base, clock, audit=True))
    clock.now += 40 * DAY  # the destination was unavailable for 40 days
    store = store_for(base, clock, retention_seconds=30 * 86400)
    delivery.drain(path, store)
    exported = store.export(limit=100)
    assert all(e["late"] for e in exported)
    assert all(e["retain_until"] == (T0 + 70 * DAY).isoformat() for e in exported)
    clock.now += DAY
    assert store.cleanup() == 0
    clock.now += 30 * DAY
    assert store.cleanup() == len(exported) - 1  # all but the coverage boundary


def test_undelivered_events_are_never_discarded_by_any_cleanup(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    committed(repo, SHORT)
    pending = {e["event_id"] for e in events(path)}
    clock.now += 400 * DAY
    store = store_for(base, clock, retention_seconds=86400)
    assert store.cleanup() == 0
    repo.cleanup(SHORT)  # operational pruning adds a pruned event; nothing is removed
    assert pending <= {e["event_id"] for e in events(path)}


def test_coverage_boundary_is_recorded_without_fabricated_history(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    before = ledger(base, clock)
    old_unknown = unknown(before, SHORT, inflight=False)
    committed(before)
    ledger(base, clock, audit=True)
    assert [e["reservation_id"] for e in events(path)] == [None]  # snapshot only, no import
    repo = ledger(base, clock)
    delivery.drain(path, store_for(base, clock))
    assert repo.deactivate_audit(accept_uncovered_unknown=True) is True
    assert repo.deactivate_audit() is False
    unaudited = committed(repo)
    assert all(e["reservation_id"] != unaudited for e in events(path))
    ledger(base, clock, audit=True)
    clock.now += timedelta(minutes=2)
    repo.cleanup(SHORT)  # the pre-coverage UNKNOWN row is pruned under coverage: observed
    store = store_for(base, clock)
    delivery.drain(path, store)
    recorded = store.export(limit=100)
    assert [(e["kind"], e["epoch"]) for e in recorded if e["reservation_id"] is None] == [
        ("coverage_started", 1),
        ("coverage_ended", 1),
        ("coverage_started", 2),
    ]
    first, second = store.coverage()["periods"]
    assert (first["follows_uncovered_gap"], first["ended_complete"]) == (False, False)
    assert (second["follows_uncovered_gap"], second["ended"]) == (True, None)
    pruned = [e for e in recorded if e["reservation_id"] == old_unknown]
    assert [(e["kind"], e["from_state"]) for e in pruned] == [("reservation_pruned", "UNKNOWN")]


# --- capacity and backpressure ------------------------------------------------------------


def test_outbox_capacity_refuses_only_new_reservations(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True, audit_capacity=12)
    for _ in range(3):
        committed(repo)  # 1 + 3 x 3 = 10 pending events
    rows = snapshot(path)
    with pytest.raises(AuditBackpressureError):
        reserve(repo)
    assert snapshot(path) == rows and len(events(path)) == 10


def test_mandatory_reconciliation_proceeds_while_the_outbox_is_full(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True, audit_capacity=16)
    dispatched = []
    with ExitStack() as in_flight:  # three provider calls in progress
        for _ in range(3):
            rid = reserve(repo)
            in_flight.enter_context(repo.execution_lock(rid))
            repo.dispatch(rid)
            dispatched.append(rid)
        with pytest.raises(AuditBackpressureError):  # 7 pending + 9 claimed = 16
            reserve(repo)
        repo.finish(dispatched[0], LIMITS, USAGE)
        repo.finish(dispatched[1], LIMITS, None, unknown=True, inflight=True)
        repo.finish(dispatched[2], LIMITS, USAGE)
    with closing(sqlite3.connect(path)) as db:
        states = sorted(state for (state,) in db.execute("SELECT state FROM reservations"))
        pending, claims = outbox.pressure(db)
    assert states == ["COMMITTED", "COMMITTED", "UNKNOWN"]
    assert pending == 10 and pending + claims <= 16  # bounded, nothing lost


def test_pruning_is_deferred_when_the_outbox_has_no_room(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    for _ in range(3):
        committed(repo, SHORT)
    repo.audit_capacity = len(events(path))  # the outbox is now exactly full
    clock.now += timedelta(minutes=2)
    assert repo.cleanup(SHORT) == 0  # no free room: pruning is deferred
    delivery.drain(path, store_for(base, clock))
    assert repo.cleanup(SHORT) == 3
    assert [e["kind"] for e in events(path)] == ["reservation_pruned"] * 3


def test_destination_capacity_stops_delivery_without_loss_or_deletion(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    for _ in range(3):
        committed(repo)
    total = len(events(path))
    store = store_for(base, clock, max_events=4)
    result = delivery.drain(path, store)
    assert result == {"delivered": 4, "failure": "destination_full", "pending_events": total - 4}
    assert stored(store) == 4 and store.cleanup() == 0 and stored(store) == 4
    assert delivery.ledger_status(path)["last_failure_reason"] == "destination_full"


class Upstream:
    def __init__(self, error=None):
        self.error, self.calls = error, 0

    async def complete(self, request, target, credential):
        self.calls += 1
        if self.error:
            raise self.error
        return CompletionResult("chatcmpl-audit", 1, ANSWER, "stop", USAGE)


def body(model="example-model", prompt=PROMPT):
    return {"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 16}


def audited(settings, base, **changes):
    return settings.model_copy(
        update={
            "audit_enabled": True,
            "audit_database": str(base / "audit" / "audit.sqlite3"),
            **changes,
        }
    )


def test_backpressure_refuses_before_dispatch_and_recovers_after_delivery(
    verified_settings, base, monkeypatch
):
    settings = audited(verified_settings, base)
    upstream = Upstream()
    service = CompletionService(settings, upstream, lambda ref: "synthetic-secret")
    service.audit.startup()
    service._get_quota_manager().repository.audit_capacity = 10

    def unavailable(*args, **kwargs):
        raise AuditError("destination_unavailable")

    monkeypatch.setattr(AuditStore, "insert", unavailable)
    with TestClient(create_app(settings, service)) as client:
        responses = [
            client.post("/v1/chat/completions", headers=AUTH, json=body(prompt=f"p{i}"))
            for i in range(3)
        ]
        assert [r.status_code for r in responses] == [200, 200, 503]
        assert responses[2].json()["error"]["code"] == "audit_backpressure"
        assert upstream.calls == 2  # no dispatch, no retry for the refused request
        assert service.audit.drain()["failure"] == "destination_unavailable"
        monkeypatch.undo()
        assert service.audit.drain()["failure"] is None
        after = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="later"))
        metrics = client.get("/metrics", headers=AUTH).text
    assert after.status_code == 200 and upstream.calls == 3
    assert "zerocost_audit_backpressure_refusals_total 1" in metrics
    assert 'zerocost_audit_delivery_failures_total{reason="destination_unavailable"}' in metrics


def fallback_registry(registry_data):
    data = copy.deepcopy(registry_data)
    for model in data["models"]:
        model["context_window"] = 4096
    data["routing_profiles"] = [
        {
            "id": "balanced",
            "strategy": "balanced",
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["m-one", "o-one"]],
            "weights": {"priority": 1},
        }
    ]
    for target in data["targets"]:
        target["priority"] = {"m-one": 90, "o-one": 80}.get(target["id"], 10)
    data["virtual_models"] = [
        {
            "id": "auto-free",
            "routing_profile_id": "balanced",
            "target_ids": ["m-one", "o-one"],
            "enabled": True,
        }
    ]
    return Registry(GatewayConfig.model_validate(data))


def test_audit_backpressure_never_causes_fallback_or_provider_retry(
    registry_data, verified_settings, base
):
    settings = audited(verified_settings, base)
    providers = {"m-one": Upstream(), "o-one": Upstream()}
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-secret",
        registry=fallback_registry(registry_data),
        provider_factory=lambda target, model: providers[target.id],
    )
    service._get_quota_manager().repository.audit_capacity = 1
    with TestClient(create_app(settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body("auto-free"))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "audit_backpressure"
    assert providers["m-one"].calls == providers["o-one"].calls == 0


def test_audit_operations_never_reset_quota_usage(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    committed(repo)
    unknown(repo)
    rows, usage = snapshot(path), repo.availability(LIMITS, demand(LIMITS))
    store = store_for(base, clock)
    delivery.drain(path, store)
    clock.now += 400 * DAY
    store.cleanup()
    clock.now -= 400 * DAY
    repo.deactivate_audit(accept_uncovered_unknown=True)
    assert snapshot(path) == rows and repo.availability(LIMITS, demand(LIMITS)) == usage


# --- privacy and mode isolation -----------------------------------------------------------


def files_bytes(directory):
    return b"".join(
        path.read_bytes() for path in sorted(Path(directory).rglob("*")) if path.is_file()
    )


def test_audit_records_contain_no_sensitive_payload(verified_settings, base):
    settings = audited(verified_settings, base)
    for error in (None, RuntimeError(EXCEPTION_TEXT)):
        service = CompletionService(settings, Upstream(error), lambda ref: "synthetic-secret")
        with TestClient(create_app(settings, service)) as client:
            client.post("/v1/chat/completions", headers=AUTH, json=body())
    rows = json.dumps(events(settings.quota_database))
    store = AuditStore(settings.audit_database, quota_database=settings.quota_database)
    delivery.drain(settings.quota_database, store)
    exported = store.export(limit=1000)
    raw = files_bytes(base / "audit")
    forbidden = (
        PROMPT,
        ANSWER,
        EXCEPTION_TEXT,
        GATEWAY_KEY,
        "synthetic-secret",
        "example-account",
        "example-credential",
        "example-model",
        "gpt-oss",
        "TEST_PROVIDER_KEY",
        str(base),
    )
    for text in forbidden:
        assert text not in rows and text.encode() not in raw
        assert text not in json.dumps(exported)
    assert {e["kind"] for e in exported} >= {"reservation_committed", "reservation_unknown"}
    for event in exported:
        assert set(event) == set(COLUMNS)
        for item in event["quantities"] or ():
            assert set(item) <= {"limit", "reserved", "consumed", "metric", "basis"}
        assert set(event["detail"] or {}) <= {
            "provider_usage",
            "snapshot_not_history",
            "follows_uncovered_gap",
            "existing_reservations",
            "coverage_complete",
            "uncovered_unknown_reservations",
            "uncovered_concurrent_markers",
        }
    assert oct(os.stat(base / "audit").st_mode & 0o777) == oct(0o700)
    assert oct(os.stat(settings.audit_database).st_mode & 0o777) == oct(0o600)


@pytest.mark.parametrize("mode", ["mock", "replay"])
def test_audit_is_refused_in_offline_modes(base, mode):
    settings = Settings(
        _env_file=None,
        execution_mode=mode,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        quota_database=str(base / "never.sqlite3"),
        audit_enabled=True,
        audit_database=str(base / "audit" / "audit.sqlite3"),
    )
    with pytest.raises(ExecutionModeConfigurationError):
        build_service(settings)
    assert sorted(os.listdir(base)) == []


def test_disabled_audit_creates_nothing_and_offline_modes_open_no_ledger(verified_settings, base):
    service = build_service(verified_settings)
    assert service.audit is None
    path = verified_settings.quota_database
    assert version(path) == 4 and events(path) == []
    assert not (base / "audit").exists()
    mock = Settings(
        _env_file=None,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        quota_database=str(base / "mock-never.sqlite3"),
    )
    with TestClient(create_app(mock)) as client:
        client.post("/v1/chat/completions", headers=AUTH, json=body("mock-text"))
    assert not (base / "mock-never.sqlite3").exists()


def test_cache_hit_creates_no_audit_event(verified_settings, base):
    settings = audited(
        verified_settings,
        base,
        cache_enabled=True,
        cache_consent=True,
        storage_enabled=True,
        storage_database=str(base / "store" / "protected.sqlite3"),
        storage_key=SecretStr(STORAGE_KEY),
    )
    upstream = Upstream()
    service = CompletionService(
        settings, upstream, lambda ref: "x", store=open_protected_store(settings)
    )
    with TestClient(create_app(settings, service)) as client:
        miss = client.post("/v1/chat/completions", headers=AUTH, json=body())
        recorded = len(events(settings.quota_database))
        hit = client.post("/v1/chat/completions", headers=AUTH, json=body())
    assert miss.headers["x-zerocost-cache"] == "miss" and hit.headers["x-zerocost-cache"] == "hit"
    assert len(events(settings.quota_database)) == recorded and upstream.calls == 1


def test_metrics_scraping_does_not_mutate_audit_history(verified_settings, base):
    settings = audited(verified_settings, base)
    service = build_service(settings)
    service.provider, service.resolver = Upstream(), (lambda ref: "x")
    with TestClient(create_app(settings, service)) as client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        service.audit.drain()
        before = (events(settings.quota_database), service.audit.store.export(limit=100))
        metrics = client.get("/metrics", headers=AUTH).text
        after = (events(settings.quota_database), service.audit.store.export(limit=100))
    assert before == after
    assert "zerocost_audit_events_delivered_total" in metrics
    assert "zerocost_audit_outbox_pending 0" in metrics


def test_unsafe_paths_and_foreign_databases_are_refused(base):
    clock = Clock()
    ledger(base, clock, audit=True)
    quota = str(base / "quotas.sqlite3")

    def refused(path, **options):
        with pytest.raises(AuditError) as error:
            AuditStore(path, quota_database=quota, **options)
        return error.value.reason

    assert refused("relative/audit.sqlite3") == "unsafe_path"
    assert refused(str(base / "audit" / "audit.db")) == "unsafe_path"
    assert refused(quota) == "path_collision"
    assert refused(quota + "-wal") == "unsafe_path"
    protected = base / "store" / "protected.sqlite3"
    assert refused(str(protected), storage_database=str(protected)) == "path_collision"
    os.mkdir(base / "foreign", 0o700)
    copy_of_ledger = base / "foreign" / "copy.sqlite3"
    copy_of_ledger.write_bytes((base / "quotas.sqlite3").read_bytes())
    os.chmod(copy_of_ledger, 0o600)
    assert refused(str(copy_of_ledger)) == "foreign_database"
    store_settings = Settings(
        _env_file=None,
        storage_enabled=True,
        storage_database=str(protected),
        storage_key=SecretStr(STORAGE_KEY),
        quota_database=quota,
    )
    open_protected_store(store_settings)
    assert refused(str(protected)) == "foreign_database"
    # The mode given to mkdir is filtered by the caller's umask (0077 makes 0750 a private
    # 0700): set the fixture's permissions explicitly and check them before relying on them.
    shared = base / "shared"
    os.mkdir(shared, 0o700)
    os.chmod(shared, 0o750)
    assert stat.S_IMODE(os.lstat(shared).st_mode) == 0o750
    assert refused(str(shared / "audit.sqlite3")) == "unsafe_permissions"
    assert stat.S_IMODE(os.lstat(shared).st_mode) == 0o750  # refused, never repaired
    assert list(shared.iterdir()) == []  # nothing created
    os.chmod(shared, 0o700)  # an actually private directory is accepted
    private = AuditStore(shared / "audit.sqlite3", quota_database=quota)
    assert stat.S_IMODE(os.lstat(private.path).st_mode) == 0o600
    os.symlink(base / "foreign", base / "link")
    assert refused(str(base / "link" / "audit.sqlite3")) == "unsafe_path"
    future = store_for(base, clock)
    with closing(sqlite3.connect(future.path)) as db:
        db.execute("PRAGMA user_version=2")
    assert refused(future.path) == "unsupported_schema"


def test_contradictory_audit_configuration_is_refused(verified_settings, base):
    for changes in (
        {"audit_enabled": True},
        {"audit_enabled": True, "audit_database": "audit.sqlite3"},
        {"audit_enabled": True, "audit_database": verified_settings.quota_database},
    ):
        with pytest.raises(ExecutionModeConfigurationError):
            build_service(verified_settings.model_copy(update=changes))
    build_service(audited(verified_settings, base))
    with pytest.raises(AuditError) as refused:  # auditing active: disabling needs deactivate
        build_service(verified_settings)
    assert refused.value.reason == "active_on_ledger"


# --- CLI ----------------------------------------------------------------------------------


def cli_settings(base, **changes):
    values = {
        "quota_database": str(base / "quotas.sqlite3"),
        "audit_database": str(base / "audit" / "audit.sqlite3"),
        **changes,
    }
    return Settings(_env_file=None, **values)


def admin(settings, *argv):
    from io import StringIO

    out = StringIO()
    result = admin_run(_parser().parse_args(list(argv)), settings, out=out)
    return result, out.getvalue()


def durable_bytes(base):
    """Database and WAL bytes (SQLite readers may update ``-shm`` read marks only)."""
    files = [p for p in sorted(base.rglob("*.sqlite3*")) if not p.name.endswith("-shm")]
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def unchanged(before, after):
    empty = hashlib.sha256(b"").hexdigest()
    return all(after.get(name) == digest for name, digest in before.items()) and all(
        digest == empty for name, digest in after.items() if name not in before
    )


def populated_audit(base):
    clock = Clock(datetime.now(timezone.utc) - timedelta(minutes=5))
    repo = ledger(base, clock, audit=True)
    for _ in range(2):
        committed(repo)
    store = AuditStore(
        base / "audit" / "audit.sqlite3", quota_database=str(base / "quotas.sqlite3")
    )
    delivery.drain(base / "quotas.sqlite3", store, max_events=3)
    return repo


def test_cli_read_only_commands_report_and_never_mutate(base):
    populated_audit(base)
    settings = cli_settings(base)
    before = durable_bytes(base)
    status, _ = admin(settings, "status")
    history, _ = admin(settings, "history", "--limit", "2")
    _, exported = admin(settings, "export", "--limit", "100")
    dry, _ = admin(settings, "cleanup")
    assert unchanged(before, durable_bytes(base))
    outbox_status = status["ledger_outbox"]
    assert outbox_status["pending_events"] == 4 and outbox_status["active"] is True
    assert outbox_status["oldest_pending"].endswith("+00:00")
    assert 0 < outbox_status["oldest_pending_age_seconds"] < 3600
    assert status["audit_database"]["events"] == 3
    assert history["count"] == 2 and dry == {"command": "cleanup", "dry_run": True, "expired": 0}
    header, *lines = [json.loads(line) for line in exported.splitlines()]
    assert header["record"] == "coverage" and header["before_first_period"] == "not_recorded"
    assert [(p["epoch"], p["ended"]) for p in header["periods"]] == [(1, None)]
    assert len(lines) == 3 and all(set(line) == set(COLUMNS) for line in lines)
    for line in lines:
        occurred = datetime.fromisoformat(line["occurred"])
        assert occurred.utcoffset() == timedelta(0)
    with pytest.raises(AuditError):
        admin(settings, "history", "--limit", "501")


def test_cli_drain_is_bounded_and_cleanup_and_deactivate_are_explicit(base):
    populated_audit(base)
    settings = cli_settings(base)
    drained, _ = admin(settings, "drain", "--max-events", "2")
    assert drained["delivered"] == 2 and drained["pending_events"] == 2
    with pytest.raises(AuditError):
        admin(settings, "drain", "--max-events", "100001")
    cleaned, _ = admin(settings, "cleanup", "--confirm")
    assert cleaned == {"command": "cleanup", "dry_run": False, "deleted": 0}
    with pytest.raises(AuditError):
        admin(settings, "deactivate", "--confirm", "yes")
    with pytest.raises(AuditError) as refused:  # 2 events still pending: drain first
        admin(settings, "deactivate", "--confirm", "END_AUDIT_COVERAGE")
    assert refused.value.reason == "deactivation_pending_events"
    assert admin(settings, "drain")[0]["pending_events"] == 0
    ended, _ = admin(settings, "deactivate", "--confirm", "END_AUDIT_COVERAGE")
    assert ended["coverage_ended"] is True
    assert ended["delivery"] == {"delivered": 1, "failure": None, "pending_events": 0}
    status, _ = admin(settings, "status")
    assert status["ledger_outbox"]["active"] is False
    periods = status["audit_database"]["coverage"]["periods"]
    assert [(p["epoch"], p["ended_complete"]) for p in periods] == [(1, True)]


def test_cli_refuses_missing_unsafe_and_foreign_databases(base):
    settings = cli_settings(base)
    status, _ = admin(settings, "status")
    assert status["ledger_outbox"] == {"available": False, "reason": "ledger_missing"}
    assert status["audit_database"]["available"] is False
    for argv in (("history",), ("drain",), ("export",)):
        with pytest.raises(AuditError):
            admin(settings, *argv)
    assert not (base / "audit").exists() and not (base / "quotas.sqlite3").exists()
    collision, _ = admin(cli_settings(base, audit_database=str(base / "quotas.sqlite3")), "status")
    assert collision["audit_database"] == {"available": False, "reason": "path_collision"}
    with pytest.raises(AuditError):
        admin(Settings(_env_file=None, quota_database=str(base / "q.sqlite3")), "status")


def test_cli_loads_no_provider_code(base):
    populated_audit(base)
    script = (
        "import sys\n"
        "from zerocost_gateway.audit.admin import main\n"
        "code = main(['status'])\n"
        "loaded = sorted(m for m in sys.modules if m.startswith("
        "('litellm', 'zerocost_gateway.providers', 'zerocost_gateway.credentials')))\n"
        "print('LOADED', loaded, file=sys.stderr)\n"
        "sys.exit(code)\n"
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "ZEROCOST_QUOTA_DATABASE": str(base / "quotas.sqlite3"),
        "ZEROCOST_AUDIT_DATABASE": str(base / "audit" / "audit.sqlite3"),
    }
    result = subprocess.run(
        [sys.executable, "-c", script], env=env, capture_output=True, text=True, cwd=base
    )
    assert result.returncode == 0, result.stderr
    assert "LOADED []" in result.stderr
    assert json.loads(result.stdout)["ledger_outbox"]["pending_events"] == 4


# --- offline demonstration ----------------------------------------------------------------


def test_offline_example_demonstrates_every_step(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "audit_offline.py")],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "audit_offline: PASS" in result.stdout
    for step in range(1, 16):
        assert f"ok  {step}." in result.stdout


def test_offline_example_refuses_any_zerocost_environment(tmp_path):
    result = subprocess.run(
        [sys.executable, str(ROOT / "examples" / "audit_offline.py")],
        env={"PATH": "/usr/bin:/bin", "ZEROCOST_AUDIT_ENABLED": "true"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode != 0 and "ZEROCOST_" in result.stdout + result.stderr


# --- final targeted review: deactivation, compatibility, capacity -------------------------


def budget(path):
    """Pending outbox events plus events still claimed by unfinished reservations."""
    with closing(sqlite3.connect(path)) as db:
        pending, claims = outbox.pressure(db)
    return pending + claims


def coverage_state(path):
    with closing(sqlite3.connect(path)) as db:
        return tuple(db.execute("SELECT active,epoch FROM audit_state").fetchone())


def test_unsafe_deactivation_is_refused_and_an_accepted_end_is_recorded_accurately(
    base, monkeypatch
):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True, audit_capacity=16)
    store = store_for(base, clock)

    def refused(reason, **options):
        before = (snapshot(path), events(path), coverage_state(path))
        with pytest.raises(AuditError) as error:
            repo.deactivate_audit(**options)
        assert error.value.reason == reason
        assert (snapshot(path), events(path), coverage_state(path)) == before

    with ExitStack() as in_flight:
        reserved = reserve(repo)
        dispatched = reserve(repo)
        in_flight.enter_context(repo.execution_lock(dispatched))
        repo.dispatch(dispatched)
        # Pending events, and the destination is unavailable: delivery fails, no bypass.
        monkeypatch.setattr(
            AuditStore,
            "insert",
            lambda *a: (_ for _ in ()).throw(AuditError("destination_unavailable")),
        )
        assert delivery.drain(path, store)["failure"] == "destination_unavailable"
        refused("deactivation_pending_events", accept_uncovered_unknown=True)
        # The outbox is at capacity: new work is refused, deactivation cannot bypass it.
        third = reserve(repo)
        with pytest.raises(AuditBackpressureError):
            reserve(repo)
        refused("deactivation_pending_events", accept_uncovered_unknown=True)
        monkeypatch.undo()
        delivery.drain(path, store)
        # Delivered, but reservations are still RESERVED or DISPATCHED: outcome to come.
        refused("deactivation_open_reservations", accept_uncovered_unknown=True)
        repo.release(reserved)
        repo.release(third)
        repo.finish(dispatched, LIMITS, None, unknown=True, inflight=True)  # cancelled
    delivery.drain(path, store)
    refused("deactivation_unknown_reservations")
    assert repo.deactivate_audit(accept_uncovered_unknown=True) is True
    end = events(path)[-1]
    assert (end["kind"], json.loads(end["detail"])) == (
        "coverage_ended",
        {
            "coverage_complete": False,
            "uncovered_unknown_reservations": 1,
            "uncovered_concurrent_markers": 1,
        },
    )
    # Reconciliation stays possible after the end of coverage (simply not recorded).
    assert repo.finish(dispatched, LIMITS, USAGE) == "COMMITTED"
    assert events(path)[-1] == end
    delivery.drain(path, store)
    # Reactivation is a new, clearly identified coverage period after a gap.
    ledger(base, clock, audit=True)
    restart = events(path)[-1]
    assert (restart["kind"], restart["epoch"]) == ("coverage_started", 2)
    assert json.loads(restart["detail"])["follows_uncovered_gap"] is True
    delivery.drain(path, store)
    periods = store.coverage()["periods"]
    assert [(p["epoch"], p.get("ended_complete"), p["follows_uncovered_gap"]) for p in periods] == [
        (1, False, False),
        (2, None, True),
    ]
    assert stored(store) == len({e["event_id"] for e in store.export(limit=100)})


def test_a_complete_end_needs_no_acknowledgment_and_is_recorded_complete(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    committed(repo)
    delivery.drain(path, store_for(base, clock))
    assert repo.deactivate_audit() is True
    assert json.loads(events(path)[-1]["detail"])["coverage_complete"] is True


def test_deactivated_v5_ledger_keeps_every_row_and_charge_without_downgrade(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo, rids = populated_v4(base, clock)
    clock.now += timedelta(seconds=601)
    rows, usage = snapshot(path), repo.availability(LIMITS, demand(LIMITS))
    ledger(base, clock, audit=True)
    delivery.drain(path, store_for(base, clock))
    with pytest.raises(AuditError):  # auditing active: a disabled gateway refuses it
        ledger(base, clock, audit=False)
    assert ledger(base, clock).deactivate_audit(accept_uncovered_unknown=True) is True
    disabled = ledger(base, clock, audit=False)  # restart with auditing disabled
    assert version(path) == outbox.AUDIT_SCHEMA_VERSION  # never downgraded
    assert snapshot(path) == rows  # reservations, amounts, pins, evidence, cooldowns
    assert disabled.availability(LIMITS, demand(LIMITS)) == usage
    with closing(connect(path)) as db:
        state, inflight = db.execute(
            "SELECT state,inflight FROM reservations WHERE id=?", (rids["unknown"],)
        ).fetchone()
        charged = dict(
            db.execute(
                "SELECT limit_id,reserved FROM entries WHERE reservation_id=?", (rids["unknown"],)
            ).fetchall()
        )
    assert (state, inflight) == ("UNKNOWN", 1) and charged == demand(LIMITS)
    count = len(events(path))
    committed(disabled)  # usable, and nothing is captured while coverage is off
    assert len(events(path)) == count


def test_every_terminal_path_fits_the_events_claimed_at_admission(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)

    def admitted():
        before = budget(path)
        rid = reserve(repo)
        assert budget(path) - before <= outbox.ADMISSION_EVENTS
        return rid

    def mandatory(step, *args, **kwargs):
        before, count = budget(path), len(events(path))
        step(*args, **kwargs)
        assert budget(path) <= before  # only claimed room was used
        return len(events(path)) - count

    def owed(rid):
        return sum(1 for e in events(path) if e["reservation_id"] == rid)

    paths = {}
    rid = admitted()  # normal completion
    with repo.execution_lock(rid):
        mandatory(repo.dispatch, rid)
        mandatory(repo.finish, rid, LIMITS, USAGE)
        assert mandatory(repo.finish, rid, LIMITS, USAGE) == 0  # idempotent repeat
    paths["completed"] = rid
    rid = admitted()  # cancellation / timeout -> UNKNOWN -> manual clear -> late reconciliation
    with repo.execution_lock(rid):
        mandatory(repo.dispatch, rid)
        mandatory(repo.finish, rid, LIMITS, None, unknown=True, inflight=True)
        assert mandatory(repo.finish, rid, LIMITS, None, unknown=True, inflight=True) == 0
    mandatory(manual_marker_clear, path, rid)
    assert mandatory(manual_marker_clear, path, rid) == 0
    mandatory(repo.finish, rid, LIMITS, USAGE)
    paths["unknown_cleared_reconciled"] = rid
    rid = admitted()  # UNKNOWN (slot held) reconciled late
    with repo.execution_lock(rid):
        mandatory(repo.dispatch, rid)
        mandatory(repo.finish, rid, LIMITS, None, unknown=True, inflight=True)
    mandatory(repo.finish, rid, LIMITS, USAGE)
    paths["unknown_reconciled"] = rid
    rid = admitted()  # released before dispatch
    mandatory(repo.release, rid)
    assert mandatory(repo.release, rid) == 0
    paths["released"] = rid
    rid = admitted()  # orphaned dispatch found by startup recovery, then manual clear
    mandatory(repo.dispatch, rid)
    mandatory(repo.recover)
    mandatory(manual_marker_clear, path, rid)
    paths["orphan_recovered"] = rid
    rid = admitted()  # lease expiry by startup recovery
    clock.now += timedelta(seconds=301)
    mandatory(repo.recover)
    assert mandatory(repo.recover) == 0
    paths["expired"] = rid
    for name, rid in paths.items():
        assert owed(rid) <= outbox.ADMISSION_EVENTS, name
    with closing(sqlite3.connect(path)) as db:
        assert outbox.pressure(db)[1] == 1  # only the orphan's late reconciliation is owed


def test_repeated_unknown_reconciliation_cannot_consume_unclaimed_capacity(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True)
    rid = unknown(repo, inflight=False)
    repo.audit_capacity = budget(path) + 2
    for _ in range(2):  # usage missing again: UNKNOWN -> UNKNOWN, recorded while it fits
        assert repo.finish(rid, LIMITS, None) == "UNKNOWN"
    rows, count = snapshot(path), len(events(path))
    with pytest.raises(AuditBackpressureError):
        repo.finish(rid, LIMITS, None)
    assert snapshot(path) == rows and len(events(path)) == count  # rolled back
    assert budget(path) <= repo.audit_capacity
    assert repo.finish(rid, LIMITS, USAGE) == "COMMITTED"  # real reconciliation: claimed


def test_reducing_capacity_with_outstanding_reservations_stays_safe(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True, audit_capacity=1000)
    unknown(repo)
    with ExitStack() as in_flight:
        dispatched = []
        for _ in range(3):
            rid = reserve(repo)
            in_flight.enter_context(repo.execution_lock(rid))
            repo.dispatch(rid)
            dispatched.append(rid)
        smaller = ledger(base, clock, audit=True, audit_capacity=budget(path) - 3)
        with pytest.raises(AuditBackpressureError):
            reserve(smaller)
        for rid in dispatched:  # previously accepted work still reconciles and is recorded
            smaller.finish(rid, LIMITS, USAGE)
    assert [e["kind"] for e in events(path)][-3:] == ["reservation_committed"] * 3
    clock.now += 2 * DAY
    assert smaller.cleanup(LIMITS) == 0  # no free room: operational pruning is deferred
    delivery.drain(path, store_for(base, clock))
    assert reserve(smaller)  # admitted again once delivered


def test_destination_saturation_leads_to_controlled_backpressure_without_loss(base):
    clock = Clock()
    path = base / "quotas.sqlite3"
    repo = ledger(base, clock, audit=True, audit_capacity=20)
    store = store_for(base, clock, max_events=4)
    rid = reserve(repo)
    lock = repo.execution_lock(rid)
    lock.__enter__()
    repo.dispatch(rid)
    refused = 0
    for _ in range(10):
        delivery.drain(path, store)
        try:
            committed(repo)
        except AuditBackpressureError:
            refused += 1
    assert stored(store) == 4 and store.cleanup() == 0 and stored(store) == 4
    assert refused > 0 and budget(path) <= 20
    pending = {e["event_id"] for e in events(path)}
    assert repo.finish(rid, LIMITS, USAGE) == "COMMITTED"  # accepted work still reconciles
    lock.__exit__(None, None, None)
    assert pending <= {e["event_id"] for e in events(path)}  # nothing acknowledged or lost
    assert delivery.ledger_status(path)["last_failure_reason"] == "destination_full"


def test_cli_read_only_commands_never_create_migrate_recover_or_renew(base):
    clock = Clock(datetime.now(timezone.utc) - timedelta(minutes=10))
    path = base / "quotas.sqlite3"
    v4 = ledger(base, clock)  # never audited: schema v4, an expired lease, an orphan
    reserve(v4)
    orphan = reserve(v4)
    v4.dispatch(orphan)
    clock.now += timedelta(minutes=6)
    AuditStore(base / "audit" / "audit.sqlite3", quota_database=str(path))
    settings = cli_settings(base)
    before = durable_bytes(base)
    for argv in (("status",), ("history",), ("export",), ("cleanup",)):
        admin(settings, *argv)
    assert unchanged(before, durable_bytes(base)) and version(path) == 4
    with closing(connect(path)) as db:
        states = sorted(state for (state,) in db.execute("SELECT state FROM reservations"))
    assert states == ["DISPATCHED", "RESERVED"]  # no recovery, no expiry, no dispatch
    status, _ = admin(settings, "status")
    assert status["ledger_outbox"]["audit_schema"] is False
    missing = cli_settings(base, audit_database=str(base / "other" / "audit.sqlite3"))
    for argv in (("history",), ("export",)):
        with pytest.raises(AuditError):
            admin(missing, *argv)
    assert not (base / "other").exists()
