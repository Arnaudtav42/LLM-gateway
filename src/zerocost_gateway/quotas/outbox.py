"""Transactional audit outbox inside the quota ledger (M08.2, quota schema v5).

The quota ledger stays the only source of truth for enforcement and accounting. This
module only *observes* it: every function runs inside a ledger transaction opened by
``QuotaRepository`` and appends sanitized events to ``audit_outbox`` in that same
transaction, so an event commits if and only if the ledger mutation it describes commits.
Nothing here is read to authorize, reserve, route or account, except the admission check
of ``admit``, which can only refuse *new* reservations.

Activation is decided by the ledger, not by the process configuration: while
``audit_state.active = 1``, every writer of this ledger captures events, including the
documented M05 recovery commands. The v5 tables are created only when auditing is first
activated; a ledger that never enables auditing stays at schema v4.

Event identity: a random 128-bit ``event_id`` per event, generated at capture. It encodes
nothing about the request. Delivery (``audit/delivery.py``) is at-least-once; the audit
database deduplicates on ``event_id`` and refuses a conflicting duplicate.

Capacity: an unfinished reservation still owes a bounded number of mandatory events (its
"claim", ``CLAIMS``). New reservations are admitted only while
``pending + claims + ADMISSION_EVENTS <= capacity``. Mandatory transitions (dispatch,
release, expiry, reconciliation, recovery) are never refused: their events were claimed at
admission. Operational pruning is deferred when there is no free room. Coverage events
(activation, deactivation) are explicit operator actions and may exceed the capacity by
one event each. A repeated UNKNOWN -> UNKNOWN ``finish`` is the only transition whose event
was not claimed; it is refused when it does not fit (``bound_unclaimed``).
"""

import json
import uuid

from zerocost_gateway.domain.errors import AuditBackpressureError, AuditError

AUDIT_SCHEMA_VERSION = 5
EVENT_VERSION = 1
DEFAULT_OUTBOX_CAPACITY = 10_000

# kind: allowed sanitized reasons
EVENTS = {
    "coverage_started": {"audit_activated"},
    "coverage_ended": {"audit_deactivated"},
    "reservation_created": {"admitted"},
    "reservation_dispatched": {"dispatched"},
    "reservation_released": {"released_before_dispatch"},
    "reservation_expired": {"lease_expired"},
    "reservation_committed": {"usage_reconciled", "late_reconciliation"},
    "reservation_unknown": {"outcome_uncertain", "usage_missing", "orphan_recovered"},
    "concurrent_marker_cleared": {"manual_marker_clear"},
    "reservation_pruned": {"retention_window_elapsed"},
}
STATES = ("RESERVED", "DISPATCHED", "COMMITTED", "UNKNOWN", "RELEASED", "EXPIRED")

# Mandatory events an unfinished reservation may still produce:
# RESERVED: dispatch|release|expiry, then reconciliation, a late reconciliation of an
# UNKNOWN result and a manual concurrent-marker clear; DISPATCHED: the last three;
# UNKNOWN: the last two. Finalized rows owe only their (deferrable) pruning event.
CLAIMS = {"RESERVED": 4, "DISPATCHED": 3, "UNKNOWN": 2}
ADMISSION_EVENTS = 1 + CLAIMS["RESERVED"]

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS audit_state (id INTEGER PRIMARY KEY CHECK(id=1), "
    "ledger_id TEXT NOT NULL CHECK(length(ledger_id)=32), "
    "active INTEGER NOT NULL CHECK(active IN (0,1)), epoch INTEGER NOT NULL CHECK(epoch>=1), "
    "changed REAL NOT NULL, last_success REAL, last_failure REAL, last_failure_reason TEXT)",
    "CREATE TABLE IF NOT EXISTS audit_outbox (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
    "event_id TEXT UNIQUE NOT NULL CHECK(length(event_id)=32), version INTEGER NOT NULL, "
    "epoch INTEGER NOT NULL, occurred REAL NOT NULL, kind TEXT NOT NULL, "
    "reservation_id TEXT, from_state TEXT, to_state TEXT, reason TEXT NOT NULL, "
    "inflight INTEGER, quantities TEXT, detail TEXT)",
    # The documented M05 manual procedure clears only the concurrent marker of an UNKNOWN
    # reservation with raw SQL (state and ``ended`` unchanged). Capture it in that same
    # transaction. The repository itself never makes this change (``finish`` always
    # rewrites ``ended``), so no transition is captured twice.
    "CREATE TRIGGER IF NOT EXISTS audit_concurrent_marker_cleared "
    "AFTER UPDATE OF inflight ON reservations "
    "WHEN OLD.state='UNKNOWN' AND NEW.state='UNKNOWN' AND OLD.inflight=1 AND NEW.inflight=0 "
    "AND NEW.ended IS OLD.ended "
    "AND EXISTS (SELECT 1 FROM audit_state WHERE id=1 AND active=1) "
    "BEGIN INSERT INTO audit_outbox(event_id,version,epoch,occurred,kind,reservation_id,"
    "from_state,to_state,reason,inflight) VALUES(lower(hex(randomblob(16))),"
    f"{EVENT_VERSION},(SELECT epoch FROM audit_state WHERE id=1),"
    "(julianday('now')-2440587.5)*86400.0,'concurrent_marker_cleared',NEW.id,"
    "'UNKNOWN','UNKNOWN','manual_marker_clear',0); END",
)


