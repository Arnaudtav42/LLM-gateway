# Requirements and traceability

M00–M06 requirements are implemented and offline tested (see the traceability sections below); M07.1 implements the execution-mode policy and the deterministic offline mock part of FR-008; M07.2 the protected storage; M07.3 the opt-in record and offline replay parts of FR-008 with SEC-004 and SEC-005 recording controls; M07.4 the opt-in exact cache part of FR-008 and local storage administration (M07 VALIDATED 2026-12-05, offline integration); M08.1 the process-local metrics part of FR-009 (VALIDATED 2026-12-05, offline only); M08.2 the durable quota audit history (READY_FOR_REVIEW, offline only); M08.3, M08.4 and M09 are design targets. Owner-reported live evidence covers only the scoped v0.1.0 matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md) (Groq, Gemini and OpenRouter Flint paths listed there); everything else is verified offline only. Milestone references identify the first intended delivery; later milestones may strengthen earlier behavior.

| ID | Requirement | Milestone |
| --- | --- | --- |
| FR-001 | Provide credential-free health and package-version endpoints. | M00 |
| FR-002 | Provide an OpenAI-compatible chat completions and model listing interface. | M01 |
| FR-003 | Support provider abstraction, multiple providers and models, and authorized accounts, organizations, projects and secret references. | M01, M02 |
| FR-004 | Represent provider-defined shared and independent quota scopes and reserve all applicable limits atomically. | M03 |
| FR-005 | Select capability-aware, quota-aware authorized targets with safe automatic fallback. | M04 |
| FR-006 | Enforce verified free-only policy on every live attempt. | M05 |
| FR-007 | Support tool calling and streaming with compatible clients. | M06 |
| FR-008 | Support exact response cache and opt-in record, offline replay and deterministic offline mock. | M07 |
| FR-009 | Supply structured sanitized logging, metrics and reliability controls. | M08 |
| NFR-001 | Use a modular monolith, asynchronous external I/O and framework-independent domain logic. | M00, M01 |
| NFR-002 | Deploy as one service with Docker and SQLite for initial persistence. | M00, M02 |
| NFR-003 | Verify provider pricing, eligibility and limits before live use; these may change. | M05, M09 |
| SEC-001 | Keep provider credentials server-side via secret references; never commit or log keys or unnecessary account IDs. | M00, M02 |
| SEC-002 | Require authorized provider/account selection; do not automate account creation or bypass provider limits. | M00, M02, M04 |
| SEC-003 | Fail closed for unknown billing, eligibility or stale pricing; never automatically enable paid fallback. | M00, M05 |
| SEC-004 | Disable live inference and sensitive payload logging by default; recording requires opt-in. | M00, M05, M07 |
| SEC-005 | Protect against cross-account access, quota races, untrusted responses and sensitive recordings. | M02, M03, M07, M09 |
| TEST-001 | Run meaningful automated tests without provider credentials or live inference in CI. | M00–M09 |
| TEST-002 | Exercise quota concurrency, fallback, timeout, streaming, security and tool compatibility. | M03–M09 |
| TEST-003 | Run live smoke tests only explicitly and outside CI after eligibility and billing verification. | M09 |

## M02 implementation traceability

- **FR-M02-01:** Startup configuration represents providers, accounts, projects, credentials, models and explicit targets (M02).
- **FR-M02-02:** A public alias resolves to one configured target; no automatic routing (M02; virtual models M04).
- **FR-M02-03:** Shared and overlapping provider quota scopes are retained without accounting (M02; enforcement M03).
- **FR-M02-04:** Groq, Gemini Developer API and OpenRouter use explicitly configured adapters (M02; new providers later).
- **SEC-M02-01:** Target-bound, unexpired billing and eligibility evidence is required before resolving an explicit environment secret (M02; comprehensive enforcement M05).
- **SEC-M02-02:** Fixed provider endpoints, one attempt, no credential discovery or automatic paid fallback (M02).
- **SEC-M02-03:** Owner attestations require loopback local development and expire within 24 hours (M02).
- **TEST-M02-01:** Offline mocks cover isolation, cross-references, negative policy paths and provider transports (M02).

