"""Local operator recovery of unresolved quota reservations (M08.3).

Replaces the raw SQL and Python snippets of the M05 manual procedure
(docs/M05_SECURITY.md, "Manual recovery of uncertain concurrent slots"):

    python -m zerocost_gateway.quotas.admin unresolved [--limit N]
    python -m zerocost_gateway.quotas.admin preview --reservation ID
    python -m zerocost_gateway.quotas.admin recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES
    python -m zerocost_gateway.quotas.admin release-slot --reservation ID \\
        --confirm CONFIRMED_TERMINAL_PROVIDER_REQUEST

Configuration comes only from the trusted local environment (``ZEROCOST_QUOTA_DATABASE``,
``ZEROCOST_AUDIT_OUTBOX_MAX_EVENTS``). No provider, credential, registry, network or quota
policy code is loaded. The ledger must exist; nothing is created.

Read-only (``QuotaRepository(read_only=True)``, SQLite ``mode=ro``; no recovery, no clock
write, no lock file created):

- ``unresolved``: RESERVED, DISPATCHED and UNKNOWN reservations, oldest first, bounded
  (default 50, at most 500): id, state, concurrent slot, UTC times, age, whether a local
  worker holds the reservation.
- ``preview``: one reservation: state, the operation that applies, whether it is permitted
  now and why not, the amounts that stay charged and the expected change. A preview is not
  an authorization: the mutating command revalidates everything in its own transaction.

Mutating (stop every gateway process first; both reuse the authoritative ledger
operations and refuse a ledger whose schema is not v4 or v5, so nothing is migrated):

- ``recover-orphans``: ``QuotaRepository.recover()`` (M05 step 4, also run at every gateway
  start): DISPATCHED reservations whose execution lock is free become UNKNOWN (amounts stay
  charged, concurrent slot kept); RESERVED reservations whose lease expired become
  EXPIRED.
- ``release-slot``: ``QuotaRepository.release_concurrent_marker()`` (M05 step 5): only the
  concurrent slot of one UNKNOWN reservation is released. State stays UNKNOWN; request and
  token amounts stay conservatively charged in their windows; nothing becomes COMMITTED,
  zero or provider-confirmed. Use it only with provider evidence that this request is
  terminal. Refused (``quota_recovery_refused``, nothing changed) when the id is invalid
  or unknown, the reservation is not UNKNOWN or holds no slot, its worker still holds the
  lock, or a DISPATCHED reservation has a running worker.

With audit coverage active on the ledger (M08.2), both record their events in the same
transaction (``orphan_recovered``, ``reservation_expired``, ``concurrent_marker_cleared``);
deliver them with ``python -m zerocost_gateway.audit.admin drain``. Without coverage no
durable audit event is captured.

Output is JSON; errors are fixed, sanitized codes on standard error (exit 2). Reservation
ids are random ledger identifiers shown only to this local operator workflow.
"""

import argparse
import json
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

EXIT_ERROR = 2
ORPHANS_PHRASE = "RECOVER_ORPHANED_DISPATCHES"
TERMINAL_PHRASE = "CONFIRMED_TERMINAL_PROVIDER_REQUEST"
MAX_UNRESOLVED = 500


def _iso(timestamp):
    from zerocost_gateway.diagnostics.checks import iso

    return iso(timestamp)


