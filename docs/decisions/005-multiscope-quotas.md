# ADR: Multi-account and multi-scope quotas

**Status:** Accepted target design; implementation may be deferred.

## Context

Authorized credentials can share overlapping provider-defined limits.

## Decision

Model accounts, projects, credentials and multiple quota scopes; atomically reserve every applicable limit.

## Alternatives

Per-key quota counters; assuming each account or project is independent.

## Consequences

Accurate representation requires verified provider policies and careful concurrency and reconciliation.
