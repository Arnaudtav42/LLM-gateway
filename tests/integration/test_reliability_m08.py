"""M08.4: cross-component reliability, fault injection and process interruption.

Synthetic ledgers, stores, audit databases, keys, clocks and providers only; no owner data,
no network (sockets are denied here and in every child process). Process interruption is
real: child interpreters are stopped with SIGKILL at a point they announce on stdout, so
no ``finally`` block, context manager or SQLite commit of the child runs afterwards.
Coordination uses pipes (an announcement, then stdin as a barrier), never sleeps.
"""

import asyncio
import json
import os
import select
import signal
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from zerocost_gateway.audit import delivery
from zerocost_gateway.audit.store import AuditStore
from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, TokenUsage
from zerocost_gateway.domain.errors import (
    AuditBackpressureError,
    AuditError,
    QuotaConfigurationError,
    QuotaPersistenceError,
)
from zerocost_gateway.main import create_app
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.manager import QuotaManager
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository

GATEWAY_KEY = "gateway-test-secret"  # the verified_settings gateway key
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
PROMPT = "SYNTHETIC-RELIABILITY-PROMPT-4b7e: say something."
ANSWER = "SYNTHETIC-RELIABILITY-ANSWER-91d0: observed text."
SENTINEL = "SYNTHETIC-RELIABILITY-SENTINEL-c3f5 private provider body sk-test-0000"
USAGE = TokenUsage(12, 6, 18)
# The step observed on the owner's machine (``timed`` settimeofday, adjust -0.055754066 s).
OBSERVED_STEP = timedelta(microseconds=55754)
TIMEOUT = 60  # seconds; every child process and wait is bounded
TERMINAL_PHRASE = "CONFIRMED_TERMINAL_PROVIDER_REQUEST"
ORPHANS_PHRASE = "RECOVER_ORPHANED_DISPATCHES"

# Every child interpreter denies sockets and DNS before importing gateway code.
PRELUDE = """
import socket
def _denied(*args, **kwargs):
    raise OSError("network access is denied in this reliability child")
socket.socket.connect = _denied
socket.socket.connect_ex = _denied
socket.create_connection = _denied
socket.getaddrinfo = _denied
import os, sys
def pause(marker):
    # Announce a crash point, then wait for the parent's SIGKILL (or stdin EOF).
    print(marker, flush=True)
    sys.stdin.read()
"""


# --- shared helpers --------------------------------------------------------------------------


class Clock:
    def __init__(self, now=None):
        self.now = now or datetime.now(timezone.utc)

    def __call__(self):
        return self.now


def limit(ident, metric, capacity, window, scope="rel", **extra):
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


HOUR = {"type": "rolling", "duration_seconds": 3600}
LIMITS = (
    limit("rel-requests", "REQUESTS", 1000, HOUR),
    limit("rel-tokens", "TOKENS", 1_000_000, HOUR),
    limit("rel-slots", "CONCURRENT_REQUESTS", 100, {"type": "concurrent"}),
)


def demand(limits=LIMITS):
    amounts = {"REQUESTS": 1, "TOKENS": 400, "CONCURRENT_REQUESTS": 1}
    return {item.id: amounts[item.metric] for item in limits}


def reserve(repo, limits=LIMITS):
    return repo.reserve(limits, demand(limits), uuid.uuid4().hex)


def unknown(repo, limits=LIMITS):
    """An UNKNOWN reservation that still holds its concurrent slot (lost response)."""
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, None, unknown=True, inflight=True)
    return rid


def dispatched(repo, limits=LIMITS):
    """A DISPATCHED reservation whose worker lock is no longer held (an orphan)."""
    rid = reserve(repo, limits)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
    return rid


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))  # canonical (no /var symlink on macOS)


def rows(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            rid: (state, inflight)
            for rid, state, inflight in db.execute("SELECT id,state,inflight FROM reservations")
        }


def amounts(path, rid):
    with closing(sqlite3.connect(path)) as db:
        return sorted(
            db.execute(
                "SELECT limit_id,reserved,consumed FROM entries WHERE reservation_id=?", (rid,)
            )
        )


def ledger_snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {
            table: sorted(map(tuple, db.execute(f"SELECT * FROM {table}")))
            for table in ("reservations", "entries", "cooldowns", "metadata")
        }


def events(path, rid=None):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        if not outbox.has_schema(db):
            return []
        query, values = "SELECT * FROM audit_outbox", ()
        if rid is not None:
            query, values = query + " WHERE reservation_id=?", (rid,)
        return [dict(row) for row in db.execute(query + " ORDER BY seq", values)]


