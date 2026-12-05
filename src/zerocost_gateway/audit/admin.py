"""Local operator administration of durable quota audit history (M08.2).

    python -m zerocost_gateway.audit.admin status
    python -m zerocost_gateway.audit.admin drain [--max-events N]
    python -m zerocost_gateway.audit.admin history [--limit N] [--reservation ID]
                                                   [--kind KIND] [--since ISO8601]
    python -m zerocost_gateway.audit.admin export [--limit N] [--since ISO8601]
    python -m zerocost_gateway.audit.admin cleanup [--confirm]
    python -m zerocost_gateway.audit.admin deactivate --confirm END_AUDIT_COVERAGE
                                                      [--accept-uncovered-unknown]

Configuration comes only from the trusted local environment, as for the gateway:
``ZEROCOST_QUOTA_DATABASE``, ``ZEROCOST_AUDIT_DATABASE``, ``ZEROCOST_AUDIT_RETENTION_DAYS``
and ``ZEROCOST_AUDIT_MAX_EVENTS`` (plus ``ZEROCOST_STORAGE_DATABASE``, only to refuse a
path collision). No provider, credential, registry, network or quota-policy code is used.
Nothing is created: the ledger and the audit database must already exist.

Read-only (open both databases with SQLite ``mode=ro``; no write of any kind):

- ``status``: ledger outbox state (coverage, pending and claimed events, oldest pending
  event and its age, last delivery success and sanitized last failure) and audit database
  aggregates (events, latest audited state per reservation, retention, size).
- ``history``: newest first, at most 500 sanitized events, optional filters.
- ``export``: JSON Lines on standard output. The first line is a coverage record
  (``{"record": "coverage", ...}``: recorded coverage periods, how each ended, and the
  retention boundary), then at most 1,000,000 events, oldest first.

Mutating (documented effects; quota usage is never reset or modified):

- ``drain``: delivers at most ``--max-events`` (default 10,000, at most 100,000) pending
  events, then removes exactly the delivered events from the ledger outbox.
- ``cleanup``: without ``--confirm``, only counts expired audit events; with it, deletes
  expired audit events (``retain_until`` passed). Unexpired history and pending outbox
  events are never touched.
- ``deactivate``: ends audit coverage of the ledger (records ``coverage_ended``, then
  delivers it). Refused while outbox events are pending (drain first; so also while the
  audit database is unavailable or full), while reservations are RESERVED or DISPATCHED,
  and while UNKNOWN reservations exist unless ``--accept-uncovered-unknown`` is given (the
  end is then recorded as incomplete). Needed before running the gateway with
  ``ZEROCOST_AUDIT_ENABLED=false`` on a ledger whose auditing was active. Never deletes
  events and never changes quota rows; the ledger stays at schema v5.

Timestamps are UTC ISO 8601 (``+00:00``). Errors are fixed, sanitized codes.
"""

import argparse
import json
import sys
import time
from datetime import datetime

from zerocost_gateway.quotas.outbox import EVENTS

EXIT_ERROR = 2
DEACTIVATION_PHRASE = "END_AUDIT_COVERAGE"


def _since(text):
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError("an ISO 8601 time with a UTC offset") from None
    if moment.utcoffset() is None:
        raise argparse.ArgumentTypeError("an ISO 8601 time with a UTC offset")
    return moment.timestamp()


def _reservation(text):
    if len(text) != 32 or any(c not in "0123456789abcdef" for c in text):
        raise argparse.ArgumentTypeError("a 32-character reservation id")
    return text


