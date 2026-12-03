# ADR: OpenAI-compatible public interface

**Status:** Accepted target design; implementation may be deferred.

## Context

Clients need a familiar interoperable interface.

## Decision

Target OpenAI-compatible chat completions and model listing. M00 exposes neither.

## Alternatives

A proprietary gateway API; provider-specific public endpoints.

## Consequences

Client interoperability, but compatibility must be verified and upstream semantics normalized.