def version(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute("PRAGMA user_version").fetchone()[0]


def audit_store(base, **options):
    return AuditStore(
        base / "audit" / "audit.sqlite3", quota_database=str(base / "quotas.sqlite3"), **options
    )


def stored(store, **where):
    clause = " AND ".join(f"{name}=?" for name in where) or "1"
    with closing(sqlite3.connect(store.path)) as db:
        db.row_factory = sqlite3.Row
        return [
            dict(row)
            for row in db.execute(
                f"SELECT * FROM events WHERE {clause} ORDER BY source_seq", tuple(where.values())
            )
        ]


def child_env(**values):
    return {
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        "ZEROCOST_GATEWAY_API_KEY": "synthetic-reliability-key",
        **values,
    }


def spawn(script, *argv, env=None):
    return subprocess.Popen(
        [sys.executable, "-c", PRELUDE + script, *map(str, argv)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env or child_env(),
    )


def expect(process, marker, timeout=TIMEOUT):
    """Read the child's stdout until ``marker``; bounded, no sleep."""
    buffer, fd = b"", process.stdout.fileno()
    deadline = time.monotonic() + timeout
    while marker.encode() not in buffer:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            process.kill()
            raise AssertionError(f"child did not reach {marker!r}")
        ready, _, _ = select.select([fd], [], [], remaining)
        if ready:
            chunk = os.read(fd, 4096)
            if not chunk:
                process.wait(timeout)
                raise AssertionError(
                    f"child exited before {marker!r}: {process.stderr.read().decode()[-2000:]}"
                )
            buffer += chunk
    return buffer.decode()


def kill(process):
    """SIGKILL: no Python cleanup, no context manager exit, no SQLite commit."""
    process.send_signal(signal.SIGKILL)
    assert process.wait(TIMEOUT) == -signal.SIGKILL


def finish_child(process):
    process.stdin.close()
    process.wait(TIMEOUT)
    out, err = process.stdout.read().decode(), process.stderr.read().decode()
    return process.returncode, out, err


def cli(module, *argv, env):
    """A gateway CLI in a fresh, network-denied interpreter (``python -m`` equivalent)."""
    script = (
        "import runpy\n"
        f"sys.argv = [{module!r}, *sys.argv[1:]]\n"
        f"runpy.run_module({module!r}, run_name='__main__')\n"
    )
    return subprocess.run(
        [sys.executable, "-c", PRELUDE + script, *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


class Upstream:
    def __init__(self, error=None, content=ANSWER):
        self.error, self.content, self.calls = error, content, 0

    async def complete(self, request, target, credential):
        self.calls += 1
        if self.error:
            raise self.error
        return CompletionResult("chatcmpl-reliability", 1, self.content, "stop", USAGE)


def body(model="example-model", prompt=PROMPT, **extra):
    return {"model": model, "messages": [{"role": "user", "content": prompt}], **extra}


def policy_with_slots(base, slots=4):
    limits = [
        {
            "id": f"legacy-{metric.lower()}",
            "scope_id": "legacy",
            "metric": metric,
            "capacity": capacity,
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity, window in (
            ("REQUESTS", 1000, {"type": "rolling", "duration_seconds": 60}),
            ("TOKENS", 1_000_000, {"type": "rolling", "duration_seconds": 60}),
            ("CONCURRENT_REQUESTS", slots, {"type": "concurrent"}),
        )
    ]
    path = base / "policy-slots.yaml"
    path.write_text(yaml.safe_dump({"quota_limits": limits}))
    return str(path)


def audited(settings, base, **changes):
    return settings.model_copy(
        update={
            "audit_enabled": True,
            "audit_database": str(base / "audit" / "audit.sqlite3"),
            "quota_database": str(base / "quotas.sqlite3"),
            **changes,
        }
    )


# --- §4 clock: root cause and invariants ----------------------------------------------------


def stepped_service(verified_settings, upstream, clock, operation, monkeypatch):
    """A LIVE service whose ledger clock steps back by OBSERVED_STEP just before ``operation``."""
    service = CompletionService(verified_settings, upstream, lambda ref: "synthetic-secret")
    repo = service._get_quota_manager().repository
    clock.now = datetime.now(timezone.utc) + timedelta(seconds=1)  # ahead of setup writes
    repo.clock = clock
    original = getattr(repo, operation)

    def stepped(*args, **kwargs):
        clock.now -= OBSERVED_STEP
        return original(*args, **kwargs)

    monkeypatch.setattr(repo, operation, stepped)
    return service, repo, original


def test_observed_backward_step_before_dispatch_is_refused_without_a_provider_call(
    verified_settings, monkeypatch
):
    """Reproduces the M08.2 traceback (``dispatch`` -> ``_time``) deterministically."""
    clock, upstream = Clock(), Upstream()
    service, repo, original = stepped_service(
        verified_settings, upstream, clock, "dispatch", monkeypatch
    )
    path = verified_settings.quota_database
    with TestClient(create_app(verified_settings, service)) as client:
        refused = client.post("/v1/chat/completions", headers=AUTH, json=body())
        assert refused.status_code == 503
        assert refused.json()["error"]["code"] == "quota_persistence"
        assert upstream.calls == 0  # nothing reached the provider
        ((first, (state, _)),) = rows(path).items()
        # The best-effort release meets the same refusal: the row stays RESERVED, counted
        # conservatively until its lease expires; it is never charged as consumed.
        assert state == "RESERVED"
        monkeypatch.setattr(repo, "dispatch", original)
        clock.now += timedelta(seconds=1)  # the wall clock catches up
        accepted = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="later"))
    assert accepted.status_code == 200 and upstream.calls == 1
    clock.now += timedelta(seconds=301)
    repo.recover()
    assert rows(path)[first][0] == "EXPIRED"
    assert all(consumed is None for _, _, consumed in amounts(path, first))


def test_backward_step_after_dispatch_is_conservative_and_never_retried(
    verified_settings, monkeypatch
):
    clock, upstream = Clock(), Upstream()
    service, repo, original = stepped_service(
        verified_settings, upstream, clock, "finish", monkeypatch
    )
    path = verified_settings.quota_database
    with TestClient(create_app(verified_settings, service)) as client:
        refused = client.post("/v1/chat/completions", headers=AUTH, json=body())
        assert refused.status_code == 503 and upstream.calls == 1  # one call, no retry
        ((first, (state, _)),) = rows(path).items()
        assert state == "DISPATCHED"  # a lost reconciliation is never released
        monkeypatch.setattr(repo, "finish", original)
        clock.now += timedelta(seconds=1)
        later = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="later"))
    assert later.status_code == 200 and upstream.calls == 2
    # The next reservation recovered the orphan: UNKNOWN, charged at its estimate.
    assert rows(path)[first][0] == "UNKNOWN"
    charged = amounts(path, first)
    assert charged and all(reserved > 0 and consumed is None for _, reserved, consumed in charged)
    restarted = QuotaRepository(path, clock=clock)  # restart keeps the conservative charge
    policies = service._get_quota_manager().policies(("legacy",), True)
    snapshot = restarted.availability(policies, {item.id: 1 for item in policies})
    assert next(x for x in snapshot if x["metric"] == "REQUESTS")["unknown"] == 1


def test_restart_keeps_rollback_protection_and_windows(base):
    clock = Clock(datetime(2026, 12, 1, 12, tzinfo=timezone.utc))
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, clock=clock)
    rid = reserve(repo)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, LIMITS, USAGE)
    before = ledger_snapshot(path)
    behind = Clock(clock.now - timedelta(milliseconds=1))
    restarted = QuotaRepository(path, clock=behind)  # a new process after the clock stepped
    for operation in (
        lambda: reserve(restarted),
        lambda: restarted.availability(LIMITS, demand()),
        restarted.recover,
        lambda: restarted.cleanup(LIMITS),
    ):
        with pytest.raises(QuotaPersistenceError):
            operation()
    assert ledger_snapshot(path) == before  # refused: nothing written, nothing reset
    behind.now = clock.now + timedelta(minutes=30)
    window = {x["limit_id"]: x for x in restarted.availability(LIMITS, demand())}
    assert window["rel-requests"]["used"] == 1  # the window was neither reset nor extended
    assert (
        window["rel-requests"]["earliest_release_at"]
        == (clock.now + timedelta(hours=1)).isoformat()
    )
    behind.now = clock.now + timedelta(hours=1, seconds=1)
    window = {x["limit_id"]: x for x in restarted.availability(LIMITS, demand())}
    assert window["rel-requests"]["used"] == 0


