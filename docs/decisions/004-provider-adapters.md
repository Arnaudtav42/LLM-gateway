# ADR: Provider adapters using LiteLLM

**Status:** Accepted target design; implementation may be deferred.

## Context

Providers differ in capabilities and request/response semantics.

## Decision

Use a provider abstraction with LiteLLM as a future implementation aid; isolate it from domain logic and verify each integration.

## Alternatives

Direct SDKs everywhere; a single provider-specific implementation.

## Consequences

Less duplicated transport work, but library changes and provider differences still need testing; no adapter is implemented in M00.