def _parser():
    parser = argparse.ArgumentParser(
        prog="python -m zerocost_gateway.audit.admin",
        description="ZeroCost quota audit history administration (local operator only)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="read-only outbox and audit database status")
    drain = commands.add_parser("drain", help="deliver pending events (bounded)")
    drain.add_argument("--max-events", type=int, default=10_000)
    history = commands.add_parser("history", help="read-only, newest first (bounded)")
    history.add_argument("--limit", type=int, default=50)
    history.add_argument("--reservation", type=_reservation)
    history.add_argument("--kind", choices=sorted(EVENTS))
    history.add_argument("--since", type=_since)
    export = commands.add_parser("export", help="read-only JSON Lines, oldest first (bounded)")
    export.add_argument("--limit", type=int, default=10_000)
    export.add_argument("--since", type=_since)
    cleanup = commands.add_parser("cleanup", help="delete expired audit events")
    cleanup.add_argument("--confirm", action="store_true")
    deactivate = commands.add_parser("deactivate", help="end audit coverage of the ledger")
    deactivate.add_argument("--confirm", required=True)
    deactivate.add_argument("--accept-uncovered-unknown", action="store_true")
    return parser


def _store(settings, *, read_only):
    from zerocost_gateway.audit.config import open_audit_store

    return open_audit_store(settings, create=False, read_only=read_only)


def _status(settings) -> dict:
    from zerocost_gateway.audit.delivery import ledger_status
    from zerocost_gateway.audit.store import iso
    from zerocost_gateway.domain.errors import AuditError

    now = time.time()
    try:
        ledger = ledger_status(settings.quota_database)
    except AuditError as exc:
        ledger = {"available": False, "reason": exc.reason}
    else:
        ledger["available"] = True
        oldest = ledger.get("oldest_pending")
        ledger["oldest_pending_age_seconds"] = None if oldest is None else round(now - oldest, 3)
        for name in ("oldest_pending", "last_success", "last_failure", "coverage_changed"):
            if name in ledger:
                ledger[name] = iso(ledger[name])
    try:
        destination = {"available": True, **_store(settings, read_only=True).stats()}
    except AuditError as exc:
        destination = {"available": False, "reason": exc.reason}
    return {
        "command": "status",
        "ledger_outbox": ledger,
        "outbox_max_events": settings.audit_outbox_max_events,
        "audit_database": destination,
    }


def run(args, settings, *, out=sys.stdout) -> dict | None:
    from zerocost_gateway.domain.errors import AuditError

    if not settings.audit_database:
        raise AuditError("configuration")
    if args.command == "status":
        return _status(settings)
    if args.command == "history":
        events = _store(settings, read_only=True).history(
            limit=args.limit, reservation_id=args.reservation, kind=args.kind, since=args.since
        )
        return {"command": "history", "count": len(events), "limit": args.limit, "events": events}
    if args.command == "export":
        store = _store(settings, read_only=True)
        header = {"record": "coverage", "format": 1, **store.coverage()}
        out.write(json.dumps(header, sort_keys=True, separators=(",", ":")) + "\n")
        for event in store.export(limit=args.limit, since=args.since):
            out.write(json.dumps(event, sort_keys=True, separators=(",", ":")) + "\n")
        return None
    if args.command == "drain":
        from zerocost_gateway.audit.delivery import drain

        result = drain(
            settings.quota_database, _store(settings, read_only=False), max_events=args.max_events
        )
        return {"command": "drain", "max_events": args.max_events, **result}
    if args.command == "cleanup":
        store = _store(settings, read_only=not args.confirm)
        if not args.confirm:
            return {"command": "cleanup", "dry_run": True, "expired": store.expired_count()}
        return {"command": "cleanup", "dry_run": False, "deleted": store.cleanup()}
    # deactivate
    if args.confirm != DEACTIVATION_PHRASE:
        raise AuditError("configuration")
    from pathlib import Path

    from zerocost_gateway.quotas.repository import QuotaRepository

    if not Path(settings.quota_database).is_file():
        raise AuditError("ledger_missing")
    changed = QuotaRepository(settings.quota_database).deactivate_audit(
        accept_uncovered_unknown=args.accept_uncovered_unknown
    )
    result = {"command": "deactivate", "coverage_ended": changed}
    if changed:
        # Deliver the coverage_ended event now (the outbox was empty before it).
        from zerocost_gateway.audit.delivery import drain

        try:
            store = _store(settings, read_only=False)
        except AuditError as exc:
            result["delivery"] = {"delivered": 0, "failure": exc.reason, "pending_events": 1}
        else:
            result["delivery"] = drain(settings.quota_database, store, max_events=10)
    return result


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    from pydantic import ValidationError

    from zerocost_gateway.domain.errors import AuditError, GatewayError
    from zerocost_gateway.settings import Settings

    try:
        settings = Settings()
        output = run(args, settings)
    except AuditError as exc:
        print(f"audit admin: {exc.code} ({exc.reason})", file=sys.stderr)
        return EXIT_ERROR
    except GatewayError as exc:
        print(f"audit admin: {exc.code}", file=sys.stderr)
        return EXIT_ERROR
    except (ValidationError, ValueError, OSError):
        print("audit admin: configuration_invalid", file=sys.stderr)
        return EXIT_ERROR
    if output is not None:
        print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