def has_schema(conn) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='audit_state'"
        ).fetchone()
        is not None
    )


def state(conn):
    """``(ledger_id, active, epoch)`` or ``None`` when auditing was never activated."""
    if not has_schema(conn):
        return None
    return conn.execute("SELECT ledger_id,active,epoch FROM audit_state WHERE id=1").fetchone()


def is_active(conn) -> bool:
    current = state(conn)
    return bool(current is not None and current[1])


def _dump(value):
    if value is None:
        return None
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def capture(
    conn,
    now,
    kind,
    reason,
    *,
    reservation_id=None,
    from_state=None,
    to_state=None,
    inflight=None,
    quantities=None,
    detail=None,
):
    """Append one sanitized event in the caller's ledger transaction."""
    if reason not in EVENTS[kind]:
        raise ValueError("unclassified audit event")
    epoch = conn.execute("SELECT epoch FROM audit_state WHERE id=1").fetchone()[0]
    conn.execute(
        "INSERT INTO audit_outbox(event_id,version,epoch,occurred,kind,reservation_id,"
        "from_state,to_state,reason,inflight,quantities,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            uuid.uuid4().hex,
            EVENT_VERSION,
            epoch,
            now.timestamp(),
            kind,
            reservation_id,
            from_state,
            to_state,
            reason,
            None if inflight is None else int(bool(inflight)),
            _dump(quantities),
            _dump(detail),
        ),
    )


def quantities(conn, reservation_id, limits=None, *, basis=False):
    """Per-limit amounts of one reservation, from the ledger rows (never re-derived).

    ``reserved`` is the conservative estimate held at admission; ``consumed`` is what the
    ledger charged at reconciliation (``None`` until COMMITTED). With ``limits``, each item
    also carries the limit metric and, with ``basis``, its accounting basis.
    """
    known = {item.id: item for item in limits or ()}
    items = []
    for limit_id, reserved, consumed in conn.execute(
        "SELECT limit_id,reserved,consumed FROM entries WHERE reservation_id=? ORDER BY limit_id",
        (reservation_id,),
    ):
        item = {"limit": limit_id, "reserved": reserved, "consumed": consumed}
        if limit_id in known:
            item["metric"] = known[limit_id].metric
            if basis:
                item["basis"] = known[limit_id].accounting_basis
        items.append(item)
    return items


def usage_detail(usage):
    """Provider-reported token usage (the only confirmed usage), or ``None``."""
    if usage is None:
        return {"provider_usage": None}
    return {
        "provider_usage": {
            "prompt_tokens": usage.prompt_tokens,
            "completion_tokens": usage.completion_tokens,
            "total_tokens": usage.total_tokens,
        }
    }


def pressure(conn) -> tuple[int, int]:
    """``(pending events, events still owed by unfinished reservations)``."""
    pending = conn.execute("SELECT count(*) FROM audit_outbox").fetchone()[0]
    claims = 0
    for row_state, inflight, count in conn.execute(
        "SELECT state,inflight,count(*) FROM reservations "
        "WHERE state IN ('RESERVED','DISPATCHED','UNKNOWN') GROUP BY state,inflight"
    ):
        owed = CLAIMS[row_state]
        if row_state == "UNKNOWN" and not inflight:
            owed -= 1  # no concurrent marker left to clear
        claims += owed * count
    return pending, claims


