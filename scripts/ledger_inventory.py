"""Read-only quota ledger inventory for the owner (H05.0). Standard library only.

Never opens the source ledger with SQLite. The owner stops every writer first, then:

    python3 scripts/ledger_inventory.py snapshot SOURCE.sqlite3 SNAPSHOT.sqlite3
    python3 scripts/ledger_inventory.py inventory SNAPSHOT.sqlite3 [--hash-ids] [--stable]
    python3 scripts/ledger_inventory.py compare SNAPSHOT_A.sqlite3 SNAPSHOT_B.sqlite3
    python3 scripts/ledger_inventory.py recent SNAPSHOT.sqlite3 [--count N]

- ``snapshot`` copies the source file and any ``-wal``/``-shm`` sidecars byte for byte into
  a private temporary directory, checks that the source did not change during the copy
  (SHA-256 before and after), then writes one self-contained snapshot with the SQLite
  backup API (new file, mode 0600, never overwritten). Only the copy is opened.
- ``inventory`` opens a snapshot with ``mode=ro`` and ``query_only`` and prints one JSON
  document: integrity, schema, fingerprints, quota domains, states, sums and times.
- ``compare`` prints only counts of reservation and request identifiers shared by two
  snapshots, and the configuration identifiers they share.
- ``recent`` lists the latest reservations by ordinal, for the canary.

The output never contains a reservation id, request id, prompt, body or key. Limit, scope
and target identifiers are the owner's configuration names; ``--hash-ids`` replaces them
with stable SHA-256 prefixes (the same name gives the same label in every ledger).
"""

import argparse
import datetime
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

SIDECARS = ("", "-wal", "-shm", "-journal")
UTC = datetime.timezone.utc  # not datetime.UTC: the host python3 may be older than 3.11
REACHED_DISPATCH = ("DISPATCHED", "COMMITTED", "UNKNOWN")


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fingerprint(source):
    return {s: _sha256(f"{source}{s}") for s in SIDECARS if os.path.isfile(f"{source}{s}")}


def _iso(value):
    if value is None:
        return None
    return datetime.datetime.fromtimestamp(value, UTC).isoformat(timespec="seconds")


def _open_ro(path):
    if not os.path.isfile(path):
        sys.exit(f"not a file: {path}")
    conn = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only=1")
    return conn


def snapshot(source, destination):
    source = os.path.abspath(source)
    if not os.path.isfile(source):
        sys.exit("source ledger not found")
    if os.path.lexists(destination):
        sys.exit("refused: the snapshot path already exists")
    before = _fingerprint(source)
    with tempfile.TemporaryDirectory(prefix="ledger-copy-") as work:
        os.chmod(work, 0o700)
        copy = os.path.join(work, "copy.sqlite3")
        for suffix in before:
            shutil.copyfile(f"{source}{suffix}", f"{copy}{suffix}")
        if _fingerprint(source) != before:
            sys.exit("refused: the source changed during the copy; a writer is still running")
        fd = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(copy)) as src, closing(sqlite3.connect(destination)) as dst:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
    after = _fingerprint(source)
    print(
        json.dumps(
            {
                "source_files": sorted(f"<ledger>{s}" for s in before),
                "source_unchanged": after == before,
                "snapshot_sha256": _sha256(destination),
                "snapshot_integrity": integrity,
            },
            indent=1,
            sort_keys=True,
        )
    )
    if after != before or integrity != "ok":
        sys.exit(1)


def _label(hash_ids):
    if not hash_ids:
        return lambda value: value
    return lambda value: None if value is None else hashlib.sha256(value.encode()).hexdigest()[:12]


def _tables(conn):
    return [
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")
    ]


