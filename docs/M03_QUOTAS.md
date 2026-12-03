# M03 quota configuration and operation

> M05 adds target-bound reservations and quota-policy revision pinning. Stop all old processes and follow [M05 upgrade and recovery](M05_SECURITY.md) before live use or policy changes.

Quota accounting is local and conservative. It does not retrieve provider usage, independently verify provider limits, establish billing protection, or replace provider-side controls. The operator must first inspect the actual authorized account's current limits, scope boundaries, reset policy, token admission rules and documentation, including any shared organization/project/model limits. Never assume that multiple keys imply independent quotas. The synthetic values in `config/gateway.example.yaml` and `config/quotas.example.yaml` are disabled examples, not provider facts.

## Configure before live execution

For a registry target, add `quota_limits` to the same private registry YAML and assign all applicable scope IDs to the target. Provider, account, project, credential, model and shared-model-group scopes that can be resolved from configured entities are included automatically; organization scopes must be attached explicitly. Set `quota_scopes_verified: true` on that target only after checking that the scope set is complete. Any missing scope, disabled scoped limit, missing request or total-token limit, invalid or expired evidence, or unapproved token estimator causes a fail-closed quota configuration error. Scope completeness is an operator assertion, not an external check. Different target aliases can refer to the same scope. Do not copy billing evidence or quota assumptions across accounts.

Each limit needs a unique `id`, `scope_id`, `metric` (`REQUESTS`, `TOKENS`, `INPUT_TOKENS`, `OUTPUT_TOKENS`, `CONCURRENT_REQUESTS`), positive `capacity`, `accounting_basis`, `source`, `enabled`, and `window`. Windows are `rolling` with `duration_seconds`; `fixed` with `duration_seconds` and an explicit timezone-aware `anchor`; `calendar_day` with an IANA `timezone`; or `concurrent` for concurrent requests. `source` is `local`, `operator`, or `provider_verified`. The last two require `source_reference`, timezone-aware `verified_at` and `expires_at`; never label an assertion provider-verified without evidence. The software does not independently check the reference. For each token metric, `allow_estimates: true` explicitly accepts the local estimator. A fixed stricter local limit is not evidence that the actual provider limit is known or that no other process uses it.

The default input estimate uses UTF-8 byte length plus per-message framing, with a 25% margin; the explicit `max_tokens` is reserved for output. It is an approximation, not a proven upper bound for a provider tokenizer or admission calculation. Configure the estimator only if its uncertainty and independent provider controls are acceptable for the account. `actual` commits reported usage when supplied; missing usage is UNKNOWN. `estimated`, `reserved_maximum`, and `provider_admission` preserve the reserved amount. Provider admission policies whose requirements cannot be represented safely are unsupported; do not enable them. Overruns are stored without clamping and block further capacity. Set conservative capacities and retain external provider rate limits.

Set `ZEROCOST_QUOTA_DATABASE` to an access-controlled persistent local SQLite path, e.g. `data/quotas.sqlite3`. Set existing live, authentication and owner verification settings as described in [M02 setup](M02_CONFIGURATION.md). When the registry is used, `ZEROCOST_QUOTA_POLICY_FILE` and legacy `ZEROCOST_QUOTA_SCOPES_VERIFIED` do not substitute for target scope verification. Do not use a network filesystem or share the SQLite file across hosts. Back up or restore the database with SQLite-safe procedures, including WAL state; deleting, replacing, rolling back or restoring an old database can lose consumed quota. Stop live execution if persistence integrity is uncertain. Never place secrets or payloads in the quota configuration or database.

For the legacy M01 target, preserve existing environment settings and copy `config/quotas.example.yaml` to the Git-ignored `config/quotas.local.yaml`. Configure **actual independently checked** limits and enable all relevant limits; retain at least one request and one total-token policy, and set `allow_estimates: true` only after accepting the estimator limitation. Set, for example (replace the internal aliases to match your own file):

```zsh
export ZEROCOST_QUOTA_POLICY_FILE=config/quotas.local.yaml
export ZEROCOST_QUOTA_DATABASE=data/quotas.sqlite3
export ZEROCOST_QUOTA_SCOPE_IDS='["example-scope"]'
export ZEROCOST_QUOTA_SCOPES_VERIFIED=true
```

This explicit migration is required: old legacy configurations without quota policies now deny live execution. A legacy scope alias must represent all actual shared provider limits; migrate to the registry to describe multiple accounts and quota associations. The existing Zero Cost Guard and owner-local restrictions are unchanged. Recheck expiring billing and quota evidence independently; do not extend stale attestations automatically. No provider credential or real quota value is supplied by this guide.

## Transactions, recovery and retention

A SQLite `BEGIN IMMEDIATE` transaction checks and reserves all limits together across connections. WAL mode and foreign keys are enabled, with a three-second lock timeout. Nothing keeps a SQLite transaction open during provider calls. State transitions are `RESERVED -> DISPATCHED -> COMMITTED` or `UNKNOWN`; a pre-dispatch reservation may become `RELEASED` or `EXPIRED`. Dispatch is recorded before the external call, and a per-reservation POSIX file lock is held from before dispatch through reconciliation. Recovery expires undispatched leases and detects orphaned dispatched records only when it can acquire their lock; such records become UNKNOWN. A locked in-flight reservation is never treated as abandoned. Use one host and a local filesystem with reliable POSIX locks.

Request and token reservations with uncertain consumption remain accounted until their window expires; an in-flight reservation carries across boundaries. Calendar windows use the configured timezone and daylight-saving transition. Completed requests spanning a boundary count conservatively in the current window. Clock regression relative to the latest persisted transaction denies accounting. A timeout or crash may leave an unknown concurrency slot reserved indefinitely because the provider might still be processing; no automatic administrative reset is exposed. Recover only with reliable external evidence and an explicit reviewed operational procedure. Finalized events outside all configured windows are pruned in bounded batches; unresolved concurrency slots are retained. Quota policy changes require a reviewed migration that preserves active accounting; silently reinterpreting prior data under a different scope, metric, window or accounting basis is rejected. M05 additionally pins capacities, evidence and scope/target memberships; do not replace IDs to reset consumed usage. Policies are loaded once per service; restart the service after any configuration change. Initial WAL/schema creation is serialized across local processes with a bounded lock, while all quota reservations remain coordinated by SQLite transactions.

Groq's [documented rate headers](https://console.groq.com/docs/rate-limits) distinguish daily request and per-minute token data. Valid zero-remaining and bounded reset headers cause a conservative cooldown across the target's applicable scopes; OpenRouter's documented zero-remaining/reset headers are treated similarly. `Retry-After` from HTTP 429 is recorded conservatively. Ambiguous headers never increase capacity. Missing/unsupported provider feedback is not treated as remaining capacity. There are no automatic retries or alternate targets.

## Inspect locally

With the same registry or legacy environment configuration and an initialized database:

```sh
python -m zerocost_gateway.cli quotas status
```

This read-only command displays public aliases, local metrics, configured capacities, locally used and reserved amounts, remaining local capacity, unknown amounts and known fixed/calendar reset times. It resolves no credentials, prints no private scope identifiers, and makes no provider request. Its sample demand is illustrative and availability is advisory; only an atomic reservation authorizes an attempt. A reliable next-eligible time is not always available, particularly for rolling windows and in-flight work.

Docker Compose mounts a named persistent volume at `/app/data`, writable by the non-root UID 10001, with `ZEROCOST_QUOTA_DATABASE=/app/data/quotas.sqlite3`. Mount private configuration read-only separately. Preserve the volume across container replacement. Standard Docker startup does not bypass the owner-attestation loopback restriction.
