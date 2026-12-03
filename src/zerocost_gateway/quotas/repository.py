"""Transactional SQLite accounting. No request or credential payloads are persisted."""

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
    InvalidReservationError,
    LocalQuotaExhausted,
    QuotaConfigurationError,
    QuotaPersistenceError,
)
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
)


def utc_now():
    return datetime.now(timezone.utc)


class QuotaRepository:
    def __init__(self, path, *, clock=utc_now, timeout=3.0, read_only=False):
        self.path, self.clock, self.timeout, self.read_only = str(path), clock, timeout, read_only
        if read_only:
            if not Path(self.path).is_file():
                raise QuotaPersistenceError()
            return
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self.initialization_lock(), closing(self._connect()) as conn:
                if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                    if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                        raise QuotaPersistenceError()
                conn.execute("BEGIN IMMEDIATE")
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version not in (0, 1, 2, 3):
                    raise QuotaPersistenceError()
                for statement in SCHEMA:
                    conn.execute(statement)
                columns = {row[1] for row in conn.execute("PRAGMA table_info(reservations)")}
                for name in ("logical_request_id", "target_id", "target_fingerprint"):
                    if name not in columns:
                        conn.execute(f"ALTER TABLE reservations ADD COLUMN {name} TEXT")
                conn.execute("PRAGMA user_version=3")
                conn.commit()
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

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

    def _definitions(self, conn, limits, *, write=True):
        scoped = {}
        existing_scopes = set()
        for limit in limits:
            scoped.setdefault(limit.scope_id, []).append(limit.id)
            # The original signature preserves compatibility with earlier usage rows.
            policy = limit.model_dump(
                mode="json", include={"scope_id", "metric", "window", "accounting_basis"}
            )
            signature = hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()
            row = conn.execute(
                "SELECT signature FROM definitions WHERE id=?", (limit.id,)
            ).fetchone()
            if row and row[0] != signature:
                raise QuotaConfigurationError()
            if row:
                existing_scopes.add(limit.scope_id)
            if write:
                conn.execute(
                    "INSERT OR IGNORE INTO definitions(id,signature) VALUES(?,?)",
                    (limit.id, signature),
                )
            # Security-relevant configuration is pinned independently: concurrent
            # processes cannot silently use different capacities or evidence.
            full_policy = limit.model_dump(mode="json")
            full_signature = hashlib.sha256(
                json.dumps(full_policy, sort_keys=True).encode()
            ).hexdigest()
            revision = conn.execute(
                "SELECT signature FROM policy_revisions WHERE limit_id=?", (limit.id,)
            ).fetchone()
            if revision and revision[0] != full_signature:
                raise QuotaConfigurationError()
            if not write and row and not revision:
                raise QuotaConfigurationError()
            if write:
                conn.execute(
                    "INSERT OR IGNORE INTO policy_revisions(limit_id,signature) VALUES(?,?)",
                    (limit.id, full_signature),
                )
        for scope_id, limit_ids in scoped.items():
            signature = hashlib.sha256(json.dumps(sorted(limit_ids)).encode()).hexdigest()
            row = conn.execute(
                "SELECT signature FROM scope_revisions WHERE scope_id=?", (scope_id,)
            ).fetchone()
            if row and row[0] != signature:
                raise QuotaConfigurationError()
            if not write and not row and scope_id in existing_scopes:
                raise QuotaConfigurationError()
            if write:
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
                    continue
                event = max(row["created"], row["ended"] or row["created"])
                if start is not None and event < start.timestamp():
                    continue
                if end is not None and row["created"] >= end.timestamp():
                    continue
                if state == "UNKNOWN":
                    reserved += row["reserved"]
                    unknown += row["reserved"]
                elif state == "COMMITTED":
                    used += row["consumed"]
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
            details.append(
                {
                    "limit_id": limit.id,
                    "metric": limit.metric,
                    "capacity": limit.capacity,
                    "used": used,
                    "reserved": reserved,
                    "unknown": unknown,
                    "remaining": max(0, limit.capacity - used - reserved),
                    "required": demand[limit.id],
                    "available": not cooling and quota_available,
                    "reset_at": end.isoformat() if end else None,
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
                self._definitions(conn, limits, write=False)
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
                self._definitions(conn, limits)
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
                conn.commit()
                return reservation_id
        except sqlite3.IntegrityError:
            raise QuotaConfigurationError() from None
        except (sqlite3.Error, OSError):
            raise QuotaPersistenceError() from None

    def _recover(self, conn, now):
        conn.execute(
            "UPDATE reservations SET state='EXPIRED',ended=? WHERE id IN "
            "(SELECT id FROM reservations WHERE state='RESERVED' AND expires<=? LIMIT 256)",
            (now.timestamp(), now.timestamp()),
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
                    conn.execute(
                        "UPDATE reservations SET state='UNKNOWN',ended=?,inflight=1 "
                        "WHERE id=? AND state='DISPATCHED'",
                        (now.timestamp(), row[0]),
                    )
            except BlockingIOError:
                continue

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
                self._definitions(conn, limits)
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
                    self._definitions(conn, limits)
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
                conn.execute(
                    "UPDATE reservations SET state='RELEASED',ended=? "
                    "WHERE id=? AND state='RESERVED'",
                    (now.timestamp(), reservation_id),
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
                    return
                if row[0] == "UNKNOWN" and unknown:
                    return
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
                    conn.execute(
                        "UPDATE reservations SET state='COMMITTED',ended=?,inflight=0 WHERE id=?",
                        (now.timestamp(), reservation_id),
                    )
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
        except (sqlite3.Error, OSError, TypeError, KeyError):
            raise QuotaPersistenceError() from None
