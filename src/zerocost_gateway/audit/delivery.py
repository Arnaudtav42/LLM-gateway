"""Bounded, at-least-once transfer from the ledger outbox to the audit database (M08.2).

One drain repeats three short steps, never nesting two databases' transactions:

1. read up to ``BATCH`` pending events from the ledger outbox (read transaction, closed);
2. insert them into the audit database and commit (``AuditStore.insert``: idempotent on
   ``event_id``; a conflicting duplicate is an integrity error);
3. only then delete exactly the persisted events from the outbox (acknowledgment).

A crash or failure before step 2 commits leaves every event pending. A crash between 2 and
3 leaves already persisted events pending: the next drain re-delivers them as identical
duplicates, which are ignored and then acknowledged, so history is never duplicated. This
is at-least-once delivery with idempotent insertion, not distributed exactly-once.

Failures are sanitized reasons recorded in the ledger (``audit_state``) on a best-effort
basis; they never touch quota rows, never retry in a loop (one attempt per drain call) and
never call a provider. A drain is bounded by ``max_events``. No quota transaction is held
open while the audit database is written.
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path

from zerocost_gateway.domain.errors import AuditError, AuditIntegrityError
from zerocost_gateway.quotas import outbox

BATCH = 500
MAX_DRAIN = 100_000
FAILURES = (
    "destination_busy",
    "destination_unavailable",
    "destination_full",
    "integrity_conflict",
    "ledger_unavailable",
)
EVENT_COLUMNS = (
    "seq",
    "event_id",
    "version",
    "epoch",
    "occurred",
    "kind",
    "reservation_id",
    "from_state",
    "to_state",
    "reason",
    "inflight",
    "quantities",
    "detail",
)


def connect_ledger(path, *, read_only, timeout=3.0):
    """Open an existing ledger (never create one); read-only commands use ``mode=ro``."""
    if not Path(path).is_file():
        raise AuditError("ledger_missing")
    mode = "ro" if read_only else "rw"
    try:
        conn = sqlite3.connect(
            Path(path).resolve().as_uri() + f"?mode={mode}",
            uri=True,
            timeout=timeout,
            isolation_level=None,
        )
    except sqlite3.Error:
        raise AuditError("ledger_unavailable") from None
    conn.row_factory = sqlite3.Row
    return conn


def ledger_status(path) -> dict:
    """Read-only outbox status of one ledger (no write, no migration)."""
    try:
        with closing(connect_ledger(path, read_only=True)) as conn:
            conn.execute("BEGIN")
            version = conn.execute("PRAGMA user_version").fetchone()[0]
            if not outbox.has_schema(conn):
                return {"schema_version": version, "audit_schema": False, "active": False}
            row = conn.execute(
                "SELECT ledger_id,active,epoch,changed,last_success,last_failure,"
                "last_failure_reason FROM audit_state WHERE id=1"
            ).fetchone()
            pending, claims = outbox.pressure(conn)
            oldest = conn.execute("SELECT min(occurred) FROM audit_outbox").fetchone()[0]
            return {
                "schema_version": version,
                "audit_schema": True,
                "ledger_id": row["ledger_id"],
                "active": bool(row["active"]),
                "coverage_epoch": row["epoch"],
                "coverage_changed": row["changed"],
                "pending_events": pending,
                "claimed_events": claims,
                "oldest_pending": oldest,
                "last_success": row["last_success"],
                "last_failure": row["last_failure"],
                "last_failure_reason": row["last_failure_reason"],
            }
    except AuditError:
        raise
    except sqlite3.Error:
        raise AuditError("ledger_unavailable") from None


def _pending(path, limit):
    with closing(connect_ledger(path, read_only=False)) as conn:
        conn.execute("BEGIN")
        current = outbox.state(conn)
        if current is None:
            raise AuditError("not_active")
        rows = conn.execute(
            f"SELECT {','.join(EVENT_COLUMNS)} FROM audit_outbox ORDER BY seq LIMIT ?", (limit,)
        ).fetchall()
        return current[0], [dict(row) for row in rows]


def _acknowledge(path, event_ids, now):
    with closing(connect_ledger(path, read_only=False)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("DELETE FROM audit_outbox WHERE event_id=?", [(i,) for i in event_ids])
        conn.execute("UPDATE audit_state SET last_success=? WHERE id=1", (now,))
        conn.commit()


def _record_failure(path, reason, now):
    """Best effort: a busy ledger only loses this status update, never an event."""
    try:
        with closing(connect_ledger(path, read_only=False)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE audit_state SET last_failure=?,last_failure_reason=? WHERE id=1",
                (now, reason),
            )
            conn.commit()
    except (AuditError, sqlite3.Error, OSError):
        pass


def drain(ledger_path, store, *, max_events=BATCH, clock=time.time) -> dict:
    """Deliver at most ``max_events`` pending events; returns a sanitized summary."""
    if not isinstance(max_events, int) or not 0 < max_events <= MAX_DRAIN:
        raise AuditError("configuration")
    delivered, failure = 0, None
    while delivered < max_events:
        requested = min(BATCH, max_events - delivered)
        try:
            ledger_id, events = _pending(ledger_path, requested)
        except AuditError as exc:
            failure = exc.reason if exc.reason in FAILURES else "ledger_unavailable"
            break
        except sqlite3.Error:
            failure = "ledger_unavailable"
            break
        if not events:
            break
        try:
            persisted, full = store.insert(ledger_id, events)
        except AuditIntegrityError:
            failure = "integrity_conflict"
            break
        except AuditError as exc:
            failure = exc.reason if exc.reason in FAILURES else "destination_unavailable"
            break
        if persisted:
            try:
                _acknowledge(ledger_path, persisted, float(clock()))
            except (AuditError, sqlite3.Error, OSError):
                failure = "ledger_unavailable"  # persisted events are re-delivered later
                break
            delivered += len(persisted)
        if full:
            failure = "destination_full"
            break
        if len(events) < requested:
            break  # the outbox is empty
    if failure is not None:
        _record_failure(ledger_path, failure, float(clock()))
    remaining = None
    try:
        remaining = ledger_status(ledger_path).get("pending_events")
    except AuditError:
        pass
    return {"delivered": delivered, "failure": failure, "pending_events": remaining}
