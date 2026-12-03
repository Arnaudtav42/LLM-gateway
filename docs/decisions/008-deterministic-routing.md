# ADR 008: Deterministic quota-aware routing and conservative fallback

- **Status:** Accepted for M04 review; owner validation pending.
- **Context:** Explicitly authorized targets can share limits or have uncertain provider outcomes. A routing snapshot is stale as soon as it is read, and a second inference after an ambiguous failure may duplicate consumption.
- **Decision:** Configure virtual aliases as explicit target lists. Filter by existing guard, capabilities and quota snapshots before deterministic weighted scoring. Require a fresh atomic reservation, final authorization and transactional cooldown check for every attempt. Bound evaluations, attempts and deadline. Permit 429 fallback only when explicitly enabled for an owner-asserted independent target pair, different providers/accounts and disjoint configured scopes; no fallback for ambiguous failures.
- **Alternatives:** An external routing framework or ML-based selection adds dependencies and makes policies harder to review; unconstrained automatic retries or treating keys as separate quota pools can bypass limits.
- **Consequences:** Routing remains reviewable, bounded and testable offline but may reject useful alternatives. Operator attestations and local estimates cannot prove provider independence, actual remaining quota or billing protection. Process-local statistics reset on restart.