def test_expired_evidence_stays_refused_when_the_clock_steps_behind_the_ledger(base):
    expires = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
    clock = Clock(expires - timedelta(seconds=10))
    repo = QuotaRepository(base / "quotas.sqlite3", clock=clock)
    attested = tuple(
        item.model_copy(
            update={
                "source": "operator",
                "source_reference": "synthetic evidence",
                "verified_at": expires - timedelta(days=1),
                "expires_at": expires,
            }
        )
        for item in LIMITS
    )
    manager = QuotaManager(repo, attested)
    request = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "x"}], max_tokens=10
    )
    rid, limits = manager.reserve(("rel",), True, request, "valid")
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, limits, USAGE)
    clock.now = expires + timedelta(seconds=1)
    with pytest.raises(QuotaConfigurationError):
        manager.reserve(("rel",), True, request, "expired")
    # Behind the last committed ledger time, the evidence would look valid again: the
    # ledger refuses before anything is reserved.
    clock.now = expires - timedelta(seconds=20)
    with pytest.raises(QuotaPersistenceError):
        manager.reserve(("rel",), True, request, "rewound")
    assert len(rows(base / "quotas.sqlite3")) == 1


COUNTER_WORKER = """
import fcntl, uuid
from datetime import datetime, timedelta, timezone
from zerocost_gateway.domain.contracts import TokenUsage
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
path, counter, rounds, role = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
def clock():
    # One global, strictly increasing clock across processes, in call order.
    with open(counter, "r+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        value = int(handle.read() or b"0") + 1
        handle.seek(0); handle.write(str(value).encode()); handle.truncate()
    return T0 + timedelta(microseconds=value)
window = {"type": "rolling", "duration_seconds": 3600}
limits = tuple(QuotaLimit.model_validate({"id": i, "scope_id": "rel", "metric": m,
    "capacity": 10**9, "window": w, "accounting_basis": "actual", "source": "local",
    "enabled": True, "allow_estimates": m == "TOKENS"}) for i, m, w in (
    ("r", "REQUESTS", window), ("t", "TOKENS", window),
    ("c", "CONCURRENT_REQUESTS", {"type": "concurrent"})))
demand = {"r": 1, "t": 10, "c": 1}
repo = QuotaRepository(path, clock=clock)
print("ready", flush=True)
sys.stdin.read()  # start barrier
for _ in range(rounds):
    if role == "reader":  # read transactions only: the snapshot-before-clock path
        repo.availability(limits, demand)
        continue
    rid = repo.reserve(limits, demand, uuid.uuid4().hex)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.availability(limits, demand)
        repo.finish(rid, limits, TokenUsage(1, 1, 2))
print("done", flush=True)
"""

WORKERS, ROUNDS, READERS, READS = 4, 40, 3, 400


def test_concurrent_processes_never_see_a_false_backward_clock(base):
    """Sampling order: the clock is read inside the ledger transaction, never before.

    The shared clock is strictly increasing in global call order, so any sample taken
    before the write lock (or before a read snapshot) would be overtaken by another
    process's commit and refused. 4 writer processes x 40 lifecycles and 3 reader
    processes x 400 read transactions: no false refusal. (Mutation check, M08.4 report:
    sampling the clock before the read snapshot makes this test fail.)
    """
    path, counter = base / "quotas.sqlite3", base / "counter"
    counter.write_bytes(b"0")
    QuotaRepository(path)  # created once; workers open it concurrently
    workers = [spawn(COUNTER_WORKER, path, counter, ROUNDS, "writer") for _ in range(WORKERS)]
    workers += [spawn(COUNTER_WORKER, path, counter, READS, "reader") for _ in range(READERS)]
    for worker in workers:
        expect(worker, "ready")
    for worker in workers:  # release the barrier for all workers at once
        worker.stdin.close()
    for worker in workers:
        assert worker.wait(TIMEOUT) == 0, worker.stderr.read().decode()[-2000:]
    states = [state for state, _ in rows(path).values()]
    assert states == ["COMMITTED"] * (WORKERS * ROUNDS)
    with closing(sqlite3.connect(path)) as db:
        (last,) = db.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
    samples = int(counter.read_bytes())
    t0 = datetime(2026, 12, 1, tzinfo=timezone.utc).timestamp()
    assert t0 < last <= t0 + samples / 1e6


COUNTER_CLOCK = """
import fcntl
from datetime import datetime, timedelta, timezone
def counter_clock(counter):
    def clock():
        # One global, strictly increasing clock across processes, in call order.
        with open(counter, "r+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            value = int(handle.read() or b"0") + 1
            handle.seek(0); handle.write(str(value).encode()); handle.truncate()
        return datetime(2026, 12, 1, tzinfo=timezone.utc) + timedelta(microseconds=value)
    return clock
"""

COMMIT_ON_DEMAND = (
    COUNTER_CLOCK
    + """
import uuid
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
limit = QuotaLimit.model_validate({"id": "rel-requests", "scope_id": "rel",
    "metric": "REQUESTS", "capacity": 1000, "window": {"type": "rolling",
    "duration_seconds": 3600}, "accounting_basis": "actual", "source": "local",
    "enabled": True})
repo = QuotaRepository(sys.argv[1], clock=counter_clock(sys.argv[2]))
print("ready", flush=True)
for line in sys.stdin:
    repo.reserve((limit,), {"rel-requests": 1}, uuid.uuid4().hex)  # commits a later time
    print("committed", flush=True)
"""
)


