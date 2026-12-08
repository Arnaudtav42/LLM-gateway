"""H04 read-only report on the SYNTHETIC rehearsal ledger (TEST-ONLY).

Runs in a throwaway container from the production image (uid 10001, no network) with the
rehearsal ledger volume mounted at /app/data, while no gateway is running. It opens the
database read-only, runs ``PRAGMA integrity_check`` and prints one JSON document: file
modes and owners, journal mode, schema version, reservation states and per-limit totals.
Never point it at an owner ledger.
"""

import json
import os
import sqlite3
import stat
import sys

DATA = "/app/data"


def describe(path):
    info = os.lstat(path)
    return {"mode": oct(stat.S_IMODE(info.st_mode)), "uid": info.st_uid, "gid": info.st_gid}


def sidecar_probe():
    """Show the WAL sidecars on the SYNTHETIC ledger: a read-write connection holding a read
    transaction (no write), the directory listing while it is open, then a rollback."""
    db = sqlite3.connect(f"{DATA}/quotas.sqlite3", isolation_level=None)
    try:
        db.execute("BEGIN")
        db.execute("SELECT COUNT(*) FROM reservations").fetchone()
        during = {n: describe(os.path.join(DATA, n)) for n in sorted(os.listdir(DATA))}
        db.execute("ROLLBACK")
    finally:
        db.close()
    after = sorted(os.listdir(DATA))
    print(json.dumps({"label": "sidecar_probe", "during": during, "after_close": after}))


def main():
    if sys.argv[1:] == ["sidecar_probe"]:
        return sidecar_probe()
    files = {".": describe(DATA)}
    for name in sorted(os.listdir(DATA)):
        files[name] = describe(os.path.join(DATA, name))
    locks = os.path.join(DATA, ".quota-locks")
    lock_files = sorted(os.listdir(locks)) if os.path.isdir(locks) else []
    with sqlite3.connect(f"file:{DATA}/quotas.sqlite3?mode=ro", uri=True) as db:
        while_open = sorted(os.listdir(DATA))
        report = {
            "label": sys.argv[1] if len(sys.argv) > 1 else "",
            "files": files,
            "files_while_reader_open": while_open,
            "dispatch_lock_files": len(lock_files),
            "integrity_check": db.execute("PRAGMA integrity_check").fetchone()[0],
            "journal_mode": db.execute("PRAGMA journal_mode").fetchone()[0],
            "user_version": db.execute("PRAGMA user_version").fetchone()[0],
            "states": dict(
                db.execute("SELECT state, COUNT(*) FROM reservations GROUP BY state ORDER BY 1")
            ),
            "reservations": db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0],
            "inflight_unknown": db.execute(
                "SELECT COUNT(*) FROM reservations WHERE state='UNKNOWN' AND inflight=1"
            ).fetchone()[0],
            "limits": {
                row[0]: {"entries": row[1], "reserved": row[2], "consumed": row[3]}
                for row in db.execute(
                    "SELECT limit_id, COUNT(*), SUM(reserved), SUM(consumed) FROM entries "
                    "GROUP BY limit_id ORDER BY 1"
                )
            },
        }
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
