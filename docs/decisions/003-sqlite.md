# ADR: SQLite initial persistence

**Status:** Accepted target design; implementation may be deferred.

## Context

The initial release needs simple local persistent storage.

## Decision

Use SQLite in a future milestone with transaction discipline and SQLAlchemy.

## Alternatives

In-memory only; a separately deployed database.

## Consequences

No additional service; concurrency, migrations, backup and single-host limits require care.
