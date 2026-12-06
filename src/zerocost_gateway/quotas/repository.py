"""Transactional SQLite accounting. No request or credential payloads are persisted.

M08.2: when the ledger's audit outbox is active (schema v5, ``quotas/outbox.py``), each
mutating transaction below also appends sanitized audit events, in the same transaction.
Enforcement, quantities, states, windows and pins are unchanged; the only behavioural
additions are the admission check of ``reserve`` (refuses a new reservation when the
outbox has no room for its events) and the bounded deferral of pruning in ``cleanup``
(when the outbox has no free room). Neither runs while auditing is inactive.
"""

import fcntl
import hashlib
import json
import math
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from zerocost_gateway.domain.errors import (
    AuditError,
    InvalidReservationError,
    LocalQuotaExhausted,
    QuotaConfigurationError,
    QuotaPersistenceError,
    QuotaRecoveryRefused,
)
from zerocost_gateway.quotas import outbox
from zerocost_gateway.quotas.windows import bounds

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY CHECK(id=1), "
    "last_time REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS definitions (id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS policy_revisions "
    "(limit_id TEXT PRIMARY KEY REFERENCES definitions(id), signature TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS scope_revisions "
    "(scope_id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS target_revisions "
    "(target_id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS reservations (id TEXT PRIMARY KEY, "
    "request_id TEXT UNIQUE NOT NULL, "
    "state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, ended REAL, "
    "inflight INTEGER NOT NULL DEFAULT 0)",
    "CREATE TABLE IF NOT EXISTS entries (reservation_id TEXT NOT NULL REFERENCES reservations(id), "
    "limit_id TEXT NOT NULL REFERENCES definitions(id), scope_id TEXT NOT NULL, "
    "reserved INTEGER NOT NULL CHECK(reserved>=0), consumed INTEGER CHECK(consumed>=0), "
    "PRIMARY KEY(reservation_id,limit_id))",
    "CREATE INDEX IF NOT EXISTS entries_limit ON entries(limit_id,reservation_id)",
    "CREATE TABLE IF NOT EXISTS cooldowns (scope_id TEXT PRIMARY KEY, until REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS target_cooldowns (target_id TEXT PRIMARY KEY, until REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS recovery_cursor "
    "(id INTEGER PRIMARY KEY CHECK(id=1), last_id TEXT NOT NULL)",
    # v4: renewable quota evidence, pinned separately from the enforcement identity.
    "CREATE TABLE IF NOT EXISTS evidence_revisions "
    "(limit_id TEXT PRIMARY KEY REFERENCES definitions(id), verified_at REAL NOT NULL, "
    "expires_at REAL NOT NULL, reference TEXT NOT NULL)",
)
SCHEMA_VERSION = 4
# policy_revisions.format: 1 = legacy (v3) hash of every QuotaLimit field, evidence
# included; 2 = enforcement identity only (see ``enforcement_signature``).
PIN_FORMAT_LEGACY, PIN_FORMAT_ENFORCEMENT = 1, 2
# Renewable provenance: excluded from the enforcement identity, pinned in evidence_revisions.
EVIDENCE_FIELDS = frozenset({"verified_at", "expires_at", "source_reference"})


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def legacy_policy_signature(limit):
    """The v3 pin: every QuotaLimit field, including renewable evidence."""
    return _digest(limit.model_dump(mode="json"))


def enforcement_signature(limit):
    """Every field that affects enforcement; evidence dates and reference excluded.

    Kept: id, scope, metric, capacity, window (type, duration, anchor, timezone),
    accounting basis, source kind, enabled, allow_estimates, and whether the limit
    carries dated evidence at all (so expiry checks cannot be dropped by removing dates).
    """
    identity = limit.model_dump(mode="json", exclude=EVIDENCE_FIELDS)
    identity["evidence_dated"] = limit.verified_at is not None
    return _digest(identity)


def evidence_record(limit):
    """(verified_at, expires_at, reference digest); the raw reference is never stored."""
    return (
        limit.verified_at.timestamp(),
        limit.expires_at.timestamp(),
        hashlib.sha256((limit.source_reference or "").encode()).hexdigest(),
    )


def utc_now():
    return datetime.now(timezone.utc)