def test_a_commit_between_snapshot_and_clock_read_is_not_a_false_rollback(base):
    """Deterministic: another process commits a newer ledger time at the exact moment the
    reader samples its clock. Correct order (snapshot, then clock) accepts the read; the
    reversed order would see the newer time and refuse (verified by mutation, M08.4)."""
    path, counter = base / "quotas.sqlite3", base / "counter"
    counter.write_bytes(b"0")
    namespace = {}
    exec(COUNTER_CLOCK, namespace)  # the same clock code as the writer process
    clock = namespace["counter_clock"](counter)
    QuotaRepository(path)
    writer = spawn(COMMIT_ON_DEMAND, path, counter)
    expect(writer, "ready")
    armed = []

    def reader_clock():
        value = clock()
        if armed:
            armed.clear()
            writer.stdin.write(b"go\n")
            writer.stdin.flush()
            expect(writer, "committed")  # a newer time is now committed
        return value

    reader = QuotaRepository(path, clock=reader_clock)
    for _ in range(5):
        armed.append(True)
        reader.availability(LIMITS[:1], {"rel-requests": 1})  # never a false refusal
    writer.stdin.close()
    assert writer.wait(TIMEOUT) == 0
    assert len(rows(path)) == 5
    with closing(sqlite3.connect(path)) as db:
        (last,) = db.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
    # A genuine step behind that committed time is still refused.
    behind = QuotaRepository(
        path, clock=lambda: datetime.fromtimestamp(last, timezone.utc) - timedelta(microseconds=1)
    )
    with pytest.raises(QuotaPersistenceError):
        behind.availability(LIMITS[:1], {"rel-requests": 1})


# --- §5 recovery and gateway concurrency (actual processes) ---------------------------------

HOLDER = """
from zerocost_gateway.quotas.repository import QuotaRepository
repo = QuotaRepository(sys.argv[1])
with repo.execution_lock(sys.argv[2]):
    pause("locked")
"""


def admin_env(path):
    return child_env(ZEROCOST_QUOTA_DATABASE=str(path))


def test_another_process_holding_dispatched_work_blocks_recovery(base):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path)
    target = unknown(repo)
    # The active dispatch is created last: any later admission would (correctly) recover
    # it as an orphan, since its lock is free until the holder process takes it.
    active = dispatched(repo)
    charged = amounts(path, target)
    holder = spawn(HOLDER, path, active)  # a live gateway worker in another process
    expect(holder, "locked")
    before = ledger_snapshot(path)
    refused = cli(
        "zerocost_gateway.quotas.admin",
        "release-slot",
        "--reservation",
        target,
        "--confirm",
        TERMINAL_PHRASE,
        env=admin_env(path),
    )
    assert refused.returncode == 2
    assert refused.stderr.strip() == "quota admin: quota_recovery_refused (gateway_active)"
    orphans = cli(
        "zerocost_gateway.quotas.admin",
        "recover-orphans",
        "--confirm",
        ORPHANS_PHRASE,
        env=admin_env(path),
    )
    assert orphans.returncode == 0
    assert rows(path)[active] == ("DISPATCHED", 1)  # active work is never recovered
    assert ledger_snapshot(path)["entries"] == before["entries"]
    kill(holder)  # the worker process dies; the OS releases its lock
    recovered = cli(
        "zerocost_gateway.quotas.admin",
        "recover-orphans",
        "--confirm",
        ORPHANS_PHRASE,
        env=admin_env(path),
    )
    assert recovered.returncode == 0 and rows(path)[active] == ("UNKNOWN", 1)
    released = cli(
        "zerocost_gateway.quotas.admin",
        "release-slot",
        "--reservation",
        target,
        "--confirm",
        TERMINAL_PHRASE,
        env=admin_env(path),
    )
    assert released.returncode == 0, released.stderr
    assert rows(path)[target] == ("UNKNOWN", 0)
    assert amounts(path, target) == charged  # the UNKNOWN charge is unchanged


PAUSED_RECOVERY = """
from contextlib import contextmanager
from zerocost_gateway.quotas.repository import QuotaRepository
original = QuotaRepository.execution_lock
@contextmanager
def paused(self, rid):
    with original(self, rid):
        pause("inside")  # inside BEGIN IMMEDIATE, slot validated, UPDATE not yet run
        yield
QuotaRepository.execution_lock = paused
QuotaRepository(sys.argv[1]).release_concurrent_marker(sys.argv[2])
print("released", flush=True)
"""


@pytest.mark.parametrize("ending", ["commit", "kill"])
def test_gateway_startup_during_recovery_and_interrupted_recovery(base, ending):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, audit=True)
    target = unknown(repo)
    before = ledger_snapshot(path)
    marker_events = len(events(path))
    recovery = spawn(PAUSED_RECOVERY, path, target)
    expect(recovery, "inside")
    # Gateway startup and new admissions wait for the recovery transaction, boundedly.
    with pytest.raises(QuotaPersistenceError):
        QuotaRepository(path, audit=True, timeout=0.2)
    blocked = QuotaRepository.__new__(QuotaRepository)
    blocked.__dict__.update(repo.__dict__, timeout=0.2)
    with pytest.raises(QuotaPersistenceError):
        reserve(blocked)
    if ending == "kill":
        kill(recovery)  # interrupted before commit
        assert ledger_snapshot(path) == before and len(events(path)) == marker_events
        assert rows(path)[target] == ("UNKNOWN", 1)
    else:
        code, out, err = finish_child(recovery)
        assert code == 0 and "released" in out, err
        assert rows(path)[target] == ("UNKNOWN", 0)
        (cleared,) = [e for e in events(path, target) if e["kind"] == "concurrent_marker_cleared"]
        assert (cleared["from_state"], cleared["to_state"], cleared["inflight"]) == (
            "UNKNOWN",
            "UNKNOWN",
            0,
        )
    # Charges never change; a restarted gateway starts and admits normally.
    after = ledger_snapshot(path)
    assert after["entries"] == before["entries"]
    restarted = QuotaRepository(path, audit=True)
    reserve(restarted)
    slots = {x["limit_id"]: x for x in restarted.availability(LIMITS, demand())}
    assert slots["rel-requests"]["unknown"] == 1  # the UNKNOWN charge survived
    assert slots["rel-slots"]["reserved"] == (2 if ending == "kill" else 1)


