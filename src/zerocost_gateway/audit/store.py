"""Independent audit history database (M08.2).

A dedicated SQLite file, separate from the quota ledger and from protected storage. It
holds only sanitized events delivered from the ledger outbox (``quotas/outbox.py``) and
is never read to calculate quota, authorize, route or account.

- **Identity:** ``PRAGMA application_id`` "ZCAU" and ``user_version`` 1. Any other
  non-empty SQLite file (a quota ledger, protected storage, an unrelated database) is
  refused, never reset or converted. A newer schema is refused.
- **Files:** the protected-storage filesystem conventions (``storage/files.py``): an
  absolute canonical ``.sqlite3`` path, no symlink, a private (0700) directory and private
  (0600) database and sidecar files owned by the gateway user; never repaired. The path
  may not be the quota ledger, the protected store or one of their sidecars.
- **Idempotent insertion:** ``event_id`` is the primary key. A repeated delivery of an
  identical event is ignored; the same id with different content raises
  ``AuditIntegrityError`` and the whole batch rolls back (nothing is overwritten).
- **Capacity:** at most ``max_events`` rows. A batch that does not fit is persisted only up
  to the limit; the rest stays pending in the ledger outbox. Unexpired history is never
  deleted to make room.
- **Retention:** a reservation event may be removed by the explicit ``cleanup`` once
  ``retain_until = max(occurred, delivered) + retention``. Late events (delivered after
  their own retention period) are therefore kept for one full period after delivery and
  flagged ``late``. Coverage boundary events (``coverage_started``/``coverage_ended``, one
  per explicit activation or deactivation) are never removed, and the latest ``occurred``
  time removed by cleanup is recorded (``removed_through``), so ``coverage()`` can always
  state which periods were recorded and from when retained history is complete.
- **Size:** ``max_events`` bounds rows; each row is small and bounded by the number of
  quota limits of one reservation. The physical file (pages, WAL, freelist) is larger than
  the logical size reported by ``stats`` and does not shrink without a manual VACUUM.
"""

import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from zerocost_gateway.domain.errors import AuditError, AuditIntegrityError

APPLICATION_ID = 0x5A434155  # "ZCAU"
SCHEMA_VERSION = 1
MAX_HISTORY = 500
MAX_EXPORT = 1_000_000
CLEANUP_BATCH = 1000

