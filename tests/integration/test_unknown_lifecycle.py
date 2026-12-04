"""M06.2 audit: lifecycle of UNKNOWN reservations (existing behaviour; no new subsystem).

These tests pin what the implementation does today:
- An UNKNOWN reservation is charged its full reserved amount against every limit it
  entered, in each window that contains it.
- Restart and evidence renewal do not release it.
- It stops counting only when a window no longer contains it. A concurrent slot is held
  until the documented manual marker clear.
- ``cleanup`` permanently prunes finalized rows (UNKNOWN included) once the longest
  configured window can no longer use them. Audit history therefore needs an owner
  backup (documented in M06_VALIDATION_REPORT §27).
Synthetic database and clock only.
"""

import sqlite3
import uuid
from datetime import datetime, timedelta, timezone

from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


def limit(ident, metric, capacity, window):
    return QuotaLimit.model_validate(
        {
            "id": ident,
            "scope_id": "life",
            "metric": metric,
            "capacity": capacity,
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
            "allow_estimates": metric == "TOKENS",
        }
    )


LIMITS = (
    limit("hour-requests", "REQUESTS", 10, {"type": "rolling", "duration_seconds": 3600}),
    limit("day-tokens", "TOKENS", 10_000, {"type": "rolling", "duration_seconds": 86400}),
    limit("slots", "CONCURRENT_REQUESTS", 2, {"type": "concurrent"}),
)
DEMAND = {"hour-requests": 1, "day-tokens": 400, "slots": 1}


def unknown_reservation(repo, limits=LIMITS, inflight=True):
    rid = repo.reserve(limits, {k: DEMAND[k] for k in (x.id for x in limits)}, uuid.uuid4().hex)
    repo.dispatch(rid)
    repo.finish(rid, limits, None, unknown=True, inflight=inflight)
    return rid


def charged(repo, limits=LIMITS):
    entries = repo.availability(limits, {x.id: DEMAND[x.id] for x in limits})
    return {e["limit_id"]: (e["reserved"], e["unknown"]) for e in entries}


def rows(path):
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        return db.execute("SELECT id,state,inflight FROM reservations ORDER BY id").fetchall()


def test_unknown_is_charged_in_every_relevant_window_and_survives_restart(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    repo = QuotaRepository(path, clock=clock)
    rid = unknown_reservation(repo)
    expected = {"hour-requests": (1, 1), "day-tokens": (400, 400), "slots": (1, 0)}
    assert charged(repo) == expected
    restarted = QuotaRepository(path, clock=clock)  # restart: init, recover, cleanup
    restarted.recover()
    assert restarted.cleanup(LIMITS) == 0
    assert charged(restarted) == expected and rows(path) == [(rid, "UNKNOWN", 1)]


def test_window_expiry_releases_only_the_expired_windows(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    repo = QuotaRepository(path, clock=clock)
    rid = unknown_reservation(repo)
    clock.now = T0 + timedelta(hours=2)  # the hourly window no longer contains it
    assert charged(repo) == {"hour-requests": (0, 0), "day-tokens": (400, 400), "slots": (1, 0)}
    clock.now = T0 + timedelta(days=2)
    # The concurrent slot has no window: it stays held until manual review.
    assert charged(repo) == {"hour-requests": (0, 0), "day-tokens": (0, 0), "slots": (1, 0)}
    assert rows(path) == [(rid, "UNKNOWN", 1)]


def test_cleanup_prunes_finalized_unknown_only_after_the_longest_window(tmp_path):
    """Retention is bounded by design: this is why the owner must back up audit history."""
    path, clock = tmp_path / "q.sqlite3", Clock()
    repo = QuotaRepository(path, clock=clock)
    windowed = LIMITS[:2]
    rid = unknown_reservation(repo, windowed, inflight=False)
    clock.now = T0 + timedelta(hours=23)
    assert repo.cleanup(windowed) == 0 and rows(path) == [(rid, "UNKNOWN", 0)]
    clock.now = T0 + timedelta(days=1, minutes=1)
    assert repo.cleanup(windowed) == 1 and rows(path) == []


def test_cleanup_keeps_in_flight_concurrent_unknown(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    repo = QuotaRepository(path, clock=clock)
    slot = unknown_reservation(repo)  # in a concurrent limit, inflight
    other = unknown_reservation(repo, inflight=False)  # finalized, not in flight
    clock.now = T0 + timedelta(days=30)
    assert repo.cleanup(LIMITS) == 1
    assert rows(path) == [(slot, "UNKNOWN", 1)] and other not in {r[0] for r in rows(path)}


def test_documented_manual_recovery_clears_only_the_concurrent_marker(tmp_path):
    """The M05_SECURITY.md step-5 statement, applied after independent evidence review."""
    path, clock = tmp_path / "q.sqlite3", Clock()
    repo = QuotaRepository(path, clock=clock)
    rid = unknown_reservation(repo)
    with sqlite3.connect(path) as db:
        entries_before = db.execute("SELECT * FROM entries ORDER BY limit_id").fetchall()
    with sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3) as db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        changed = db.execute(
            "UPDATE reservations SET inflight=0 WHERE id=? AND state='UNKNOWN' AND inflight=1",
            (rid,),
        ).rowcount
        db.commit()
    assert changed == 1
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM entries ORDER BY limit_id").fetchall() == entries_before
    # Request and token amounts stay UNKNOWN and charged; only the slot is freed.
    assert charged(repo) == {"hour-requests": (1, 1), "day-tokens": (400, 400), "slots": (0, 0)}
    assert rows(path) == [(rid, "UNKNOWN", 0)]
    # A second application matches nothing (idempotent, no other state is touched).
    with sqlite3.connect(path) as db:
        assert (
            db.execute(
                "UPDATE reservations SET inflight=0 WHERE id=? AND state='UNKNOWN' AND inflight=1",
                (rid,),
            ).rowcount
            == 0
        )
