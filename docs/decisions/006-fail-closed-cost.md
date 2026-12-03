# ADR: Fail-closed zero-cost enforcement

**Status:** Accepted target design; implementation may be deferred.

## Context

Provider pricing and eligibility can change and misconfiguration can cause charges.

## Decision

Require explicit authorization, verified current free eligibility, conservative quotas and a Zero Cost Guard on every live attempt, including fallback.

## Alternatives

Trust model names; permit unknown pricing or automatic paid fallback.

## Consequences

Safer defaults may reduce availability; local checks cannot guarantee no charges, so provider-side billing controls are necessary.