class QuotaRepository:
    def __init__(
        self,
        path,
        *,
        clock=utc_now,
        timeout=3.0,
        read_only=False,
        audit=None,
        audit_capacity=outbox.DEFAULT_OUTBOX_CAPACITY,
    ):
        """``audit``: ``True`` activates the outbox (v4 to v5, once), ``False`` refuses a
        ledger whose outbox is active (contradictory configuration), ``None`` (trusted
        local tooling) follows the ledger. Capture is always decided by the ledger.
        """
        self.path, self.clock, self.timeout, self.read_only = str(path), clock, timeout, read_only
        self.audit_capacity = audit_capacity
        if read_only:
            if not Path(self.path).is_file():
                raise QuotaPersistenceError()
            return
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self.initialization_lock(), closing(self._connect()) as conn:
                # M09.1: refuse an unsupported (future) schema before any persistent
                # change: switching to WAL rewrites the database header, so the version
                # is read first (and read again inside the write transaction below).
                if conn.execute("PRAGMA user_version").fetchone()[0] not in range(
                    outbox.AUDIT_SCHEMA_VERSION + 1
                ):
                    raise QuotaPersistenceError()
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                        raise QuotaPersistenceError()
                conn.execute("BEGIN IMMEDIATE")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version not in range(outbox.AUDIT_SCHEMA_VERSION + 1):
                    raise QuotaPersistenceError()  # unsupported (future) schema
                # One transaction: additive DDL only; any failure rolls everything back.
                for statement in SCHEMA:
                    conn.execute(statement)
                columns = {row[1] for row in conn.execute("PRAGMA table_info(reservations)")}
                for name in ("logical_request_id", "target_id", "target_fingerprint"):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE reservations ADD COLUMN {name} TEXT")
                # Existing pins keep format 1 (legacy) until verified against the
                # configuration that produced them; they are never rewritten blindly.
                if not self._pin_format(conn):
                    conn.execute(
                        "ALTER TABLE policy_revisions ADD COLUMN format INTEGER NOT NULL "
                        f"DEFAULT {PIN_FORMAT_LEGACY}"
                    )
                # M08.2: v5 adds only the audit outbox tables and trigger, and only when
                # auditing is activated. Same transaction: all or nothing.
                audited = version == outbox.AUDIT_SCHEMA_VERSION
                if audited and outbox.state(conn) is None:
                    raise QuotaPersistenceError()  # a v5 ledger without its audit state
                if audit is True:
                    if not outbox.is_active(conn):
                        outbox.activate(conn, self._time(conn, write=True))
                    audited = True
                elif audit is False and audited and outbox.is_active(conn):
                    raise AuditError("active_on_ledger")
                conn.execute(
                    "PRAGMA user_version="
                    f"{outbox.AUDIT_SCHEMA_VERSION if audited else SCHEMA_VERSION}"
                )
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def deactivate_audit(self, *, accept_uncovered_unknown=False) -> bool:
        """End audit coverage (explicit operator action; policy: ``outbox.deactivate``)."""
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                if not outbox.is_active(conn):
                    return False
                outbox.deactivate(
                    conn,
                    self._time(conn, write=True),
                    accept_uncovered_unknown=accept_uncovered_unknown,
                )
                conn.commit()
                return True
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    @staticmethod
    def _pin_format(conn):
        """Whether the v4 pin format column and evidence table exist (False on read-only v3)."""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(policy_revisions)")}
        tables = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='evidence_revisions'"
        ).fetchone()
        return "format" in columns and tables is not None

    @contextmanager
    def initialization_lock(self):
        """Serialize initial WAL/schema setup across local processes with a bounded wait."""
        with Path(self.path + ".init.lock").open("a+b") as lock_file:
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise QuotaPersistenceError() from None
                    time.sleep(0.01)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def _connect(self):
        if self.read_only:
            conn = sqlite3.connect(
                Path(self.path).resolve().as_uri() + "?mode=ro",
                uri=True,
                timeout=self.timeout,
                isolation_level=None,
            )
        else:
            conn = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _time(self, conn, *, write):
        # Establish the SQLite snapshot before reading the wall clock. Otherwise a
        # concurrent writer can commit a newer timestamp between these two reads.
        last = conn.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
        now = self.clock()
        if now.utcoffset() is None:
            raise QuotaPersistenceError()
        timestamp = now.timestamp()
        if last and timestamp < last[0]:
            raise QuotaPersistenceError()
        if write:
            conn.execute(
                "INSERT INTO metadata(id,last_time) VALUES(1,?) "
                "ON CONFLICT(id) DO UPDATE SET last_time=excluded.last_time",
                (timestamp,),
            )
        return now.astimezone(timezone.utc)

    def _definitions(self, conn, limits, now, *, write=True):
        """Pin enforced limit definitions; refuse changes to limits or scopes already used.

        Only enabled limits are pinned: a disabled limit is never enforced. A pin whose
        limit (or scope) is not referenced by any usage entry is not active yet and is
        replaced in the same transaction; this lets a provider configured later (for
        example from a template whose limits were registered while disabled) be enabled
        without touching existing accounting. Once a reservation references a limit or
        scope, its enforcement identity is frozen: any change is refused with a sanitized
        reason.

        Evidence (``verified_at``, ``expires_at``, ``source_reference``) is renewable
        without touching accounting, but only forward: on a used limit a change requires a
        strictly newer ``verified_at`` that is not in the future. Expiry is still enforced
        at dispatch by ``QuotaManager.policies``.
        """
        limits = [limit for limit in limits if limit.enabled]
        scoped = {}
        existing_scopes = set()
        v4 = self._pin_format(conn)

        def used(column, value):
            return (
                conn.execute(f"SELECT 1 FROM entries WHERE {column}=? LIMIT 1", (value,)).fetchone()
                is not None
            )

        for limit in limits:
            scoped.setdefault(limit.scope_id, []).append(limit.id)
            # The original signature preserves compatibility with earlier usage rows.
            policy = limit.model_dump(
                mode="json", include={"scope_id", "metric", "window", "accounting_basis"}
            )
            signature = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
            enforcement = enforcement_signature(limit)
            row = conn.execute(
                "SELECT signature FROM definitions WHERE id=?", (limit.id,)
            ).fetchone()
            revision = conn.execute(
                "SELECT signature,"
                + ("format" if v4 else str(PIN_FORMAT_LEGACY))
                + " FROM policy_revisions WHERE limit_id=?",
                (limit.id,),
            ).fetchone()
            legacy = revision is not None and revision[1] == PIN_FORMAT_LEGACY
            if revision is not None and revision[1] not in (
                PIN_FORMAT_LEGACY,
                PIN_FORMAT_ENFORCEMENT,
            ):
                raise QuotaConfigurationError("unsupported_pin_format", limit.id)
            definition_changed = bool(row and row[0] != signature)
            revision_changed = revision is not None and revision[0] != (
                legacy_policy_signature(limit) if legacy else enforcement
            )
            changed = definition_changed or revision_changed
            active = bool((row or revision) and used("limit_id", limit.id))
            if changed and active:
                # A legacy pin hashes evidence too: a mismatch cannot tell a renewal from
                # an enforcement change, so it fails closed until migrated (see M06.2).
                reason = (
                    "legacy_pin_mismatch"
                    if legacy and not definition_changed
                    else "active_limit_modified"
                )
                raise QuotaConfigurationError(reason, limit.id)
            if row and not revision and active and not write:
                raise QuotaConfigurationError("incomplete_pin", limit.id)
            if row and not changed:
                existing_scopes.add(limit.scope_id)
            dated = limit.verified_at is not None
            stored = (
                conn.execute(
                    "SELECT verified_at,expires_at,reference FROM evidence_revisions "
                    "WHERE limit_id=?",
                    (limit.id,),
                ).fetchone()
                if v4
                else None
            )
            current = evidence_record(limit) if dated else None
            if active and dated and stored is not None:
                if current[0] < stored[0]:
                    raise QuotaConfigurationError("limit_evidence_regressed", limit.id)
                if current[0] == stored[0] and current != tuple(stored):
                    raise QuotaConfigurationError("limit_evidence_not_reverified", limit.id)
            if write:
                if changed:
                    # Never used: no accounting depends on the previous definition.
                    conn.execute(
                        "UPDATE definitions SET signature=? WHERE id=?", (signature, limit.id)
                    )
                if changed or legacy:
                    # A legacy pin reaches here only if it was reproduced exactly by this
                    # configuration (or was never used), so conversion loses nothing.
                    conn.execute(
                        "UPDATE policy_revisions SET signature=?,format=? WHERE limit_id=?",
                        (enforcement, PIN_FORMAT_ENFORCEMENT, limit.id),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO definitions(id,signature) VALUES(?,?)",
                    (limit.id, signature),
                )
                conn.execute(
                    "INSERT OR IGNORE INTO policy_revisions(limit_id,signature,format) "
                    "VALUES(?,?,?)",
                    (limit.id, enforcement, PIN_FORMAT_ENFORCEMENT),
                )
                if not dated:
                    conn.execute("DELETE FROM evidence_revisions WHERE limit_id=?", (limit.id,))
                elif current[0] <= now.timestamp() and (
                    stored is None or not active or current[0] > stored[0]
                ):
                    # Future-dated evidence is never recorded (and is refused at dispatch).
                    conn.execute(
                        "INSERT INTO evidence_revisions(limit_id,verified_at,expires_at,"
                        "reference) VALUES(?,?,?,?) ON CONFLICT(limit_id) DO UPDATE SET "
                        "verified_at=excluded.verified_at,expires_at=excluded.expires_at,"
                        "reference=excluded.reference",
                        (limit.id, *current),
                    )
        for scope_id, limit_ids in scoped.items():
            signature = hashlib.sha256(json.dumps(sorted(limit_ids)).encode()).hexdigest()
            row = conn.execute(
                "SELECT signature FROM scope_revisions WHERE scope_id=?", (scope_id,)
            ).fetchone()
            changed = row and row[0] != signature
            if changed and used("scope_id", scope_id):
                raise QuotaConfigurationError("active_scope_modified", scope_id)
            if not write and not row and scope_id in existing_scopes:
                if used("scope_id", scope_id):
                    raise QuotaConfigurationError("incomplete_pin", scope_id)
            if write:
                if changed:
                    conn.execute(
                        "UPDATE scope_revisions SET signature=? WHERE scope_id=?",
                        (signature, scope_id),
                    )
                conn.execute(
                    "INSERT OR IGNORE INTO scope_revisions(scope_id,signature) VALUES(?,?)",
                    (scope_id, signature),
                )

    def _target_revision(self, conn, binding):
        value = (binding.target_fingerprint, sorted(binding.scope_ids))
        signature = hashlib.sha256(json.dumps(value).encode()).hexdigest()
        row = conn.execute(
            "SELECT signature FROM target_revisions WHERE target_id=?", (binding.target_id,)
        ).fetchone()
        if row and row[0] != signature:
            raise InvalidReservationError()
        conn.execute(
            "INSERT OR IGNORE INTO target_revisions(target_id,signature) VALUES(?,?)",
            (binding.target_id, signature),
        )

    def _availability(self, conn, limits, demand, now):
        details = []
        for limit in limits:
            start, end = bounds(limit.window, now)
            rows = conn.execute(
                "SELECT e.reserved,e.consumed,r.state,r.created,r.ended,r.inflight "
                "FROM entries e JOIN reservations r ON r.id=e.reservation_id WHERE e.limit_id=?",
                (limit.id,),
            ).fetchall()
            used = reserved = unknown = 0
            # M08.3 (presentation only): event times of finalized usage still inside a
            # rolling window, to tell the earliest partial release from a full release.
            events = []
            in_flight = False
            for row in rows:
                state = row["state"]
                if state in {"RELEASED", "EXPIRED"}:
                    continue
                if limit.metric == "CONCURRENT_REQUESTS":
                    if state in {"RESERVED", "DISPATCHED"} or (
                        state == "UNKNOWN" and row["inflight"]
                    ):
                        reserved += row["reserved"]
                    continue
                # In-flight reservations carry into every new window until finalized.
                if state in {"RESERVED", "DISPATCHED"}:
                    reserved += row["reserved"]
                    in_flight = True
                    continue
                event = max(row["created"], row["ended"] or row["created"])
                if start is not None and event < start.timestamp():
                    continue
                if end is not None and row["created"] >= end.timestamp():
                    continue
                if state == "UNKNOWN":
                    reserved += row["reserved"]
                    unknown += row["reserved"]
                    events.append(event)
                elif state == "COMMITTED":
                    used += row["consumed"]
                    events.append(event)
            cooldown = conn.execute(
                "SELECT until FROM cooldowns WHERE scope_id=?", (limit.scope_id,)
            ).fetchone()
            cooling = bool(cooldown and cooldown[0] > now.timestamp())
            quota_available = used + reserved + demand[limit.id] <= limit.capacity
            next_time = None
            if not quota_available and demand[limit.id] <= limit.capacity:
                # Active reservations can span the reset; only finalized usage has a known end.
                if end is not None and reserved == unknown:
                    next_time = end
            elif quota_available and cooling:
                next_time = now
            if next_time is not None and cooling:
                next_time = max(next_time, datetime.fromtimestamp(cooldown[0], timezone.utc))
            earliest_release = full_release = None
            if limit.window.type == "rolling" and events:
                span = limit.window.duration_seconds
                earliest_release = datetime.fromtimestamp(min(events) + span, timezone.utc)
                if not in_flight:  # in-flight work has no known end
                    full_release = datetime.fromtimestamp(max(events) + span, timezone.utc)
            details.append(
                {
                    "limit_id": limit.id,
                    "metric": limit.metric,
                    "window": limit.window.type,
                    "capacity": limit.capacity,
                    "used": used,
                    "reserved": reserved,
                    "unknown": unknown,
                    "remaining": max(0, limit.capacity - used - reserved),
                    "required": demand[limit.id],
                    "available": not cooling and quota_available,
                    "reset_at": end.isoformat() if end else None,
                    "earliest_release_at": (
                        earliest_release.isoformat() if earliest_release else None
                    ),
                    "full_release_at": full_release.isoformat() if full_release else None,
                    "next_eligible_at": next_time.isoformat() if next_time else None,
                    "cooldown_until": (
                        datetime.fromtimestamp(cooldown[0], timezone.utc).isoformat()
                        if cooling
                        else None
                    ),
                }
            )
        return details

    def availability(self, limits, demand):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN")
                now = self._time(conn, write=False)
                self._definitions(conn, limits, now, write=False)
                return self._availability(conn, limits, demand, now)
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def check_cooldowns(self, scopes):
        """Recheck scope cooldowns after reservation, without counting our own reservation twice."""
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN")
                now = self._time(conn, write=False).timestamp()
                for scope in scopes:
                    row = conn.execute(
                        "SELECT until FROM cooldowns WHERE scope_id=?", (scope,)
                    ).fetchone()
                    if row and row[0] > now:
                        raise LocalQuotaExhausted(min(86400, math.ceil(row[0] - now)))
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def target_cooldown(self, target_id):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN")
                now = self._time(conn, write=False).timestamp()
                row = conn.execute(
                    "SELECT until FROM target_cooldowns WHERE target_id=? AND until>?",
                    (target_id, now),
                ).fetchone()
                return row[0] if row else None
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def reserve(self, limits, demand, request_id, lease_seconds=300, *, binding=None):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                self._definitions(conn, limits, now)
                self._recover(conn, now)
                details = self._availability(conn, limits, demand, now)
                exhausted = [item for item in details if not item["available"]]
                if exhausted:
                    retry = None
                    if all(item["next_eligible_at"] for item in exhausted):
                        eligible = max(
                            datetime.fromisoformat(item["next_eligible_at"]) for item in exhausted
                        )
                        seconds = math.ceil((eligible - now).total_seconds())
                        if 0 < seconds <= 86400:
                            retry = seconds
                    raise LocalQuotaExhausted(retry)
                audited = outbox.is_active(conn)
                if audited:
                    # New work only, before any insert or dispatch (M08.2 backpressure).
                    outbox.admit(conn, self.audit_capacity)
                reservation_id = uuid.uuid4().hex
                if binding is not None and (
                    request_id != binding.attempt_id
                    or not binding.logical_request_id
                    or not binding.target_id
                    or not binding.target_fingerprint
                    or set(binding.scope_ids) != {item.scope_id for item in limits}
                ):
                    raise InvalidReservationError()
                if binding is not None:
                    self._target_revision(conn, binding)
                conn.execute(
                    "INSERT INTO reservations(id,request_id,state,created,expires,"
                    "logical_request_id,target_id,target_fingerprint) "
                    "VALUES(?,?, 'RESERVED',?,?,?,?,?)",
                    (
                        reservation_id,
                        request_id,
                        now.timestamp(),
                        (now + timedelta(seconds=lease_seconds)).timestamp(),
                        binding.logical_request_id if binding else None,
                        binding.target_id if binding else None,
                        binding.target_fingerprint if binding else None,
                    ),
                )
                conn.executemany(
                    "INSERT INTO entries(reservation_id,limit_id,scope_id,reserved) "
                    "VALUES(?,?,?,?)",
                    [
                        (reservation_id, limit.id, limit.scope_id, demand[limit.id])
                        for limit in limits
                    ],
                )
                if audited:
                    outbox.capture(
                        conn,
                        now,
                        "reservation_created",
                        "admitted",
                        reservation_id=reservation_id,
                        to_state="RESERVED",
                        inflight=False,
                        quantities=outbox.quantities(conn, reservation_id, limits),
                    )
                conn.commit()
                return reservation_id
        except sqlite3.IntegrityError:
            raise QuotaConfigurationError() from None
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def _recover(self, conn, now):
        audited = outbox.is_active(conn)
        # The same bounded batch as before, selected first so each expiry can be audited.
        expired = [
            row[0]
            for row in conn.execute(
                "SELECT id FROM reservations WHERE state='RESERVED' AND expires<=? LIMIT 256",
                (now.timestamp(),),
            ).fetchall()
        ]
        for reservation_id in expired:
            conn.execute(
                "UPDATE reservations SET state='EXPIRED',ended=? WHERE id=? AND state='RESERVED'",
                (now.timestamp(), reservation_id),
            )
            if audited:
                outbox.capture(
                    conn,
                    now,
                    "reservation_expired",
                    "lease_expired",
                    reservation_id=reservation_id,
                    from_state="RESERVED",
                    to_state="EXPIRED",
                    inflight=False,
                )
        # A POSIX lock is held from before dispatch until reconciliation completes.
        # A nonblocking lock acquired here proves no local worker holds that reservation.
        cursor = conn.execute("SELECT last_id FROM recovery_cursor WHERE id=1").fetchone()
        last_id = cursor[0] if cursor else ""
        rows = conn.execute(
            "SELECT id FROM reservations WHERE state='DISPATCHED' AND id>? ORDER BY id LIMIT 256",
            (last_id,),
        ).fetchall()
        if not rows and last_id:
            rows = conn.execute(
                "SELECT id FROM reservations WHERE state='DISPATCHED' ORDER BY id LIMIT 256"
            ).fetchall()
        if rows:
            conn.execute(
                "INSERT INTO recovery_cursor(id,last_id) VALUES(1,?) "
                "ON CONFLICT(id) DO UPDATE SET last_id=excluded.last_id",
                (rows[-1][0],),
            )
        for row in rows:
            try:
                with self.execution_lock(row[0]):
                    changed = conn.execute(
                        "UPDATE reservations SET state='UNKNOWN',ended=?,inflight=1 "
                        "WHERE id=? AND state='DISPATCHED'",
                        (now.timestamp(), row[0]),
                    ).rowcount
            except BlockingIOError:
                continue
            if audited and changed == 1:
                outbox.capture(
                    conn,
                    now,
                    "reservation_unknown",
                    "orphan_recovered",
                    reservation_id=row[0],
                    from_state="DISPATCHED",
                    to_state="UNKNOWN",
                    inflight=True,
                    quantities=outbox.quantities(conn, row[0]),
                )

    # --- M08.3 operator inspection and recovery ---------------------------------------

    @staticmethod
    def _check_id(reservation_id):
        if (
            not isinstance(reservation_id, str)
            or len(reservation_id) != 32
            or any(c not in "0123456789abcdef" for c in reservation_id)
        ):
            raise QuotaRecoveryRefused("invalid_reservation_id")

    def lock_held(self, reservation_id) -> bool:
        """Whether a local worker holds this reservation's execution lock (never creates it).

        Probed only for DISPATCHED and UNKNOWN rows, whose worker (if any) acquired the
        lock before dispatch, so the momentary probe cannot block a new dispatch.
        """
        self._check_id(reservation_id)
        path = Path(self.path).parent / ".quota-locks" / reservation_id
        try:
            lock_file = path.open("rb")
        except FileNotFoundError:
            return False
        with lock_file:
            try:
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            fcntl.flock(lock_file, fcntl.LOCK_UN)
            return False

    def _held_dispatches(self, conn) -> int:
        return sum(
            self.lock_held(row[0])
            for row in conn.execute("SELECT id FROM reservations WHERE state='DISPATCHED'")
        )

    def inspect(self, *, integrity=True, unresolved_limit=0) -> dict:
        """Read-only ledger facts for diagnostics.

        Never recovers, expires, cleans up, pins definitions, renews evidence or writes
        the clock: only ``SELECT`` statements and ``PRAGMA quick_check`` in one read
        transaction. Use with ``read_only=True`` (SQLite ``mode=ro``).
        """
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                tables = {
                    row[0]
                    for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
                }
                if version > outbox.AUDIT_SCHEMA_VERSION or "reservations" not in tables:
                    return {"schema_version": version, "supported": False}
                now = self.clock().timestamp()
                last = conn.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
                states = {}
                for state, inflight, count, oldest in conn.execute(
                    "SELECT state,inflight,count(*),min(created) FROM reservations "
                    "GROUP BY state,inflight"
                ):
                    item = states.setdefault(
                        state, {"count": 0, "with_concurrent_slot": 0, "oldest_created": None}
                    )
                    item["count"] += count
                    if inflight:
                        item["with_concurrent_slot"] += count
                    if item["oldest_created"] is None or oldest < item["oldest_created"]:
                        item["oldest_created"] = oldest
                expired_leases = conn.execute(
                    "SELECT count(*) FROM reservations WHERE state='RESERVED' AND expires<=?",
                    (now,),
                ).fetchone()[0]
                cooldowns = {}
                for name, table in (("scope", "cooldowns"), ("target", "target_cooldowns")):
                    count, until = conn.execute(
                        f"SELECT count(*),max(until) FROM {table} WHERE until>?", (now,)
                    ).fetchone()
                    cooldowns[name] = {"active": count, "latest_until": until}
                unresolved = []
                if unresolved_limit:
                    unresolved = [
                        dict(row)
                        for row in conn.execute(
                            "SELECT id,state,inflight,created,ended,expires FROM reservations "
                            "WHERE state IN ('RESERVED','DISPATCHED','UNKNOWN') "
                            "ORDER BY created LIMIT ?",
                            (unresolved_limit,),
                        )
                    ]
                held = self._held_dispatches(conn)
                check = conn.execute("PRAGMA quick_check").fetchone()[0] if integrity else None
                return {
                    "schema_version": version,
                    "supported": True,
                    "audit_schema": outbox.has_schema(conn),
                    "integrity": None if check is None else check == "ok",
                    "last_ledger_time": last[0] if last else None,
                    "clock_behind_ledger": bool(last and now < last[0]),
                    "states": states,
                    "expired_leases": expired_leases,
                    "held_dispatch_locks": held,
                    "cooldowns": cooldowns,
                    "unresolved": unresolved,
                }
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def reservation(self, reservation_id) -> dict | None:
        """Read-only state and quantities of one reservation (``None`` if absent)."""
        self._check_id(reservation_id)
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN")
                row = conn.execute(
                    "SELECT id,state,inflight,created,expires,ended FROM reservations WHERE id=?",
                    (reservation_id,),
                ).fetchone()
                if row is None:
                    return None
                result = dict(row)
                result["quantities"] = outbox.quantities(conn, reservation_id)
                result["audit_active"] = outbox.is_active(conn)
                result["held_dispatch_locks"] = self._held_dispatches(conn)
                result["lock_held"] = (
                    self.lock_held(reservation_id)
                    if row["state"] in {"DISPATCHED", "UNKNOWN"}
                    else False
                )
                return result
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def release_concurrent_marker(self, reservation_id) -> None:
        """Release only the concurrent slot of one UNKNOWN reservation (M05 step 5).

        The exact change the documented manual SQL made (``inflight`` 1 -> 0; state,
        ``ended``, amounts and windows unchanged), revalidated in one ``BEGIN IMMEDIATE``
        transaction: the reservation must exist, be UNKNOWN and hold a slot; no local
        worker may hold its execution lock, and no DISPATCHED reservation may have a held
        lock (a running gateway). When audit coverage is active, the v5 trigger records
        ``concurrent_marker_cleared`` in the same transaction (an event claimed at
        admission). The operator remains responsible for the provider-side evidence.
        """
        self._check_id(reservation_id)
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._time(conn, write=False)  # refuses a clock behind the ledger
                row = conn.execute(
                    "SELECT state,inflight FROM reservations WHERE id=?", (reservation_id,)
                ).fetchone()
                if row is None:
                    raise QuotaRecoveryRefused("not_found")
                if row["state"] != "UNKNOWN":
                    raise QuotaRecoveryRefused("not_unknown")
                if not row["inflight"]:
                    raise QuotaRecoveryRefused("no_concurrent_slot")
                if self._held_dispatches(conn):
                    raise QuotaRecoveryRefused("gateway_active")
                try:
                    with self.execution_lock(reservation_id):
                        changed = conn.execute(
                            "UPDATE reservations SET inflight=0 "
                            "WHERE id=? AND state='UNKNOWN' AND inflight=1",
                            (reservation_id,),
                        ).rowcount
                except BlockingIOError:
                    raise QuotaRecoveryRefused("in_progress") from None
                if changed != 1:
                    raise QuotaRecoveryRefused("no_concurrent_slot")
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    @contextmanager
    def execution_lock(self, reservation_id):
        if len(reservation_id) != 32 or any(c not in "0123456789abcdef" for c in reservation_id):
            raise QuotaPersistenceError()
        lock_dir = Path(self.path).parent / ".quota-locks"
        lock_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (lock_dir / reservation_id).open("a+b") as lock_file:
            fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                yield
            finally:
                fcntl.flock(lock_file, fcntl.LOCK_UN)

    def cleanup(self, limits, batch_size=256):
        """Prune finalized events only after every configured window can no longer use them."""
        if not limits:
            return 0
        max_seconds = max((x.window.duration_seconds or 3 * 86400) for x in limits)
        limit_ids = {item.id for item in limits}
        concurrent_ids = {item.id for item in limits if item.metric == "CONCURRENT_REQUESTS"}
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                self._definitions(conn, limits, now)
                audited = outbox.is_active(conn)
                if audited:
                    # Pruning is operational: defer it rather than exceed the outbox.
                    batch_size = min(batch_size, outbox.free(conn, self.audit_capacity))
                candidates = conn.execute(
                    "SELECT id,state,inflight FROM reservations WHERE state IN "
                    "('COMMITTED','RELEASED','EXPIRED','UNKNOWN') AND ended<? "
                    "ORDER BY inflight,ended LIMIT ?",
                    (now.timestamp() - max_seconds, batch_size),
                ).fetchall()
                removed = 0
                removed_ids = []
                for row in candidates:
                    entry_ids = {
                        item[0]
                        for item in conn.execute(
                            "SELECT limit_id FROM entries WHERE reservation_id=?", (row[0],)
                        )
                    }
                    if not entry_ids <= limit_ids:
                        continue
                    if row["state"] == "UNKNOWN" and row["inflight"] and entry_ids & concurrent_ids:
                        continue
                    if audited:
                        # The final state and amounts survive the operational deletion.
                        outbox.capture(
                            conn,
                            now,
                            "reservation_pruned",
                            "retention_window_elapsed",
                            reservation_id=row[0],
                            from_state=row["state"],
                            inflight=row["inflight"],
                            quantities=outbox.quantities(conn, row[0]),
                        )
                    conn.execute("DELETE FROM entries WHERE reservation_id=?", (row[0],))
                    conn.execute("DELETE FROM reservations WHERE id=?", (row[0],))
                    removed += 1
                    removed_ids.append(row[0])
                conn.commit()
                for item in removed_ids:
                    (Path(self.path).parent / ".quota-locks" / item).unlink(missing_ok=True)
                return removed
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def recover(self):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                self._recover(conn, now)
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def dispatch(self, reservation_id, target_id=None, *, binding=None, limits=None, demand=None):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                row = conn.execute(
                    "SELECT request_id,logical_request_id,target_id,target_fingerprint,"
                    "state,expires "
                    "FROM reservations WHERE id=?",
                    (reservation_id,),
                ).fetchone()
                if row is None:
                    raise InvalidReservationError()
                if (
                    binding is not None
                    or target_id is not None
                    or row["logical_request_id"] is not None
                ):
                    if not (
                        binding is not None
                        and limits is not None
                        and demand is not None
                        and row["request_id"] == binding.attempt_id
                        and row["logical_request_id"] == binding.logical_request_id
                        and row["target_id"] == target_id == binding.target_id
                        and row["target_fingerprint"] == binding.target_fingerprint
                        and row["state"] == "RESERVED"
                        and row["expires"] > now.timestamp()
                        and set(binding.scope_ids) == {item.scope_id for item in limits}
                        and len(binding.scope_ids) == len(set(binding.scope_ids))
                        and set(demand) == {item.id for item in limits}
                        and all(type(value) is int and value > 0 for value in demand.values())
                    ):
                        raise InvalidReservationError()
                    expected = {(item.id, item.scope_id, demand[item.id]) for item in limits}
                    stored = {
                        tuple(entry)
                        for entry in conn.execute(
                            "SELECT limit_id,scope_id,reserved FROM entries WHERE reservation_id=?",
                            (reservation_id,),
                        )
                    }
                    if len(expected) != len(limits) or stored != expected:
                        raise InvalidReservationError()
                    self._definitions(conn, limits, now)
                    self._target_revision(conn, binding)
                # Check the cooldown under the same write lock as dispatch so a
                # concurrently recorded provider limit cannot slip between checks.
                cooldown = conn.execute(
                    "SELECT MAX(c.until) FROM entries e JOIN cooldowns c ON c.scope_id=e.scope_id "
                    "WHERE e.reservation_id=? AND c.until>?",
                    (reservation_id, now.timestamp()),
                ).fetchone()[0]
                if cooldown is not None:
                    raise LocalQuotaExhausted(min(86400, math.ceil(cooldown - now.timestamp())))
                if target_id is not None:
                    cooldown = conn.execute(
                        "SELECT until FROM target_cooldowns WHERE target_id=? AND until>?",
                        (target_id, now.timestamp()),
                    ).fetchone()
                    if cooldown:
                        raise LocalQuotaExhausted(
                            min(86400, math.ceil(cooldown[0] - now.timestamp()))
                        )
                result = conn.execute(
                    "UPDATE reservations SET state='DISPATCHED',inflight=1 "
                    "WHERE id=? AND state='RESERVED' AND expires>?",
                    (reservation_id, now.timestamp()),
                )
                if result.rowcount != 1:
                    raise QuotaPersistenceError()
                if outbox.is_active(conn):
                    outbox.capture(
                        conn,
                        now,
                        "reservation_dispatched",
                        "dispatched",
                        reservation_id=reservation_id,
                        from_state="RESERVED",
                        to_state="DISPATCHED",
                        inflight=True,
                    )
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def release(self, reservation_id):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                row = conn.execute(
                    "SELECT state FROM reservations WHERE id=?", (reservation_id,)
                ).fetchone()
                if not row or row[0] not in {"RESERVED", "RELEASED", "EXPIRED"}:
                    raise QuotaPersistenceError()
                changed = conn.execute(
                    "UPDATE reservations SET state='RELEASED',ended=? "
                    "WHERE id=? AND state='RESERVED'",
                    (now.timestamp(), reservation_id),
                ).rowcount
                if changed == 1 and outbox.is_active(conn):
                    outbox.capture(
                        conn,
                        now,
                        "reservation_released",
                        "released_before_dispatch",
                        reservation_id=reservation_id,
                        from_state="RESERVED",
                        to_state="RELEASED",
                        inflight=False,
                    )
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def finish(
        self,
        reservation_id,
        limits,
        usage,
        *,
        unknown=False,
        inflight=False,
        retry_after=None,
        target_id=None,
        binding=None,
    ):
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                now = self._time(conn, write=True)
                row = conn.execute(
                    "SELECT state,request_id,logical_request_id,target_id,target_fingerprint "
                    "FROM reservations WHERE id=?",
                    (reservation_id,),
                ).fetchone()
                if not row:
                    raise QuotaPersistenceError()
                if row["logical_request_id"] is not None or binding is not None:
                    if not (
                        binding is not None
                        and row["request_id"] == binding.attempt_id
                        and row["logical_request_id"] == binding.logical_request_id
                        and row["target_id"] == binding.target_id
                        and row["target_fingerprint"] == binding.target_fingerprint
                        and (target_id is None or target_id == binding.target_id)
                    ):
                        raise InvalidReservationError()
                    stored_limits = {
                        (entry[0], entry[1])
                        for entry in conn.execute(
                            "SELECT limit_id,scope_id FROM entries WHERE reservation_id=?",
                            (reservation_id,),
                        )
                    }
                    if stored_limits != {(item.id, item.scope_id) for item in limits}:
                        raise InvalidReservationError()
                if row[0] == "COMMITTED" and not unknown:
                    return "COMMITTED"
                if row[0] == "UNKNOWN" and unknown:
                    return "UNKNOWN"
                if row[0] not in {"DISPATCHED", "UNKNOWN"}:
                    raise QuotaPersistenceError()
                token_actual = (
                    {
                        "INPUT_TOKENS": usage.prompt_tokens,
                        "OUTPUT_TOKENS": usage.completion_tokens,
                        "TOKENS": usage.total_tokens,
                    }
                    if usage is not None
                    else {}
                )
                missing = any(
                    x.metric in {"INPUT_TOKENS", "OUTPUT_TOKENS", "TOKENS"}
                    and x.accounting_basis == "actual"
                    and usage is None
                    for x in limits
                )
                if unknown or missing:
                    state = "UNKNOWN"
                    conn.execute(
                        "UPDATE reservations SET state='UNKNOWN',ended=?,inflight=? WHERE id=?",
                        (now.timestamp(), int(inflight), reservation_id),
                    )
                else:
                    for limit in limits:
                        reserved = conn.execute(
                            "SELECT reserved FROM entries WHERE reservation_id=? AND limit_id=?",
                            (reservation_id, limit.id),
                        ).fetchone()[0]
                        value = (
                            token_actual.get(limit.metric, 1)
                            if limit.accounting_basis == "actual"
                            else reserved
                        )
                        conn.execute(
                            "UPDATE entries SET consumed=? WHERE reservation_id=? AND limit_id=?",
                            (value, reservation_id, limit.id),
                        )
                    state = "COMMITTED"
                    conn.execute(
                        "UPDATE reservations SET state='COMMITTED',ended=?,inflight=0 WHERE id=?",
                        (now.timestamp(), reservation_id),
                    )
                if outbox.is_active(conn):
                    committed = state == "COMMITTED"
                    if committed:
                        reason = (
                            "usage_reconciled" if row[0] == "DISPATCHED" else "late_reconciliation"
                        )
                    else:
                        reason = "outcome_uncertain" if unknown else "usage_missing"
                    outbox.capture(
                        conn,
                        now,
                        f"reservation_{state.lower()}",
                        reason,
                        reservation_id=reservation_id,
                        from_state=row[0],
                        to_state=state,
                        inflight=bool(inflight) and not committed,
                        quantities=outbox.quantities(conn, reservation_id, limits, basis=True),
                        detail=outbox.usage_detail(usage) if committed else None,
                    )
                    if row[0] == "UNKNOWN" and not committed:
                        outbox.bound_unclaimed(conn, self.audit_capacity)
                if retry_after is not None and 0 < retry_after <= 86400:
                    for scope in {item.scope_id for item in limits}:
                        conn.execute(
                            "INSERT INTO cooldowns(scope_id,until) VALUES(?,?) "
                            "ON CONFLICT(scope_id) DO UPDATE SET until=MAX(until,excluded.until)",
                            (scope, now.timestamp() + retry_after),
                        )
                    if target_id is not None:
                        conn.execute(
                            "INSERT INTO target_cooldowns(target_id,until) VALUES(?,?) "
                            "ON CONFLICT(target_id) DO UPDATE SET until=MAX(until,excluded.until)",
                            (target_id, now.timestamp() + retry_after),
                        )
                conn.commit()
                # The state this call committed: callers (M07.3 RECORD) must not infer
                # COMMITTED accounting from a provider success alone.
                return state
        except (sqlite3.Error, OSError, TypeError, KeyError):
            raise QuotaPersistenceError() from None