## M03 implementation traceability

- **FR-M03-01:** Resolve all explicitly configured and inferable provider quota scopes; reserve all configured limits atomically in persistent local SQLite (M03).
- **FR-M03-02:** Reconcile actual, estimated and provider-admission usage conservatively, and retain unknown consumption (M03).
- **FR-M03-03:** Expose read-only local quota snapshots without secrets or provider-capacity claims (M03).
- **SEC-M03-01:** Every live path, including legacy configuration, requires authorized quota reservation and durable dispatch (M03).
- **TEST-M03-01:** Exercise quota concurrency, failures, recovery, window boundaries and offline API behavior (M03).

## M04 implementation traceability

- **FR-M04-01:** Resolve configured virtual aliases to explicit, bounded target lists; preserve exact physical aliases (M04).
- **FR-M04-02:** Apply security, capability and quota filters before deterministic scoring and reservation (M04).
- **FR-M04-03:** Permit only bounded 429 fallback between explicitly owner-asserted independent targets; stop on ambiguous outcomes (M04).
- **SEC-M04-01:** Reauthorize and reserve each attempt and atomically recheck cooldown before dispatch (M04).
- **TEST-M04-01:** Exercise fallback, quota races, deadlines and confidentiality offline (M04).

## M05 implementation traceability

- **SEC-M05-01:** Normalize legacy and registry evidence into common fail-closed authorization with explicit evidence source and local-owner restrictions (M05).
- **SEC-M05-02:** Bind each dispatch reservation to its logical request, unique attempt, configured target, scopes and current demand (M05).
- **SEC-M05-03:** Recheck capabilities, quotas, authorization, adapter and cooldown before every provider invocation, including fallback (M05).
- **SEC-M05-04:** Restrict provider endpoints, secrets and request parameters and require verified OpenRouter per-request zero pricing (M05).
- **TEST-M05-01:** Exercise adversarial dispatch, evidence, outbound transport and fallback scenarios without live access (M05).

## M06 implementation traceability

- **FR-M06-01:** Accept bounded function definitions and complete, unambiguous tool histories; tools execute only in the client (M06).
- **FR-M06-02:** Route only to explicitly asserted model capabilities and return the physical alias for subsequent turns (M06).
- **FR-M06-03:** Support permitted JSON formats and OpenAI-compatible SSE without fabricating usage or retrying partial streams (M06).
- **SEC-M06-01:** Preserve the M05 guard and bound quota reservation on every agent or stream attempt (M06).
- **TEST-M06-01:** Verify SDK/framework compatibility and failure accounting without live inference (M06).

## M07.1 implementation traceability

- **FR-M07-01:** The execution mode comes only from trusted configuration. MOCK is the default; REPLAY and RECORD refuse explicitly; LIVE is unchanged (`test_execution_modes_m07.py`).
- **FR-M07-02:** The deterministic mock serves eight fixed scenarios through the OpenAI-compatible contract (`test_mock_engine.py`, the offline example tests).
- **SEC-M07-01:** Offline modes never reach a provider adapter, HTTP client, DNS, credential, quota database, cooldown or routing statistic, and never silently enable live. Contradictory configurations are refused at startup (`test_execution_modes_m07.py`, `scripts/validate_docker.sh`).
- **SEC-M07-02:** Gateway authentication and request limits stay mandatory offline. Clients cannot select modes or scenarios, and mock output is marked synthetic.
- **SEC-M07-03:** The public alias prefix `mock-` is reserved for synthetic scenarios. Live configurations using it are refused, and reserved aliases never reach a live provider (`test_mock_namespace_m07.py`).
- **Not yet implemented:** RECORD, REPLAY, exact cache, the SEC-004 recording opt-in and SEC-005 recording protection (M07.2+).

## M07.2 implementation traceability (storage primitives; not integrated)

