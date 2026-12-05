"""Local operator administration of protected storage (M07.4).

    python -m zerocost_gateway.storage.admin stats
    python -m zerocost_gateway.storage.admin list [--category CATEGORY] [--limit N]
    python -m zerocost_gateway.storage.admin delete --category CATEGORY --entry-id ID
    python -m zerocost_gateway.storage.admin cleanup
    python -m zerocost_gateway.storage.admin purge --category CATEGORY [--confirm CATEGORY]

Configuration comes only from the trusted local environment, exactly as for the gateway:
``ZEROCOST_STORAGE_ENABLED``, ``ZEROCOST_STORAGE_DATABASE``, ``ZEROCOST_STORAGE_KEY`` (the
master key) and, for the principal-scoped commands, ``ZEROCOST_GATEWAY_API_KEY`` (the
authenticated gateway bearer whose principal is administered). No secret is accepted on
the command line. The store must already exist: it is opened under the configured key
(a wrong key fails closed) and never created.

- ``stats``: store-wide sanitized aggregates (counts by category, logical bytes, budget,
  expired entries pending cleanup, encryption counter and limit, schema version).
- ``list``: this principal's entries, metadata only (entry id, category, response alias,
  timestamps, size), bounded by ``--limit`` (default 50, at most 500).
- ``delete``: one entry of this principal, selected by its random entry id and category.
  Missing, wrong-category and other principals' entries give the same "not found".
- ``cleanup``: deletes expired entries of every principal (store-wide). Expired entries
  are already unusable; nothing unexpired is touched.
- ``purge``: every entry of this principal in one category. Without ``--confirm`` it only
  reports how many entries would be deleted; ``--confirm`` must repeat the category.

Only rows are deleted: never the database file, its directory or any other file. No
provider, credential, quota, registry or network code is loaded. Errors are fixed,
sanitized codes; nothing prints keys, plaintext, fingerprints, principals or paths.
"""

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from zerocost_gateway.storage.crypto import CATEGORIES

EXIT_ERROR = 2


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()


def _parser():
    parser = argparse.ArgumentParser(
        prog="python -m zerocost_gateway.storage.admin",
        description="ZeroCost protected storage administration (local operator only)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stats", help="store-wide sanitized aggregates")
    listing = commands.add_parser("list", help="this principal's entries, metadata only")
    listing.add_argument("--category", choices=CATEGORIES)
    listing.add_argument("--limit", type=int, default=50)
    delete = commands.add_parser("delete", help="delete one entry of this principal")
    delete.add_argument("--category", choices=CATEGORIES, required=True)
    delete.add_argument("--entry-id", required=True)
    commands.add_parser("cleanup", help="delete expired entries (store-wide)")
    purge = commands.add_parser("purge", help="delete this principal's entries in a category")
    purge.add_argument("--category", choices=CATEGORIES, required=True)
    purge.add_argument("--confirm", choices=CATEGORIES)
    return parser


def _open(settings):
    from zerocost_gateway.storage import files
    from zerocost_gateway.storage.config import open_protected_store, validate_storage_settings
    from zerocost_gateway.storage.errors import StorageDisabledError, StorageUnavailableError

    if validate_storage_settings(settings) is None:
        raise StorageDisabledError()
    path = files.check_path(settings.storage_database or "", quota_database=settings.quota_database)
    if not os.path.isfile(path):
        raise StorageUnavailableError("database")  # administration never creates a store
    return open_protected_store(settings, create=False)


def _principal(settings, store):
    from zerocost_gateway.storage.errors import StorageFormatError

    if settings.gateway_api_key is None or not settings.gateway_api_key.get_secret_value():
        raise StorageFormatError("principal")
    return store.keys.principal_for_authenticated_bearer(
        settings.gateway_api_key.get_secret_value()
    )


def run(args, settings) -> dict:
    store = _open(settings)
    if args.command == "stats":
        return {"command": "stats", **store.stats()}
    if args.command == "cleanup":
        deleted = store.cleanup()
        return {"command": "cleanup", "scope": "expired_entries_all_principals", "deleted": deleted}
    principal = _principal(settings, store)
    if args.command == "list":
        entries = store.list_entries(principal, category=args.category, limit=args.limit)
        for entry in entries:
            entry["created"], entry["expires"] = _iso(entry["created"]), _iso(entry["expires"])
        return {"command": "list", "count": len(entries), "limit": args.limit, "entries": entries}
    if args.command == "delete":
        store.delete_entry(principal, args.category, args.entry_id)
        return {"command": "delete", "category": args.category, "deleted": 1}
    confirmed = args.confirm is not None
    if confirmed and args.confirm != args.category:
        from zerocost_gateway.storage.errors import StorageFormatError

        raise StorageFormatError("category")
    count = store.purge(principal, args.category, confirm=confirmed)
    return {
        "command": "purge",
        "category": args.category,
        "dry_run": not confirmed,
        "matching": count,
        "deleted": count if confirmed else 0,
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
        print(f"storage admin: {exc.code}", file=sys.stderr)
        return EXIT_ERROR
    except (ValidationError, ValueError, OSError):
        print("storage admin: configuration_invalid", file=sys.stderr)
        return EXIT_ERROR
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
