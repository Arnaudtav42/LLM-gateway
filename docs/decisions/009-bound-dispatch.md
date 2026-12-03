# ADR 009: Common target-bound dispatch authorization

- **Status:** Accepted for M05 review; owner validation pending.
- **Context:** Legacy and registry evidence used separate critical checks, and quota reservations did not persist the intended logical request, attempt or target. OpenRouter also documents per-request pricing.
- **Decision:** Normalize both evidence formats into one fail-closed evaluator. Bind each live reservation to logical request, unique attempt, target configuration, applicable scopes and demand; verify those values atomically with cooldowns and the one-time dispatch transition. Recheck policy after lock waits. Require explicit evidence source, pricing and context; cap documented OpenRouter per-request pricing at zero. Retain trusted test injection without exposing it through HTTP.
- **Alternatives:** Maintaining two independent security guards invites drift. An internal signed-token framework adds unnecessary complexity; SQLite-bound identifiers and configuration fingerprints are sufficient within the trusted single-service boundary.
- **Consequences:** Existing legacy and OpenRouter configurations need explicit migration. Policy revisions cannot silently drift across new processes; reviewed migration and durable SQLite are necessary. Operator evidence and provider-side billing remain external trust assumptions, not a zero-charge guarantee.