RACER = """
from zerocost_gateway.quotas.admin import main
print("ready", flush=True)
sys.stdin.read()  # start barrier
sys.exit(main(["release-slot", "--reservation", sys.argv[1], "--confirm",
               "CONFIRMED_TERMINAL_PROVIDER_REQUEST"]))
"""
RACE_ROUNDS = 5


def test_two_recovery_processes_release_a_slot_exactly_once(base):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, audit=True)
    for _ in range(RACE_ROUNDS):
        target = unknown(repo)
        charged = amounts(path, target)
        racers = [spawn(RACER, target, env=admin_env(path)) for _ in range(2)]
        for racer in racers:
            expect(racer, "ready")
        for racer in racers:
            racer.stdin.close()
        results = [(racer.wait(TIMEOUT), racer.stderr.read().decode()) for racer in racers]
        codes = sorted(code for code, _ in results)
        assert codes == [0, 2], results
        refusal = next(err for code, err in results if code == 2).strip()
        assert refusal in {
            "quota admin: quota_recovery_refused (no_concurrent_slot)",
            "quota admin: quota_recovery_refused (in_progress)",
        }
        assert rows(path)[target] == ("UNKNOWN", 0) and amounts(path, target) == charged
        cleared = [e for e in events(path, target) if e["kind"] == "concurrent_marker_cleared"]
        assert len(cleared) == 1


def test_recovery_committed_while_the_destination_is_down_is_delivered_once(base):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, audit=True)
    target = unknown(repo)
    store = audit_store(base)
    delivery.drain(path, store)
    os.chmod(store.path, 0o000)  # the destination becomes unavailable
    try:
        released = cli(
            "zerocost_gateway.quotas.admin",
            "release-slot",
            "--reservation",
            target,
            "--confirm",
            TERMINAL_PHRASE,
            env=admin_env(path),
        )
        assert released.returncode == 0, released.stderr  # recovery never waits for audit
        assert delivery.drain(path, store)["failure"] in {
            "destination_unavailable",
            "destination_busy",
        }
    finally:
        os.chmod(store.path, 0o600)
    assert [e["kind"] for e in events(path)] == ["concurrent_marker_cleared"]
    assert delivery.drain(path, store)["failure"] is None
    assert delivery.drain(path, store)["delivered"] == 0  # idempotent: nothing re-sent
    assert len(stored(store, kind="concurrent_marker_cleared")) == 1
    assert rows(path)[target] == ("UNKNOWN", 0)


# --- §6 provider interruption with actual process termination -------------------------------

GATEWAY_CHILD = """
import asyncio, json
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, TokenUsage
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.settings import Settings
config_path, stage, calls = sys.argv[1], sys.argv[2], sys.argv[3]
with open(config_path) as handle:
    settings = Settings(_env_file=None, **json.load(handle))

class Provider:
    async def complete(self, request, target, credential):
        with open(calls, "a") as handle:
            handle.write("call\\n")
        if stage == "provider":
            pause("in-provider")  # the request is at the provider
        return CompletionResult("chatcmpl-crash", 1, "synthetic", "stop", TokenUsage(4, 3, 7))

if stage == "dispatch":
    def dispatch(self, *args, **kwargs):
        pause("before-dispatch")  # reserved and locked, not yet DISPATCHED
    QuotaRepository.dispatch = dispatch
if stage == "finish":
    def finish(self, *args, **kwargs):
        pause("before-finish")  # the provider answered; nothing reconciled yet
    QuotaRepository.finish = finish
if stage == "after-finish":
    reconcile = QuotaRepository.finish
    def finish(self, *args, **kwargs):
        reconcile(self, *args, **kwargs)
        pause("after-finish")  # reconciled; the response was never returned
    QuotaRepository.finish = finish
service = CompletionService(settings, Provider(), lambda ref: "synthetic-secret")
request = CompletionRequest(model="example-model",
    messages=[{"role": "user", "content": "crash"}], max_tokens=16)
asyncio.run(service.complete(request))
print("completed", flush=True)
"""

STAGES = {
    # stage: (marker, provider calls, state after the crash, state after restart, slot kept)
    "dispatch": ("before-dispatch", 0, "RESERVED", "RESERVED", 0),
    "provider": ("in-provider", 1, "DISPATCHED", "UNKNOWN", 1),
    "finish": ("before-finish", 1, "DISPATCHED", "UNKNOWN", 1),
    "after-finish": ("after-finish", 1, "COMMITTED", "COMMITTED", 0),
}


@pytest.mark.parametrize("stage", list(STAGES))
def test_gateway_process_killed_at_each_lifecycle_point(verified_settings, base, stage):
    marker, calls, crashed, restarted, slot = STAGES[stage]
    settings = audited(verified_settings, base, quota_policy_file=policy_with_slots(base))
    config = settings.model_dump(mode="json")
    config["gateway_api_key"] = GATEWAY_KEY
    config_path, calls_path = base / "settings.json", base / "calls"
    config_path.write_text(json.dumps(config))
    child = spawn(GATEWAY_CHILD, config_path, stage, calls_path)
    expect(child, marker)
    kill(child)
    path = settings.quota_database
    ((rid, (state, inflight)),) = rows(path).items()
    assert state == crashed
    provider_calls = calls_path.read_text().count("call") if calls_path.exists() else 0
    assert provider_calls == calls
    # Restart: a new gateway process admits a new request; admission recovers orphans.
    upstream = Upstream()
    service = CompletionService(settings, upstream, lambda ref: "synthetic-secret")
    service.audit.startup()
    asyncio.run(service.complete(CompletionRequest.model_validate(body(max_tokens=16))))
    assert upstream.calls == 1  # the new request only: nothing was retried
    assert (calls_path.read_text().count("call") if calls_path.exists() else 0) == calls
    state, inflight = rows(path)[rid]
    assert (state, inflight) == (restarted, slot)
    charged = amounts(path, rid)
    if restarted == "COMMITTED":
        assert all(consumed is not None for _, _, consumed in charged)
    else:  # never treated as zero, never given fabricated usage
        assert all(reserved > 0 and consumed is None for _, reserved, consumed in charged)
    # Audit history (outbox delivered to the destination) agrees with the ledger.
    store = service.audit.open()
    assert service.audit.drain()["failure"] is None and events(path) == []
    history = stored(store, reservation_id=rid)
    assert history and history[-1]["to_state"] == restarted
    reported = [json.loads(e["detail"] or "{}").get("usage") for e in history]
    if restarted != "COMMITTED":  # no provider usage is ever invented for lost work
        assert all(usage is None for usage in reported)