def _columns(conn, table):
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def inventory(path, hash_ids=False):
    label = _label(hash_ids)
    with closing(_open_ro(path)) as c:
        tables = _tables(c)
        out = {
            "file_sha256": _sha256(path),
            "sqlite_version": sqlite3.sqlite_version,
            "integrity_check": c.execute("PRAGMA integrity_check").fetchone()[0],
            "foreign_key_violations": len(c.execute("PRAGMA foreign_key_check").fetchall()),
            "user_version": c.execute("PRAGMA user_version").fetchone()[0],
            "application_id": c.execute("PRAGMA application_id").fetchone()[0],
            "rows": {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables},
        }
        if "reservations" not in tables or "entries" not in tables:
            out["supported"] = False
            return out
        if "metadata" in tables:
            last = c.execute("SELECT last_time FROM metadata WHERE id=1").fetchone()
            out["metadata_last_time"] = _iso(last[0]) if last else None
        pins = {}
        policy_cols = _columns(c, "policy_revisions")
        fmt = ",p.format" if "format" in policy_cols else ",NULL"
        pinned = "definitions" in tables and "policy_revisions" in tables
        for limit_id, definition, policy, pin_format in c.execute(
            f"SELECT d.id,d.signature,p.signature{fmt} FROM definitions d "
            "LEFT JOIN policy_revisions p ON p.limit_id=d.id ORDER BY d.id"
            if pinned
            else "SELECT NULL,NULL,NULL,NULL WHERE 0"
        ):
            pins[label(limit_id)] = {
                "definition_signature": definition[:16],
                "enforcement_pin": policy[:16] if policy else None,
                "pin_format": pin_format,
            }
        if "evidence_revisions" in tables:
            for limit_id, verified, expires, reference in c.execute(
                "SELECT limit_id,verified_at,expires_at,reference FROM evidence_revisions"
            ):
                pins.setdefault(label(limit_id), {})["evidence"] = {
                    "verified_at": _iso(verified),
                    "expires_at": _iso(expires),
                    "reference_sha256": hashlib.sha256(reference.encode()).hexdigest()[:12],
                }
        out["limits"] = pins
        for table, key in (("scope_revisions", "scope_id"), ("target_revisions", "target_id")):
            if table in tables:
                out[table] = {
                    label(k): s[:16]
                    for k, s in c.execute(f"SELECT {key},signature FROM {table} ORDER BY 1")
                }
        has_target = "target_id" in _columns(c, "reservations")
        states = {}
        for state, count, slots, first, last, ended in c.execute(
            "SELECT state,COUNT(*),SUM(inflight),MIN(created),MAX(created),MAX(ended) "
            "FROM reservations GROUP BY state ORDER BY 1"
        ):
            states[state] = {
                "count": count,
                "holding_concurrency_slot": slots or 0,
                "first_created": _iso(first),
                "last_created": _iso(last),
                "last_ended": _iso(ended),
            }
        out["states"] = states
        now = datetime.datetime.now(UTC).timestamp()
        out["reserved_leases_past_expiry"] = c.execute(
            "SELECT COUNT(*) FROM reservations WHERE state='RESERVED' AND expires<=?", (now,)
        ).fetchone()[0]
        marks = ",".join("?" * len(REACHED_DISPATCH))
        latest = c.execute(
            f"SELECT MAX(created) FROM reservations WHERE state IN ({marks})", REACHED_DISPATCH
        ).fetchone()[0]
        out["latest_created_of_dispatched_states"] = _iso(latest)
        if has_target:
            out["targets"] = {}
            for target, state, count, last in c.execute(
                "SELECT target_id,state,COUNT(*),MAX(created) FROM reservations "
                "GROUP BY target_id,state ORDER BY 1,2"
            ):
                item = out["targets"].setdefault(str(label(target)), {})
                item[state] = {"count": count, "last_created": _iso(last)}
        domains = {}
        for limit_id, scope_id, state, count, reserved, consumed, first, last, ended in c.execute(
            "SELECT e.limit_id,e.scope_id,r.state,COUNT(*),SUM(e.reserved),SUM(e.consumed),"
            "MIN(r.created),MAX(r.created),MAX(r.ended) FROM entries e "
            "JOIN reservations r ON r.id=e.reservation_id "
            "GROUP BY e.limit_id,e.scope_id,r.state ORDER BY 1,2,3"
        ):
            key = f"{label(limit_id)} @ {label(scope_id)}"
            domains.setdefault(key, {})[state] = {
                "count": count,
                "reserved": reserved,
                "consumed": consumed,
                "first_created": _iso(first),
                "last_created": _iso(last),
                "last_ended": _iso(ended),
            }
        out["quota_domains"] = domains
        daily = {}
        for limit_id, day, state, count, reserved, consumed in c.execute(
            "SELECT e.limit_id,date(r.created,'unixepoch'),r.state,COUNT(*),SUM(e.reserved),"
            "SUM(e.consumed) FROM entries e JOIN reservations r ON r.id=e.reservation_id "
            "WHERE r.state IN ('COMMITTED','UNKNOWN','DISPATCHED','RESERVED') "
            "GROUP BY 1,2,3 ORDER BY 1,2,3"
        ):
            daily.setdefault(str(label(limit_id)), {}).setdefault(day, {})[state] = {
                "count": count,
                "reserved": reserved,
                "consumed": consumed,
            }
        out["daily_utc_by_limit"] = daily
        for table, key in (("cooldowns", "scope_id"), ("target_cooldowns", "target_id")):
            if table in tables:
                out[table] = {
                    label(k): {"until": _iso(u), "active": u > now}
                    for k, u in c.execute(f"SELECT {key},until FROM {table} ORDER BY 1")
                }
        out["recovery_cursor_present"] = bool(
            "recovery_cursor" in tables
            and c.execute("SELECT COUNT(*) FROM recovery_cursor").fetchone()[0]
        )
        if "audit_state" in tables:
            row = c.execute(
                "SELECT active,epoch,changed,last_success,last_failure,last_failure_reason "
                "FROM audit_state WHERE id=1"
            ).fetchone()
            audit = {"present": row is not None}
            if row:
                audit.update(
                    active=bool(row[0]),
                    epoch=row[1],
                    changed=_iso(row[2]),
                    last_success=_iso(row[3]),
                    last_failure=_iso(row[4]),
                    last_failure_reason=row[5],
                )
            if "audit_outbox" in tables:
                pending, last_event, last_dispatch = c.execute(
                    "SELECT COUNT(*),MAX(occurred),"
                    "MAX(CASE WHEN to_state='DISPATCHED' THEN occurred END) FROM audit_outbox"
                ).fetchone()
                audit.update(
                    outbox_rows=pending,
                    outbox_last_event=_iso(last_event),
                    outbox_last_dispatch=_iso(last_dispatch),
                )
            out["audit"] = audit
        else:
            out["audit"] = {"present": False}
    return out