# Event content compared on a duplicate delivery (transport fields excluded).
CONTENT = (
    "ledger_id",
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
COLUMNS = ("event_id", "source_seq", *CONTENT, "delivered", "late", "retain_until")

SCHEMA = (
    """CREATE TABLE events (
        event_id TEXT PRIMARY KEY CHECK (length(event_id) = 32),
        source_seq INTEGER NOT NULL,
        ledger_id TEXT NOT NULL CHECK (length(ledger_id) = 32),
        version INTEGER NOT NULL,
        epoch INTEGER NOT NULL,
        occurred REAL NOT NULL,
        kind TEXT NOT NULL,
        reservation_id TEXT,
        from_state TEXT,
        to_state TEXT,
        reason TEXT NOT NULL,
        inflight INTEGER,
        quantities TEXT,
        detail TEXT,
        delivered REAL NOT NULL,
        late INTEGER NOT NULL CHECK (late IN (0, 1)),
        retain_until REAL NOT NULL
    ) STRICT""",
    "CREATE INDEX events_order ON events (occurred, source_seq)",
    "CREATE INDEX events_reservation ON events (reservation_id, occurred)",
    "CREATE INDEX events_retention ON events (retain_until)",
    """CREATE TABLE audit_meta (
        singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
        created REAL NOT NULL,
        removed_through REAL
    ) STRICT""",
)
COVERAGE_KINDS = ("coverage_started", "coverage_ended")


def iso(timestamp):
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def check_path(path_text, *, quota_database=None, storage_database=None) -> str:
    """Validate the configured path without touching the filesystem."""
    from zerocost_gateway.storage import files
    from zerocost_gateway.storage.errors import StorageUnavailableError

    try:
        path = files.check_path(path_text or "", quota_database=quota_database)
    except StorageUnavailableError as exc:
        raise AuditError(exc.reason) from None
    if storage_database and files._related(path) & files._related(
        os.path.abspath(storage_database)
    ):
        raise AuditError("path_collision")
    return path


class AuditStore:
    def __init__(
        self,
        path,
        *,
        quota_database=None,
        storage_database=None,
        retention_seconds=30 * 86400,
        max_events=1_000_000,
        clock=time.time,
        timeout=2.0,
        create=True,
        read_only=False,
    ):
        from zerocost_gateway.storage import files
        from zerocost_gateway.storage.errors import StorageUnavailableError

        self.retention_seconds, self.max_events = retention_seconds, max_events
        self.clock, self.timeout, self.read_only = clock, timeout, read_only
        path = check_path(
            str(path), quota_database=quota_database, storage_database=storage_database
        )
        try:
            if read_only or not create:
                # M08.3: the same rules as the gateway's own opening (``prepare``),
                # including a private owned directory, without creating anything.
                if not os.path.lexists(path):
                    files.check_ancestors(Path(path).parent)
                    raise AuditError("database_missing")
                self.path = files.check_open_only(path, quota_database=quota_database)
            else:
                self.path = files.prepare(path, quota_database=quota_database)
        except StorageUnavailableError as exc:
            raise AuditError(exc.reason) from None
        except OSError:
            raise AuditError("unsafe_path") from None
        self._initialize(create=create and not read_only)

    # --- database -------------------------------------------------------------------

    def _connect(self):
        from zerocost_gateway.storage import files
        from zerocost_gateway.storage.errors import StorageUnavailableError

        try:
            files.check_existing(self.path)
        except StorageUnavailableError as exc:
            raise AuditError(exc.reason) from None
        if self.read_only:
            conn = sqlite3.connect(
                Path(self.path).as_uri() + "?mode=ro",
                uri=True,
                timeout=self.timeout,
                isolation_level=None,
            )
        else:
            conn = sqlite3.connect(self.path, timeout=self.timeout, isolation_level=None)
        conn.execute(f"PRAGMA busy_timeout={int(self.timeout * 1000)}")
        conn.execute("PRAGMA trusted_schema=OFF")
        return conn

    def _initialize(self, *, create):
        try:
            with closing(self._connect()) as conn:
                application = conn.execute("PRAGMA application_id").fetchone()[0]
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                tables = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
                if application not in (0, APPLICATION_ID) or (
                    application == 0 and (version != 0 or tables)
                ):
                    raise AuditError("foreign_database")
                if version > SCHEMA_VERSION:
                    raise AuditError("unsupported_schema")
                if version == 0:
                    if not create:
                        raise AuditError("database_missing")
                    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
                        if conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower() != "wal":
                            raise AuditError("destination_unavailable")
                    conn.execute("BEGIN IMMEDIATE")
                    if conn.execute("PRAGMA user_version").fetchone()[0] == 0:
                        # One transaction: tables and header markers commit together.
                        for statement in SCHEMA:
                            conn.execute(statement)
                        conn.execute(
                            "INSERT INTO audit_meta(singleton,created) VALUES (1, ?)",
                            (self.clock(),),
                        )
                        conn.execute(f"PRAGMA application_id={APPLICATION_ID}")
                        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                    conn.commit()
                elif version != SCHEMA_VERSION:
                    raise AuditError("unsupported_schema")
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise AuditError("integrity_check")
        except AuditError:
            raise
        except sqlite3.OperationalError as exc:
            raise AuditError(_operational(exc)) from None
        except (sqlite3.Error, OSError):
            raise AuditError("destination_unavailable") from None

    def _transaction(self, operation, *, write):
        if write and self.read_only:
            raise AuditError("configuration")
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    result = operation(conn)
                    conn.commit()
                    return result
                except BaseException:
                    conn.rollback()
                    raise
        except AuditError:
            raise
        except sqlite3.OperationalError as exc:
            raise AuditError(_operational(exc)) from None
        except (sqlite3.Error, OSError):
            raise AuditError("destination_unavailable") from None

    # --- delivery -------------------------------------------------------------------

    def insert(self, ledger_id, events) -> tuple[list[str], bool]:
        """Persist delivered events; returns ``(persisted event ids, destination full)``.

        Persisted includes identical duplicates (already present). Only persisted ids may
        be acknowledged in the ledger.
        """
        now = float(self.clock())

        def write(conn):
            stored = conn.execute("SELECT count(*) FROM events").fetchone()[0]
            persisted, full = [], False
            for event in events:
                content = {name: event.get(name) for name in CONTENT}
                content["ledger_id"] = ledger_id
                existing = conn.execute(
                    f"SELECT {','.join(CONTENT)} FROM events WHERE event_id=?",
                    (event["event_id"],),
                ).fetchone()
                if existing is not None:
                    if tuple(existing) != tuple(content[name] for name in CONTENT):
                        raise AuditIntegrityError("unspecified")
                    persisted.append(event["event_id"])
                    continue
                if stored >= self.max_events:
                    full = True
                    break
                occurred = float(event["occurred"])
                retain_until = max(occurred, now) + self.retention_seconds
                late = int(now > occurred + self.retention_seconds)
                conn.execute(
                    f"INSERT INTO events ({','.join(COLUMNS)}) "
                    f"VALUES ({','.join('?' for _ in COLUMNS)})",
                    (
                        event["event_id"],
                        event["seq"],
                        *(content[name] for name in CONTENT),
                        now,
                        late,
                        retain_until,
                    ),
                )
                stored += 1
                persisted.append(event["event_id"])
            return persisted, full

        return self._transaction(write, write=True)

    # --- inspection -----------------------------------------------------------------

    @staticmethod
    def _public(row):
        event = dict(zip(COLUMNS, row, strict=True))
        event["quantities"] = json.loads(event["quantities"]) if event["quantities"] else None
        event["detail"] = json.loads(event["detail"]) if event["detail"] else None
        event["late"] = bool(event["late"])
        if event["inflight"] is not None:
            event["inflight"] = bool(event["inflight"])
        for name in ("occurred", "delivered", "retain_until"):
            event[name] = iso(event[name])
        return event

    def history(self, *, limit=50, reservation_id=None, kind=None, since=None) -> list[dict]:
        """Newest first, at most ``MAX_HISTORY`` events, sanitized fields only."""
        if not isinstance(limit, int) or not 0 < limit <= MAX_HISTORY:
            raise AuditError("configuration")
        clauses, values = [], []
        for column, value in (("reservation_id", reservation_id), ("kind", kind)):
            if value is not None:
                clauses.append(f"{column}=?")
                values.append(value)
        if since is not None:
            clauses.append("occurred>=?")
            values.append(since)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        def read(conn):
            rows = conn.execute(
                f"SELECT {','.join(COLUMNS)} FROM events {where} "
                "ORDER BY occurred DESC, source_seq DESC LIMIT ?",
                (*values, limit),
            ).fetchall()
            return [self._public(row) for row in rows]

        return self._transaction(read, write=False)

    def export(self, *, limit, since=None):
        """Oldest first, at most ``limit`` (bounded by ``MAX_EXPORT``) sanitized events."""
        if not isinstance(limit, int) or not 0 < limit <= MAX_EXPORT:
            raise AuditError("configuration")
        where, values = ("WHERE occurred>=?", (since,)) if since is not None else ("", ())

        def read(conn):
            rows = conn.execute(
                f"SELECT {','.join(COLUMNS)} FROM events {where} "
                "ORDER BY occurred, source_seq LIMIT ?",
                (*values, limit),
            ).fetchall()
            return [self._public(row) for row in rows]

        return self._transaction(read, write=False)

    def coverage(self) -> dict:
        """Recorded coverage periods and retention boundary (read-only).

        History is complete only inside a recorded period whose ``coverage_ended`` (if
        any) states ``coverage_complete``, and only for events after
        ``history_removed_through``. Before the first period, between periods and after an
        unrecorded end, nothing was recorded.
        """

        def read(conn):
            periods = {}
            for ledger_id, epoch, kind, occurred, detail in conn.execute(
                "SELECT ledger_id,epoch,kind,occurred,detail FROM events "
                "WHERE kind IN (?,?) ORDER BY occurred, source_seq",
                COVERAGE_KINDS,
            ):
                period = periods.setdefault(
                    (ledger_id, epoch),
                    {"ledger_id": ledger_id, "epoch": epoch, "started": None, "ended": None},
                )
                detail = json.loads(detail) if detail else {}
                if kind == "coverage_started":
                    period["started"] = iso(occurred)
                    period["follows_uncovered_gap"] = bool(
                        detail.get("follows_uncovered_gap", epoch > 1)
                    )
                else:
                    period["ended"] = iso(occurred)
                    period["ended_complete"] = bool(detail.get("coverage_complete", False))
            for ledger_id, epoch, count in conn.execute(
                "SELECT ledger_id,epoch,count(*) FROM events GROUP BY ledger_id,epoch"
            ):
                periods.setdefault(
                    (ledger_id, epoch),
                    {"ledger_id": ledger_id, "epoch": epoch, "started": None, "ended": None},
                )["events"] = count
            removed = conn.execute("SELECT removed_through FROM audit_meta").fetchone()
            return {
                "periods": [periods[key] for key in sorted(periods)],
                "history_removed_through": iso(removed[0] if removed else None),
                "before_first_period": "not_recorded",
                "between_periods": "not_recorded",
            }

        return self._transaction(read, write=False)

    def stats(self) -> dict:
        now = float(self.clock())

        def read(conn):
            count, oldest, newest, late, logical = conn.execute(
                "SELECT count(*), min(occurred), max(occurred), coalesce(sum(late),0), "
                "coalesce(sum(length(event_id)+length(ledger_id)+length(kind)+length(reason)"
                "+coalesce(length(reservation_id),0)+coalesce(length(from_state),0)"
                "+coalesce(length(to_state),0)+coalesce(length(quantities),0)"
                "+coalesce(length(detail),0)+48),0) FROM events"
            ).fetchone()
            expired = conn.execute(
                "SELECT count(*) FROM events WHERE retain_until<=? AND kind NOT IN (?,?)",
                (now, *COVERAGE_KINDS),
            ).fetchone()[0]
            kinds = dict(conn.execute("SELECT kind, count(*) FROM events GROUP BY kind"))
            # Latest audited state per reservation: one reservation counted once.
            latest = dict(
                conn.execute(
                    "SELECT coalesce(to_state, 'PRUNED'), count(*) FROM events e "
                    "WHERE reservation_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM events n "
                    "WHERE n.reservation_id=e.reservation_id AND (n.occurred>e.occurred OR "
                    "(n.occurred=e.occurred AND n.source_seq>e.source_seq))) "
                    "GROUP BY coalesce(to_state, 'PRUNED')"
                )
            )
            return {
                "events": count,
                "events_by_kind": kinds,
                "reservations_by_latest_state": latest,
                "oldest_event": iso(oldest),
                "newest_event": iso(newest),
                "late_events": late,
                "expired_pending_cleanup": expired,
                "max_events": self.max_events,
                "retention_days": self.retention_seconds / 86400,
                "logical_bytes": logical,
            }

        result = self._transaction(read, write=False)
        result["coverage"] = self.coverage()
        result["physical_bytes"] = sum(
            os.path.getsize(self.path + suffix)
            for suffix in ("", "-wal", "-shm")
            if os.path.isfile(self.path + suffix)
        )
        result["schema_version"] = SCHEMA_VERSION
        return result

    # --- retention ------------------------------------------------------------------

    def expired_count(self) -> int:
        now = float(self.clock())
        return self._transaction(
            lambda conn: conn.execute(
                "SELECT count(*) FROM events WHERE retain_until<=? AND kind NOT IN (?,?)",
                (now, *COVERAGE_KINDS),
            ).fetchone()[0],
            write=False,
        )

    def cleanup(self, *, max_events=100_000) -> int:
        """Delete expired reservation events only (bounded).

        Unexpired history and coverage boundary events are never touched; the latest
        removed ``occurred`` time is recorded in the same transaction.
        """
        now, removed = float(self.clock()), 0

        def delete(conn, batch):
            selected = "SELECT rowid FROM events WHERE retain_until<=? AND kind NOT IN (?,?) "
            selected += "ORDER BY retain_until LIMIT ?"
            values = (now, *COVERAGE_KINDS, batch)
            through = conn.execute(
                f"SELECT max(occurred) FROM events WHERE rowid IN ({selected})", values
            ).fetchone()[0]
            if through is not None:
                conn.execute(
                    "UPDATE audit_meta SET removed_through=max(coalesce(removed_through,?),?)",
                    (through, through),
                )
            return conn.execute(f"DELETE FROM events WHERE rowid IN ({selected})", values).rowcount

        while removed < max_events:
            batch = min(CLEANUP_BATCH, max_events - removed)
            deleted = self._transaction(lambda conn, batch=batch: delete(conn, batch), write=True)
            removed += deleted
            if deleted < batch:
                break
        return removed


def _operational(exc) -> str:
    text = str(exc).lower()
    return "destination_busy" if "locked" in text or "busy" in text else "destination_unavailable"