# --- §7 SQLite failure boundaries ------------------------------------------------------------


def test_ledger_lock_contention_is_bounded_and_dispatches_nothing(verified_settings):
    upstream = Upstream()
    service = CompletionService(verified_settings, upstream, lambda ref: "synthetic-secret")
    service._get_quota_manager().repository.timeout = 0.2
    holder = sqlite3.connect(verified_settings.quota_database, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")  # another writer holds the ledger
    try:
        with TestClient(create_app(verified_settings, service)) as client:
            response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "quota_persistence"
    assert upstream.calls == 0 and rows(verified_settings.quota_database) == {}


def test_lock_contention_during_reconciliation_keeps_the_attempt_and_never_retries(
    verified_settings,
):
    path = verified_settings.quota_database
    holder = {}

    class Contended(Upstream):
        async def complete(self, request, target, credential):
            result = await super().complete(request, target, credential)
            holder["db"] = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
            holder["db"].execute("BEGIN EXCLUSIVE")  # held while the gateway reconciles
            return result

    upstream = Contended()
    service = CompletionService(verified_settings, upstream, lambda ref: "synthetic-secret")
    service._get_quota_manager().repository.timeout = 0.2
    with TestClient(create_app(verified_settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        holder["db"].execute("ROLLBACK")
        holder["db"].close()
        assert response.status_code == 503 and upstream.calls == 1
        ((rid, (state, _)),) = rows(path).items()
        assert state == "DISPATCHED"  # not released, not committed without the ledger
        upstream.error = None
        holder.clear()
        later = Upstream()
        service.provider = later
        after = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="later"))
    assert after.status_code == 200 and upstream.calls == 1 and later.calls == 1
    assert rows(path)[rid][0] == "UNKNOWN"
    assert all(consumed is None for _, _, consumed in amounts(path, rid))


@pytest.mark.parametrize("damage", ["read_only_file", "corrupt", "future_schema"])
def test_unusable_ledgers_fail_closed_before_any_dispatch(verified_settings, damage):
    path = Path(verified_settings.quota_database)
    reserve(QuotaRepository(path))  # an existing ledger with one row
    if damage != "future_schema":  # a single self-contained file, no WAL sidecars
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            db.execute("PRAGMA journal_mode=DELETE")
    if damage == "read_only_file":
        os.chmod(path, 0o400)
    elif damage == "corrupt":
        path.write_bytes(b"SQLite format 3\x00" + b"\x5a" * 4096)
    else:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA user_version=99")
    content = path.read_bytes()
    rows_before = None if damage == "corrupt" else ledger_snapshot(path)
    upstream = Upstream()
    try:
        service = CompletionService(verified_settings, upstream, lambda ref: "synthetic-secret")
        with TestClient(create_app(verified_settings, service)) as client:
            response = client.post("/v1/chat/completions", headers=AUTH, json=body())
    finally:
        os.chmod(path, 0o600)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "quota_persistence"
    assert upstream.calls == 0
    if damage == "future_schema":
        # Logical content is untouched (the schema check precedes every write).
        assert version(path) == 99 and ledger_snapshot(path) == rows_before
    else:
        assert path.read_bytes() == content


ACTIVATION_CHILD = """
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.repository import QuotaRepository
activate = outbox.activate
def paused(conn, now):
    result = activate(conn, now)
    pause("activated-uncommitted")  # v5 tables and coverage event written, not committed
    return result
outbox.activate = paused
QuotaRepository(sys.argv[1], audit=True)
"""


def test_activation_killed_before_commit_leaves_the_v4_ledger_intact(base):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path)
    rid = unknown(repo)
    before = ledger_snapshot(path)
    child = spawn(ACTIVATION_CHILD, path)
    expect(child, "activated-uncommitted")
    kill(child)
    assert version(path) == 4 and ledger_snapshot(path) == before
    with closing(sqlite3.connect(path)) as db:
        names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    assert not names & {"audit_state", "audit_outbox", "audit_concurrent_marker_cleared"}
    QuotaRepository(path, audit=True)  # a later activation is clean and single
    assert version(path) == 5
    assert [e["kind"] for e in events(path)] == ["coverage_started"]
    assert rows(path)[rid] == ("UNKNOWN", 1)


# --- §8 audit boundaries ---------------------------------------------------------------------


ACTIVATE_THEN_EXIT = """
from zerocost_gateway.quotas.repository import QuotaRepository
QuotaRepository(sys.argv[1], audit=True)
os._exit(0)  # the process ends right after the activation commit, before any drain
"""


def test_activation_committed_before_delivery_with_the_destination_down(base):
    path = base / "quotas.sqlite3"
    reserve(QuotaRepository(path))
    child = spawn(ACTIVATE_THEN_EXIT, path)
    assert child.wait(TIMEOUT) == 0
    assert version(path) == 5 and [e["kind"] for e in events(path)] == ["coverage_started"]
    (base / "audit").mkdir(mode=0o700)
    os.chmod(base / "audit", 0o750)  # an unusable destination (explicit mode, any umask)
    assert stat.S_IMODE(os.stat(base / "audit").st_mode) == 0o750
    with pytest.raises(AuditError) as refused:
        audit_store(base)
    assert refused.value.reason == "unsafe_permissions"
    assert list((base / "audit").iterdir()) == []  # nothing created there
    assert [e["kind"] for e in events(path)] == ["coverage_started"]  # still pending
    os.chmod(base / "audit", 0o700)
    store = audit_store(base)
    assert delivery.drain(path, store)["delivered"] == 1
    assert delivery.drain(path, store)["delivered"] == 0
    assert [e["kind"] for e in stored(store)] == ["coverage_started"]