def stable(result):
    """Only what a faithful copy must preserve, for comparing two copies of one ledger."""
    volatile = {"file_sha256", "sqlite_version", "reserved_leases_past_expiry"}
    kept = {k: v for k, v in result.items() if k not in volatile}
    for table in ("cooldowns", "target_cooldowns"):
        if table in kept:
            kept[table] = {k: {"until": v["until"]} for k, v in kept[table].items()}
    return kept


def compare(first, second):
    with closing(_open_ro(first)) as a, closing(_open_ro(second)) as b:

        def ids(conn, sql):
            return {row[0] for row in conn.execute(sql)}

        result = {}
        for name, sql in (
            ("reservation_ids", "SELECT id FROM reservations"),
            ("request_ids", "SELECT request_id FROM reservations"),
            ("limit_ids", "SELECT id FROM definitions"),
            ("scope_ids", "SELECT DISTINCT scope_id FROM entries"),
        ):
            left, right = ids(a, sql), ids(b, sql)
            result[name] = {"a": len(left), "b": len(right), "shared": len(left & right)}
        if all("target_id" in _columns(c, "reservations") for c in (a, b)):
            sql = "SELECT DISTINCT target_id FROM reservations WHERE target_id IS NOT NULL"
            left, right = ids(a, sql), ids(b, sql)
            result["target_ids"] = {"a": len(left), "b": len(right), "shared": len(left & right)}
        same_definition = 0
        for limit_id, signature in a.execute("SELECT id,signature FROM definitions"):
            row = b.execute("SELECT signature FROM definitions WHERE id=?", (limit_id,)).fetchone()
            same_definition += bool(row and row[0] == signature)
        result["limit_ids_with_identical_definition"] = same_definition
        span = "SELECT MIN(created),MAX(COALESCE(ended,created)) FROM reservations"
        (a0, a1), (b0, b1) = a.execute(span).fetchone(), b.execute(span).fetchone()
        result["activity"] = {
            "a": [_iso(a0), _iso(a1)],
            "b": [_iso(b0), _iso(b1)],
            "time_ranges_overlap": None
            if None in (a0, a1, b0, b1)
            else bool(a0 <= b1 and b0 <= a1),
        }
    return result


def recent(path, count, hash_ids=False):
    label = _label(hash_ids)
    with closing(_open_ro(path)) as c:
        has_target = "target_id" in _columns(c, "reservations")
        target = "target_id" if has_target else "NULL"
        rows = c.execute(
            f"SELECT id,state,inflight,{target},created,ended FROM reservations "
            "ORDER BY created DESC LIMIT ?",
            (count,),
        ).fetchall()
        result = []
        for ordinal, (rid, state, inflight, tgt, created, ended) in enumerate(reversed(rows), 1):
            entries = {
                f"{label(limit)} @ {label(scope)}": {"reserved": reserved, "consumed": consumed}
                for limit, scope, reserved, consumed in c.execute(
                    "SELECT limit_id,scope_id,reserved,consumed FROM entries "
                    "WHERE reservation_id=? ORDER BY 1",
                    (rid,),
                )
            }
            result.append(
                {
                    "ordinal": ordinal,
                    "state": state,
                    "holding_concurrency_slot": bool(inflight),
                    "target": label(tgt),
                    "created": _iso(created),
                    "ended": _iso(ended),
                    "seconds_to_end": None if ended is None else round(ended - created, 3),
                    "entries": entries,
                }
            )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("snapshot")
    s.add_argument("source")
    s.add_argument("destination")
    i = sub.add_parser("inventory")
    i.add_argument("snapshot")
    i.add_argument("--hash-ids", action="store_true")
    i.add_argument("--stable", action="store_true", help="omit file- and time-dependent keys")
    p = sub.add_parser("compare")
    p.add_argument("first")
    p.add_argument("second")
    r = sub.add_parser("recent")
    r.add_argument("snapshot")
    r.add_argument("--count", type=int, default=4)
    r.add_argument("--hash-ids", action="store_true")
    args = parser.parse_args(argv)
    if args.command == "snapshot":
        return snapshot(args.source, args.destination)
    if args.command == "inventory":
        result = inventory(args.snapshot, args.hash_ids)
        if args.stable:
            result = stable(result)
    elif args.command == "compare":
        result = compare(args.first, args.second)
    else:
        result = recent(args.snapshot, max(1, args.count), args.hash_ids)
    print(json.dumps(result, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