def admit(conn, capacity: int) -> None:
    """Refuse a new reservation (before any dispatch) when its events might not fit."""
    pending, claims = pressure(conn)
    if pending + claims + ADMISSION_EVENTS > capacity:
        raise AuditBackpressureError()


def free(conn, capacity: int) -> int:
    pending, claims = pressure(conn)
    return max(0, capacity - pending - claims)


def activate(conn, now) -> bool:
    """Start (or resume) coverage in the caller's transaction; ``True`` if it changed.

    Creates the v5 tables if needed. Never imports history: the ``coverage_started`` event
    records only a current-state snapshot (reservation counts by state), labelled as such.
    """
    for statement in SCHEMA:
        conn.execute(statement)
    current = state(conn)
    if current is not None and current[1]:
        return False
    if current is None:
        conn.execute(
            "INSERT INTO audit_state(id,ledger_id,active,epoch,changed) VALUES(1,?,1,1,?)",
            (uuid.uuid4().hex, now.timestamp()),
        )
    else:
        conn.execute(
            "UPDATE audit_state SET active=1,epoch=epoch+1,changed=? WHERE id=1",
            (now.timestamp(),),
        )
    snapshot = {row_state: 0 for row_state in STATES}
    for row_state, count in conn.execute("SELECT state,count(*) FROM reservations GROUP BY state"):
        snapshot[row_state if row_state in snapshot else "other"] = count
    capture(
        conn,
        now,
        "coverage_started",
        "audit_activated",
        detail={
            "snapshot_not_history": True,
            # Transitions before this event (before the first coverage, or during the gap
            # since the previous coverage ended) were never recorded.
            "follows_uncovered_gap": current is not None,
            "existing_reservations": snapshot,
        },
    )
    return True


def deactivate(conn, now, *, accept_uncovered_unknown=False) -> bool:
    """End coverage in the caller's transaction; ``True`` if it changed.

    Deactivation policy (refuse rather than end coverage silently incomplete):

    - pending outbox events: refused (``deactivation_pending_events``). Deliver them first,
      so the ended coverage period is complete in the audit database; a destination that
      is unavailable or full therefore also refuses deactivation.
    - RESERVED or DISPATCHED reservations: refused (``deactivation_open_reservations``).
      Their outcome is still to come; stop the gateway and let it finish or recover first.
    - UNKNOWN reservations: refused (``deactivation_unknown_reservations``) unless the
      operator explicitly accepts that their later transitions (late reconciliation,
      manual marker clear, pruning) will not be recorded; the ``coverage_ended`` event
      then states ``coverage_complete: false`` with the uncovered counts.

    Nothing is deleted and no quota row changes: the outbox keeps every event, and
    reconciliation of any reservation stays possible after deactivation (it is simply
    not recorded while coverage is off).
    """
    if not is_active(conn):
        return False
    if conn.execute("SELECT count(*) FROM audit_outbox").fetchone()[0]:
        raise AuditError("deactivation_pending_events")
    counts = dict(
        conn.execute(
            "SELECT state,count(*) FROM reservations "
            "WHERE state IN ('RESERVED','DISPATCHED','UNKNOWN') GROUP BY state"
        ).fetchall()
    )
    if counts.get("RESERVED") or counts.get("DISPATCHED"):
        raise AuditError("deactivation_open_reservations")
    unknown = counts.get("UNKNOWN", 0)
    if unknown and not accept_uncovered_unknown:
        raise AuditError("deactivation_unknown_reservations")
    markers = conn.execute(
        "SELECT count(*) FROM reservations WHERE state='UNKNOWN' AND inflight=1"
    ).fetchone()[0]
    capture(
        conn,
        now,
        "coverage_ended",
        "audit_deactivated",
        detail={
            "coverage_complete": unknown == 0,
            "uncovered_unknown_reservations": unknown,
            "uncovered_concurrent_markers": markers,
        },
    )
    conn.execute("UPDATE audit_state SET active=0,changed=? WHERE id=1", (now.timestamp(),))
    return True


def bound_unclaimed(conn, capacity: int) -> None:
    """Refuse a transition whose event was not claimed at admission when it does not fit.

    Only a repeated UNKNOWN -> UNKNOWN ``finish`` (missing usage again) produces such an
    event: it reconciles nothing (the reservation stays conservatively charged), so it is
    refused (rolled back, ledger unchanged) rather than exceed the outbox capacity.
    """
    pending, claims = pressure(conn)
    if pending + claims > capacity:
        raise AuditBackpressureError()