DEACTIVATION_CHILD = """
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.repository import QuotaRepository
end = outbox.deactivate
def paused(conn, now, **options):
    result = end(conn, now, **options)
    if sys.argv[2] == "before-commit":
        pause("ended-uncommitted")
    return result
outbox.deactivate = paused
QuotaRepository(sys.argv[1]).deactivate_audit()
pause("ended-committed")
"""


@pytest.mark.parametrize("point", ["before-commit", "after-commit"])
def test_deactivation_interrupted_by_a_process_kill(base, point):
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, audit=True)
    rid = reserve(repo)
    with repo.execution_lock(rid):
        repo.dispatch(rid)
        repo.finish(rid, LIMITS, USAGE)
    store = audit_store(base)
    delivery.drain(path, store)  # nothing pending: deactivation is permitted
    child = spawn(DEACTIVATION_CHILD, path, point)
    expect(child, "ended-uncommitted" if point == "before-commit" else "ended-committed")
    kill(child)
    with closing(sqlite3.connect(path)) as db:
        (active,) = db.execute("SELECT active FROM audit_state").fetchone()
    if point == "before-commit":
        assert active == 1 and events(path) == []  # still covered, nothing fabricated
        return
    assert active == 0
    assert [e["kind"] for e in events(path)] == ["coverage_ended"]  # pending, not lost
    # Restart with auditing disabled: allowed on a deactivated ledger; accounting works.
    restarted = QuotaRepository(path, audit=False)
    unknown(restarted)
    assert [e["kind"] for e in events(path)] == ["coverage_ended"]  # no uncovered capture
    assert delivery.drain(path, store)["delivered"] == 1
    QuotaRepository(path, audit=True)  # reactivation: a new epoch, no continuity implied
    delivery.drain(path, store)
    periods = store.coverage()["periods"]
    assert [p["epoch"] for p in periods] == [1, 2]
    assert periods[0]["ended_complete"] is True


def test_coverage_markers_count_toward_destination_capacity(base):
    path = base / "quotas.sqlite3"
    store = audit_store(base, max_events=4)
    for cycle in range(2):
        QuotaRepository(path, audit=True)
        assert delivery.drain(path, store)["failure"] is None
        QuotaRepository(path).deactivate_audit()
        assert delivery.drain(path, store)["failure"] is None
    assert [e["kind"] for e in stored(store)] == ["coverage_started", "coverage_ended"] * 2
    # Four permanent markers fill the destination: the next marker stays pending.
    repo = QuotaRepository(path, audit=True, audit_capacity=12)
    result = delivery.drain(path, store)
    assert result["delivered"] == 0 and result["failure"] == "destination_full"
    future = AuditStore(store.path, quota_database=str(path), max_events=4, clock=lambda: 10**10)
    assert future.cleanup() == 0  # coverage markers are never removed to make room
    # Repeated cycles cannot bypass the limit: new work meets backpressure before dispatch.
    with pytest.raises(AuditBackpressureError):
        for _ in range(20):
            unknown(repo)
    assert len(stored(store)) == 4
    pending = len(events(path))
    # The documented remedy: raise ZEROCOST_AUDIT_MAX_EVENTS (or archive); nothing is lost.
    larger = audit_store(base, max_events=1000)
    assert delivery.drain(path, larger)["failure"] is None
    assert len(stored(larger)) == 4 + pending and events(path) == []


def test_coverage_end_delivered_but_not_acknowledged_is_never_duplicated(base, monkeypatch):
    path = base / "quotas.sqlite3"
    QuotaRepository(path, audit=True)
    store = audit_store(base)
    delivery.drain(path, store)
    QuotaRepository(path).deactivate_audit()

    class Crash(BaseException):
        pass

    def crash(*args, **kwargs):
        raise Crash

    monkeypatch.setattr(delivery, "_acknowledge", crash)
    with pytest.raises(Crash):
        delivery.drain(path, store)
    monkeypatch.undo()
    assert [e["kind"] for e in events(path)] == ["coverage_ended"]  # still pending
    assert delivery.drain(path, store)["delivered"] == 1  # identical duplicate, acknowledged
    assert events(path) == []
    assert [e["kind"] for e in stored(store)] == ["coverage_started", "coverage_ended"]


# --- §9 backpressure, mandatory reconciliation, recovery and pruning --------------------------


def test_saturated_audit_never_blocks_mandatory_work_or_loses_history(base):
    clock = Clock(datetime(2026, 12, 1, tzinfo=timezone.utc))
    path = base / "quotas.sqlite3"
    repo = QuotaRepository(path, clock=clock, audit=True, audit_capacity=1000)
    lost = unknown(repo)  # UNKNOWN with a slot, to be released manually later
    active = reserve(repo)
    with repo.execution_lock(active):
        repo.dispatch(active)  # DISPATCHED, worker still running below
        store = audit_store(base, max_events=2, clock=lambda: clock.now.timestamp())
        assert delivery.drain(path, store)["failure"] == "destination_full"
        pending, claims = 0, 0
        with closing(sqlite3.connect(path)) as db:
            pending, claims = outbox.pressure(db)
        repo.audit_capacity = pending + claims + outbox.ADMISSION_EVENTS - 1  # full outbox
        for _ in range(20):  # refused admissions write nothing and spend nothing
            with pytest.raises(AuditBackpressureError):
                reserve(repo)
        assert len(events(path)) == pending
        repo.audit_capacity = 1  # reduced below what is owed: mandatory work proceeds
        repo.finish(active, LIMITS, USAGE)
    repo.release_concurrent_marker(lost)
    assert rows(path)[active] == ("COMMITTED", 0) and rows(path)[lost] == ("UNKNOWN", 0)
    clock.now += timedelta(hours=2)
    assert repo.cleanup(LIMITS) == 0  # no room: pruning deferred, UNKNOWN history kept
    owed = len(events(path))
    assert owed == pending + 2  # exactly the commit and the marker clear; refusals added none
    larger = audit_store(base, max_events=1000, clock=lambda: clock.now.timestamp())
    assert delivery.drain(path, larger)["failure"] is None and events(path) == []
    for rid, state in ((active, "COMMITTED"), (lost, "UNKNOWN")):
        assert stored(larger, reservation_id=rid)[-1]["to_state"] == state