def _parser():
    parser = argparse.ArgumentParser(
        prog="python -m zerocost_gateway.quotas.admin",
        description="ZeroCost quota reservation recovery (local operator only)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("unresolved", help="read-only list of unresolved reservations")
    listing.add_argument("--limit", type=int, default=50)
    preview = commands.add_parser("preview", help="read-only recovery preview")
    preview.add_argument("--reservation", required=True)
    orphans = commands.add_parser("recover-orphans", help="recover orphaned dispatches")
    orphans.add_argument("--confirm", required=True)
    release = commands.add_parser("release-slot", help="release one UNKNOWN concurrent slot")
    release.add_argument("--reservation", required=True)
    release.add_argument("--confirm", required=True)
    return parser


def _ledger_version(path) -> int:
    from zerocost_gateway.domain.errors import QuotaRecoveryRefused

    if not Path(path).is_file():
        raise QuotaRecoveryRefused("ledger_missing")
    try:
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as conn:
            return conn.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.Error:
        from zerocost_gateway.domain.errors import QuotaPersistenceError

        raise QuotaPersistenceError() from None


def _reader(settings, clock):
    from zerocost_gateway.quotas.repository import QuotaRepository

    _ledger_version(settings.quota_database)
    return QuotaRepository(settings.quota_database, read_only=True, clock=clock)


def _writer(settings):
    from zerocost_gateway.domain.errors import QuotaRecoveryRefused
    from zerocost_gateway.quotas.repository import QuotaRepository

    if _ledger_version(settings.quota_database) not in (4, 5):
        raise QuotaRecoveryRefused("ledger_schema_unsupported")
    # audit=None: capture follows the ledger (M08.2); a v4/v5 ledger is not changed by
    # initialization (every statement is IF NOT EXISTS, no column is missing).
    return QuotaRepository(settings.quota_database, audit_capacity=settings.audit_outbox_max_events)


def _age(now, timestamp):
    from zerocost_gateway.diagnostics.checks import duration

    return None if timestamp is None else duration(now - timestamp)


def _plan(row, now):
    """The applicable operation for one reservation, as the mutating commands decide it."""
    state, slot = row["state"], bool(row["inflight"])
    if state == "UNKNOWN" and slot:
        if row["lock_held"]:
            return "release-slot", False, "in_progress"
        if row["held_dispatch_locks"]:
            return "release-slot", False, "gateway_active"
        return "release-slot", True, None
    if state == "UNKNOWN":
        return None, False, "no_concurrent_slot"
    if state == "DISPATCHED":
        if row["lock_held"]:
            return "recover-orphans", False, "in_progress"
        return "recover-orphans", True, None
    if state == "RESERVED":
        if row["expires"] <= now:
            return "recover-orphans", True, None
        return None, False, "not_unknown"
    return None, False, "not_unknown"


def _expected(row, operation):
    if operation == "release-slot":
        return {
            "state": "UNKNOWN (unchanged)",
            "concurrent_slot": "released (inflight 1 -> 0)",
            "amounts": "unchanged; still conservatively charged in their windows",
        }
    if operation == "recover-orphans" and row["state"] == "DISPATCHED":
        return {
            "state": "DISPATCHED -> UNKNOWN",
            "concurrent_slot": "kept (inflight 1)",
            "amounts": "unchanged; conservatively charged as UNKNOWN",
        }
    if operation == "recover-orphans":
        return {
            "state": "RESERVED -> EXPIRED (lease passed, never dispatched)",
            "concurrent_slot": "released with the reservation",
            "amounts": "released: the request was never sent",
        }
    return None


def run(args, settings, *, clock=time.time) -> dict:
    from datetime import datetime, timezone

    from zerocost_gateway.domain.errors import QuotaRecoveryRefused

    def now_dt():
        return datetime.fromtimestamp(clock(), timezone.utc)

    if args.command == "unresolved":
        if not 0 < args.limit <= MAX_UNRESOLVED:
            raise QuotaRecoveryRefused("unspecified")
        repo = _reader(settings, now_dt)
        facts = repo.inspect(integrity=False, unresolved_limit=args.limit)
        now = clock()
        items = []
        for row in facts["unresolved"]:
            items.append(
                {
                    "reservation_id": row["id"],
                    "state": row["state"],
                    "concurrent_slot": bool(row["inflight"]),
                    "created": _iso(row["created"]),
                    "age": _age(now, row["created"]),
                    "ended": _iso(row["ended"]),
                    "lease_expires": _iso(row["expires"]) if row["state"] == "RESERVED" else None,
                    "worker_running": repo.lock_held(row["id"])
                    if row["state"] in {"DISPATCHED", "UNKNOWN"}
                    else None,
                }
            )
        return {
            "command": "unresolved",
            "count": len(items),
            "limit": args.limit,
            "reservations": items,
            "by_state": {state: item["count"] for state, item in sorted(facts["states"].items())},
        }
    if args.command == "preview":
        repo = _reader(settings, now_dt)
        row = repo.reservation(args.reservation)
        if row is None:
            raise QuotaRecoveryRefused("not_found")
        now = clock()
        operation, permitted, refusal = _plan(row, now)
        return {
            "command": "preview",
            "read_only": True,
            "reservation_id": row["id"],
            "state": row["state"],
            "concurrent_slot": bool(row["inflight"]),
            "created": _iso(row["created"]),
            "age": _age(now, row["created"]),
            "ended": _iso(row["ended"]),
            "worker_running": row["lock_held"],
            "operation": operation,
            "permitted_now": permitted,
            "refusal": refusal,
            "remains_charged": [
                {"limit": item["limit"], "reserved": item["reserved"], "consumed": item["consumed"]}
                for item in row["quantities"]
            ],
            "expected_change": _expected(row, operation),
            "audit": "recorded in the same transaction (audit coverage active)"
            if row["audit_active"]
            else "audit coverage inactive: no durable audit event is captured",
            "note": "a preview is not an authorization; the recovery command revalidates "
            "every condition in its own transaction; stop every gateway process first",
        }
    if args.command == "recover-orphans":
        if args.confirm != ORPHANS_PHRASE:
            raise QuotaRecoveryRefused("not_confirmed")
        repo = _writer(settings)
        before = repo.inspect(integrity=False)["states"]
        repo.recover()
        after = repo.inspect(integrity=False)["states"]
        return {
            "command": "recover-orphans",
            "before": {state: item["count"] for state, item in sorted(before.items())},
            "after": {state: item["count"] for state, item in sorted(after.items())},
            "note": "amounts of recovered DISPATCHED work stay charged as UNKNOWN; a held "
            "worker lock is never recovered",
        }
    # release-slot
    if args.confirm != TERMINAL_PHRASE:
        raise QuotaRecoveryRefused("not_confirmed")
    repo = _writer(settings)
    repo.release_concurrent_marker(args.reservation)
    return {
        "command": "release-slot",
        "reservation_id": args.reservation,
        "state": "UNKNOWN",
        "concurrent_slot": False,
        "amounts": "unchanged; still conservatively charged",
    }


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    from pydantic import ValidationError

    from zerocost_gateway.domain.errors import GatewayError
    from zerocost_gateway.settings import Settings

    try:
        settings = Settings()
        output = run(args, settings)
    except GatewayError as exc:
        reason = getattr(exc, "reason", None)
        print(
            f"quota admin: {exc.code}" + (f" ({reason})" if isinstance(reason, str) else ""),
            file=sys.stderr,
        )
        return EXIT_ERROR
    except (ValidationError, ValueError, OSError):
        print("quota admin: configuration_invalid", file=sys.stderr)
        return EXIT_ERROR
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
