# ADR: Modular monolith

**Status:** Accepted target design; implementation may be deferred.

## Context

A single deployable service needs clear boundaries without distributed operational costs.

## Decision

Use a modular monolith with inward dependency boundaries and async external I/O.

## Alternatives

Microservices; an unstructured single module.

## Consequences

Simple deployment and testing; disciplined boundaries are required as it grows.