- **SEC-M07-04:** Persistent payloads are encrypted with AES-256-GCM. Security-relevant metadata is authenticated, nonces are fresh, and versions are explicit. Nothing falls back to plaintext (`test_storage_crypto.py`, `test_protected_storage.py`).
- **SEC-M07-05:** The master key is explicit, strictly validated, never generated, derived or persisted by the gateway, and absent from repr, errors and logs. Storage is disabled by default and needs no key when disabled. A database is bound to its master key by an HMAC verifier and refuses any other key before entries are touched; each database has its own AES-256-GCM key and a persistent encryption cap of 2³¹.
- **SEC-M07-06:** Entries are bound to a principal derived from the authenticated gateway identity. Cross-principal reads and deletes are indistinguishable from missing entries.
- **SEC-M07-07:** Entry size, logical budget, TTL and retention are enforced transactionally. Unexpired entries are never evicted, and quota data is never touched.
- **SEC-M07-08:** Owner-only, symlink-free, dedicated database files under trusted parent directories. Quota-database collisions, foreign databases, unsupported schemas and databases substituted while open are refused without reset.
- **SEC-004 and SEC-005:** the storage foundations exist. The recording opt-in and request integration are M07.3 (below); the exact cache is M07.4.

## M07.3 implementation traceability (record and replay)

- **FR-M07-03:** RECORD runs the unchanged live pipeline and persists only eligible, validated, `COMMITTED` non-streaming text or JSON completions (`test_record_replay_m07.py`, `examples/record_replay_offline.py`).
- **FR-M07-04:** REPLAY serves exact, unexpired recordings of the caller's principal for operator-authorized aliases, fully offline, with `usage: null` and `X-ZeroCost-Synthetic: replay` (`test_record_replay_m07.py`, `scripts/validate_docker.sh` step 8).
- **SEC-004:** recording is disabled by default and needs explicit operator consent (`ZEROCOST_RECORDING_CONSENT`), live authorization and protected storage; LIVE never records.
- **SEC-005:** recordings are principal-bound, keyed and encrypted; tools, streaming, truncated, failed and `UNKNOWN` results are never recorded; replay never reaches a provider, credential or quota; misses and errors never fall back.
- **SEC-M07-09:** request identity is a versioned, keyed fingerprint of a canonical document covering every response-affecting field; unclassified request fields make recording fail closed; prompts and canonical bytes are never persisted.

## M07.4 implementation traceability (exact cache and storage administration)

- **FR-M07-05:** LIVE serves an exact cached completion only after the current authorization of the alias and target, with `usage: null`, `X-ZeroCost-Cache: hit` and no reservation, credential lookup or provider call; misses run the unchanged LIVE pipeline and store only eligible `COMMITTED` results (`test_exact_cache_m07.py`, `examples/exact_cache_offline.py`, `scripts/validate_docker.sh` step 9).
- **FR-M07-06:** a local CLI reports storage statistics and lists, deletes, cleans up and purges protected entries, metadata only, scoped to the configured principal (`test_storage_admin_m07.py`).
- **SEC-004:** the cache is disabled by default and needs `ZEROCOST_CACHE_ENABLED` and `ZEROCOST_CACHE_CONSENT`, LIVE mode, live inference and protected storage; MOCK, REPLAY and RECORD never cache.
- **SEC-005:** cache entries are principal-bound, keyed in their own category and encrypted; integrity, key and substitution failures fail closed without dispatch; tools, streaming, truncated, failed and `UNKNOWN` results are never cached.
- **SEC-M07-10:** the cache identity covers the principal, identity version, full canonical request, requested and selected aliases and the effective target identity; renewable evidence timestamps are excluded; unclassified registry, request or message fields fail closed.
- **SEC-M07-11:** administration deletes rows only, never files; destructive commands require an explicit selector or confirmation; no secret is accepted in argv.

## M08.1 implementation traceability (observability and metrics)