# --- §11 metrics failure isolation during streaming -----------------------------------------


def chunk(delta, finish=None):
    return {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "private-upstream",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def event(obj):
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


STREAM_BODY = {
    "model": "o-one",
    "messages": [{"role": "user", "content": "Hi"}],
    "max_tokens": 16,
    "stream": True,
}


@pytest.mark.asyncio
async def test_metrics_failure_during_streams_never_blocks_accounting_or_audit(
    registry_data, verified_settings, base, monkeypatch
):
    from zerocost_gateway.observability import metrics as module

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            raise httpx.ReadError("private upstream failure")

    complete = (
        event(chunk({"role": "assistant", "content": "Hi"}))
        + event(chunk({}, "stop"))
        + event(
            {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            }
        )
        + b"data: [DONE]\n\n"
    )
    replies = [httpx.ByteStream(complete), Interrupted()]

    def respond(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=replies.pop(0)
        )

    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    model["upstream_capabilities"]["streaming"] = True
    settings = audited(verified_settings, base)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic",
        registry=Registry(GatewayConfig.model_validate(registry_data)),
        stream_transport=httpx.MockTransport(respond),
    )
    service.audit.startup()

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic collector failure")

    monkeypatch.setattr(service.metrics, "_key", broken)  # every labelled update fails
    monkeypatch.setattr(module, "provider_family", broken)
    app = create_app(settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        ok = await client.post("/v1/chat/completions", headers=AUTH, json=STREAM_BODY)
        cut = await client.post("/v1/chat/completions", headers=AUTH, json=STREAM_BODY)
    assert ok.status_code == cut.status_code == 200
    assert "[DONE]" in ok.text and "[DONE]" not in cut.text
    path = settings.quota_database
    with closing(sqlite3.connect(path)) as db:
        states = [s for (s,) in db.execute("SELECT state FROM reservations ORDER BY created")]
    assert states == ["COMMITTED", "UNKNOWN"]
    for rid, (state, _) in rows(path).items():
        assert events(path, rid)[-1]["to_state"] == state  # captured despite the collector
    assert "synthetic collector failure" not in service.metrics.render()


# --- §13 sanitization on failure paths -------------------------------------------------------


def test_failure_paths_disclose_no_secret_payload_or_identifier(
    verified_settings, base, monkeypatch, caplog, capsys
):
    import logging

    from zerocost_gateway.audit import config as audit_config
    from zerocost_gateway.diagnostics import checks
    from zerocost_gateway.quotas import admin
    from zerocost_gateway.security.dispatch import request_fingerprint

    caplog.set_level(logging.DEBUG)
    settings = audited(verified_settings, base, quota_policy_file=policy_with_slots(base))
    upstream = Upstream(error=RuntimeError(SENTINEL))
    service = CompletionService(settings, upstream, lambda ref: "synthetic-secret")
    service.audit.startup()
    texts = []
    with TestClient(create_app(settings, service)) as client:
        texts.append(client.post("/v1/chat/completions", headers=AUTH, json=body()).text)
        upstream.error = None

        def ledger_failure(*args, **kwargs):
            raise sqlite3.OperationalError(SENTINEL)

        monkeypatch.setattr(outbox, "capture", ledger_failure)
        texts.append(client.post("/v1/chat/completions", headers=AUTH, json=body()).text)
        monkeypatch.undo()

        def destination_failure(*args, **kwargs):
            raise RuntimeError(SENTINEL)

        monkeypatch.setattr(AuditStore, "insert", destination_failure)
        texts.append(json.dumps(service.audit.drain()))
        monkeypatch.undo()
        texts.append(client.get("/metrics", headers=AUTH).text)
    texts.append(json.dumps(delivery.ledger_status(settings.quota_database)))
    parser = admin._parser()
    texts.append(json.dumps(admin.run(parser.parse_args(["unresolved"]), settings)))
    texts.append(json.dumps(checks.run(settings)))
    texts.append(json.dumps(audit_config.open_audit_store(settings).stats()))
    with closing(sqlite3.connect(settings.quota_database)) as db:
        texts.append(json.dumps([list(r) for r in db.execute("SELECT * FROM audit_outbox")]))
    captured = capsys.readouterr()
    texts += [caplog.text, captured.out, captured.err]
    fingerprint = request_fingerprint(CompletionRequest.model_validate(body()))
    fingerprint = fingerprint.hex() if isinstance(fingerprint, bytes) else str(fingerprint)
    joined = "\n".join(texts)
    for forbidden in (
        SENTINEL,
        "sk-test-0000",
        PROMPT,
        "synthetic-secret",
        GATEWAY_KEY,
        "example-account",
        "example-credential",
        str(base),
        fingerprint,
    ):
        assert forbidden not in joined, forbidden
    assert "Traceback" not in joined


# --- §17 offline demonstration -----------------------------------------------------------------

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "reliability_offline.py"


def test_offline_example_demonstrates_every_step(tmp_path):
    result = subprocess.run(
        [sys.executable, str(EXAMPLE)],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "reliability_offline: PASS" in result.stdout
    for step in range(1, 16):
        assert f"ok  {step}." in result.stdout
    assert SENTINEL not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_offline_example_refuses_any_zerocost_environment(tmp_path):
    result = subprocess.run(
        [sys.executable, str(EXAMPLE)],
        env={"PATH": "/usr/bin:/bin", "ZEROCOST_QUOTA_DATABASE": str(tmp_path / "q.sqlite3")},
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=TIMEOUT,
    )
    assert result.returncode != 0 and "ZEROCOST_" in result.stdout + result.stderr
    assert not (tmp_path / "q.sqlite3").exists()