- **FR-M08-01:** an authenticated `GET /metrics` endpoint exposes bounded, process-local gateway, provider, quota, cache, replay, recording and mock metrics in the Prometheus text format (`test_metrics_m08.py`, `examples/metrics_offline.py`, `scripts/validate_docker.sh` step 7).
- **FR-M08-02:** gateway request, upstream attempt and storage lookup durations are measured separately with a monotonic clock and fixed buckets; streams are measured until their terminal event.
- **SEC-M08-01:** metric labels come from closed sets; no secret, content, identifier or path is exposed; cardinality is bounded under hostile input.
- **SEC-M08-02:** metrics are observational: no authorization, quota, routing, retry or dispatch decision reads them, and they are not the quota ledger.

## M08.2 implementation traceability (durable quota audit history)

- **FR-M08-03:** with `ZEROCOST_AUDIT_ENABLED=true` (LIVE or RECORD), every quota ledger transition (creation, dispatch, release, expiry, reconciliation, UNKNOWN, orphan recovery, the manual concurrent-marker clear and operational pruning) is captured in a transactional outbox in the same SQLite transaction, and delivered at least once, idempotently, to an independent audit database (`test_audit_m08.py`, `examples/audit_offline.py`, `scripts/validate_docker.sh` step 11).
- **FR-M08-04:** UNKNOWN history survives operational pruning; retention (default 30 days) is applied by an explicit cleanup and never removes pending or unexpired events; the coverage boundary is recorded without importing or inventing history.
- **FR-M08-05:** a local CLI reports status, drains (bounded), shows bounded history, exports JSON Lines, cleans up expired events and ends coverage explicitly; read-only commands open both databases read-only.
- **SEC-M08-03:** audit events carry only enumerated, sanitized fields (no content, secret, fingerprint, exception text, path or target/account/model identifier); files are owner-only; foreign databases and path collisions are refused.
- **SEC-M08-04:** audit history never participates in enforcement; audit failure never causes a provider retry, a fallback, a quota reset or fabricated accounting; backpressure refuses only new reservations before dispatch, and already accepted work always reconciles.
- **SEC-M08-05:** the v4 → v5 migration is additive, atomic, idempotent, concurrency-safe and only performed on activation; future schemas are refused.

## M08.3 implementation traceability (operator diagnostics and safe maintenance)

- **FR-M08-06:** `python -m zerocost_gateway.doctor [--json] [--skip-integrity]` reports configuration, evidence, quota, protected storage and audit health with the statuses OK, WARNING, ERROR, DISABLED, NOT_APPLICABLE and NOT_VERIFIED, a basis per check (local fact, owner-attested, recorded evidence, not verified), a versioned JSON contract and documented exit codes 0/1/2/3/64 (`test_doctor_m08.py`, `examples/doctor_offline.py`, `scripts/validate_docker.sh` step 12).
- **FR-M08-07:** quota diagnostics state local accounting only, with UTC ISO 8601 times: `reset_at` for fixed and calendar windows, `earliest_release_at` and `full_release_at` for rolling windows; committed, conservative UNKNOWN and in-flight reserved amounts are reported separately.
- **FR-M08-08:** `python -m zerocost_gateway.quotas.admin` lists unresolved reservations (bounded), previews a recovery without writing, recovers orphaned dispatches and releases the concurrent slot of a confirmed-terminal UNKNOWN reservation, each with an exact confirmation phrase.
- **FR-M08-09:** [OPERATIONS](OPERATIONS.md) documents the recovery workflow, consistent backups with the SQLite backup API, restore warnings and routine maintenance.
- **SEC-M08-06:** the doctor is strictly read-only: it never creates, migrates, recovers, renews, drains, cleans up, activates or decrypts; it never builds a provider, resolves credentials or opens a network connection; output is bounded and carries no secret, content, path, exception text or internal limit identifier.
- **SEC-M08-07:** recovery revalidates inside one `BEGIN IMMEDIATE` transaction, refuses active work (a held execution lock, an unexpired lease or a running gateway), never changes the UNKNOWN state or its conservative accounting, succeeds at most once under concurrency, is captured by the audit outbox when audit is active, and changes nothing on refusal.
- **SEC-M08-08:** open-only access to an existing audit database applies the gateway's directory rule; a shared (group-accessible) directory is refused even for read-only commands.
