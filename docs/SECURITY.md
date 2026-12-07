# Security model

Per-milestone sections below describe the implemented controls (M01–M08) and the M09.1 audit. Owner-reported live evidence covers only the scoped v0.1.0 matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md); all other provider and agent paths are verified offline only, and deferred capabilities stay disabled or unadvertised. Do not expose the service to untrusted networks without appropriate external controls.

## Supported deployment model and limitations (v0.1.0)

This summary takes precedence over older per-milestone wording.

**Supported deployment:**

- One gateway process on one machine you administer, with its SQLite databases on a **local filesystem**. Network filesystems, shared volumes between hosts and multiple gateway instances on one ledger are unsupported.
- The host, its administrators and every same-user process are trusted. Database, key and audit files must be owner-only, which the gateway creates and checks.
- Bind to loopback (the defaults and `compose.yaml` do). Any wider exposure needs your own TLS, network controls and rate limiting in front.
- **Shared-key trust domain:** every client presenting the gateway key has the same authority over quotas, recordings, cache entries and metrics. Clients of one instance are not isolated from each other.

**Cost controls are local and owner-attested:**

- Free-tier eligibility, pricing, billing protection, quota scopes and limits are evidence **you** enter. The guard checks that the evidence exists, matches the target and is unexpired; it cannot see your provider account.
- Provider-side billing is outside the gateway's control. There is **no absolute guarantee against provider charges**; configure each provider's own billing protection and keep payment methods off free-tier accounts.
- Local quota counters are not provider truth: other clients of the same account are invisible, and ambiguous outcomes stay charged as `UNKNOWN`.

**Known limitations:**

- **Local OpenSSL:** the container ships OpenSSL 3.5.10. Any other Python used to run the gateway must link OpenSSL 3.5.10, 4.0.4, 4.1.1 or later. The reviewed development environment (3.5.9) must be remediated before any further live use.
- **Clock rollback:** the ledger refuses operations while the wall clock is behind its last committed time (HTTP 503 `quota_persistence`). Never set the clock back to clear it ([OPERATIONS.md §5](OPERATIONS.md#5-reliability-notes-m084)).
- **Protected storage backups:** a backup is only as protected as the storage key, which must be kept separately. Restoring an older copy, or running two copies of one database, resets or forks its encryption counter and brings back entries deleted since ([M07.2 limits](#m072-protected-storage-threat-model)). With a different storage key, the database refuses to open; key rotation is not implemented.
- **Secure deletion:** deletion removes rows, not every physical copy. SQLite free pages, WAL files, filesystem journals, snapshots and backups may keep ciphertext. No secure-deletion guarantee is made.
- **Audit metadata:** the audit history holds sanitized events (states, reasons, amounts, token counts, times) without prompts or keys, but it is **not encrypted**: the timing and volume of use are readable by anyone who can read the file.
- **Physical storage failure** (disk full, I/O errors, power loss) is NOT_VERIFIED. The gateway refuses rather than pretends when it cannot write, but recovery after media corruption is not tested.
- **Ledger identity (deferred, M09.1-F15):** the ledger has no identity marker, so someone able to replace or edit it can roll back consumption. File permissions and the trusted-host model are the only protection.
- **Prompt injection:** the gateway is **not** a prompt-injection defence. Model output, including tool calls, is untrusted data; the gateway never executes tools.
- **Assurance:** no external penetration test, independent audit or certification has been performed. The M09.1 review was an internal audit with public scanners.

## Reporting a vulnerability

Please **do not** open a public issue, discussion or pull request for a suspected vulnerability.

The channel is **GitHub Private Vulnerability Reporting**: the **Report a vulnerability** button on the repository's [Security tab](https://github.com/Arnaudtav42/LLM-gateway/security). A report sent that way is visible only to the maintainer until an advisory is published. Include:

- the affected version or commit;
- the configuration, with secrets removed;
- steps to reproduce;
- the impact.

Never include real provider keys, gateway keys, storage keys or databases.

**Current status: enabled** (2026-12-07). If the **Report a vulnerability** button is ever unavailable, open a public issue that asks for a private contact. Put no vulnerability details in that issue.

There is no security e-mail address. This is a best-effort personal project: there is no guaranteed response time and no bounty.

## Threats and controls

- **Credential exposure:** retain provider secrets server-side via secret references, restrict access, redact errors and logs, avoid real identifiers and never commit keys. Do not use former employer resources or credentials.
- **Accidental billing:** allow only explicitly authorized providers/accounts with verified eligibility and current pricing. Reject unknown, expired, ambiguous or paid configurations and never enable paid fallback automatically. Names alone do not prove free eligibility. A local estimate cannot guarantee no provider charge: appropriate provider-side billing controls and verified account eligibility are required.
- **Quota races:** reserve every applicable provider-defined quota atomically before an attempt, reconcile after it, and treat unknown consumption conservatively. Never bypass provider limits or assume keys, accounts or projects have independent limits.
- **Cross-account access:** authenticate clients and authorize each provider/account/project/credential combination, including every fallback. Do not automate account creation or evade provider policies.
- **Untrusted upstreams:** validate and normalize provider responses, bound resource consumption and sanitize errors. Do not blindly trust tool calls or execute them automatically.
- **Sensitive data:** prompts and responses in caches and recordings may contain secrets or personal data. Recording must be opt-in, storage access restricted, retention defined, and payload logging disabled by default. Exclude local recordings from Git and Docker build contexts.
- **Logging:** do not log raw keys or sensitive payloads by default; sanitize metadata and exception paths.

Live inference is disabled by default, and never runs in automated CI. The eventual guard must fail closed on every attempt, including fallback. Provider policies change; owners must revalidate them. Scope of upstream billing controls, correct provider metadata, local host security, and trusted administrators are assumptions; they cannot be guaranteed by this scaffold.

## M01 limitations and dependency risk

The guard requires separate explicit target and model authorization, owner-recorded account eligibility and billing protection, an evidence reference, a Groq documentation URL, and fresh timezone-aware verification dates (maximum 30 days). These are assertions by the operator; a flag or evidence reference does not independently prove billing protection or guarantee no charges. Verify provider-side account controls and free eligibility before every live activation. No quota counters or concurrency control exist.

The adapter pins LiteLLM 1.111.1 and disables callbacks, telemetry, retries, redirects and environment HTTP proxies for provider traffic, using a fixed Groq endpoint and a single-attempt transport. It disables remote pricing-map loading and `.env` discovery in LiteLLM. Tests simulate network failures and confirm one transport request. LiteLLM has had serious supply-chain incidents: [PyPI's March 2026 incident report](https://blog.pypi.org/posts/2026-04-02-incident-report-litellm-telnyx-supply-chain-attack/) and [LiteLLM's October 2026 incident report](https://docs.litellm.ai/blog/security-incident-oct-21-2026). The selected release is outside the named compromised releases and PyPI publishes provenance, but pinning and provenance do not establish that it is safe. Review advisories, artifacts and lockfile before upgrades or production use.

See the [2026-12-01 dependency review](DEPENDENCY_SECURITY_REVIEW.md) for the OSV scan, patched Debian packages and remaining container findings.

## Owner-attested local evidence (M01-V.1)

`ZEROCOST_VERIFICATION_SOURCE=owner_attested` records an owner claim, not independent provider verification. The existing guard checks remain and the owner path additionally requires explicit Free-plan/no-payment/no-charge attestations, local-development authorization, evidence tied to the configured account alias, credential alias and exact provider model, a maximum 24-hour evidence interval, and a direct loopback request handled through the dedicated `local_server` launcher. The launcher binds to `127.0.0.1`, disables proxy-header rewriting and requires the reviewed Python/OpenSSL branch. It rejects forwarded-client headers. The normal application entry point cannot activate this path. Do not place the launcher behind a reverse proxy; a proxy that removes forwarding headers cannot be reliably distinguished from a local client. The host and other same-user processes are trusted, and no policy can prove that a provider will never charge.

The owner confirmed the account and model cannot incur charges, including after the free limits, but the project has not inspected provider account settings. Reconfirm after changes or expiry. See the [validation report](milestones/M01_VALIDATION_REPORT.md) and [dependency review](DEPENDENCY_SECURITY_REVIEW.md).

## M02 registry security

The registry stores environment-variable references only. Referential checks reject mismatched provider, account, project, model and evidence; execution checks each explicit target. Never store secrets in YAML. Local registry files are ignored by Git but are still sensitive operational metadata. Model list checks eligibility and environment references without making provider calls. Gemini/OpenRouter HTTP clients disable redirects, environment proxies and transport retries and use fixed official endpoints. OpenRouter requests constrain a single approved upstream, disable fallback, impose a zero price ceiling and require account-specific BYOK-disabled evidence. These are local controls and assertions, not a guarantee of upstream enforcement. No live Gemini or OpenRouter test has been performed. Provider-side billing controls and current account/model eligibility remain essential. Free-tier Gemini data handling and OpenRouter upstream data retention can differ from paid offerings; review provider terms before sending content. See [setup](M02_CONFIGURATION.md) and [dependency review](DEPENDENCY_SECURITY_REVIEW.md) for prior residual risks. The M01 compatibility guard remains active for the legacy environment configuration; it is not bypassed by registry support.

## M03 quota accounting

The shared quota manager fails closed on missing limits, unverified scope completeness, persistence errors and clock regressions. SQLite transactions protect multiple local connections; POSIX locks distinguish live local workers from orphaned dispatches. Unknown provider consumption and uncertain concurrent slots are not released on lease expiry. Local counters cannot see other clients, prove provider policy or prevent billing; the operator must verify all actual shared scopes and provider-side controls, use a trusted single host and persistent local storage, and avoid deleting or rolling back accounting data. The token estimator is approximate, not a guaranteed upper bound. See [M03 quotas](M03_QUOTAS.md).

## M04 routing security

Virtual aliases contain explicit targets only. Mandatory guard, capability and quota checks precede scoring; selected targets obtain unique atomic reservations and are checked again before dispatch. Provider 429 fallback requires an explicitly enabled pair asserted independent by the operator as well as different providers/accounts and disjoint local scope IDs. The local checks cannot independently prove provider-side or aggregator-upstream independence. Ambiguous timeouts, 5xx, authentication failures, malformed responses, cancellation and reconciliation failures do not trigger a second call. The routing CLI is read-only and does not resolve credentials. See [routing setup](M04_ROUTING.md).

## M05 security boundary

The common authorization evaluator and bound-dispatch boundary now cover both legacy and registry paths. M05 requires an explicit evidence source, legacy pricing confirmation and context size, and zero OpenRouter per-request pricing; old configurations without them fail closed. Schema v3 binds reservation identity and pins quota policies. The [M05 security guide](M05_SECURITY.md) contains the execution-path and requirement/test matrices, provider sources, upgrade precautions and manual UNKNOWN-slot recovery procedure. These local controls cannot independently verify provider billing, account evidence or actual quotas.

## M06 agent inputs and streams

Tool names, schemas, arguments and results are untrusted data and are never executed by the gateway. Inputs have finite bounds; external schema references and selected complex schema features are rejected (H02 admits only nullable `anyOf` and acyclic local `$defs` references in structured-output schemas, inlined within the existing size and depth limits). Client applications must validate and authorize tool execution. Streams use the common bound dispatch and a finite deadline, with no switch after output; cancellation, malformed events and disconnects retain conservative UNKNOWN accounting. See [agent limitations](M06_AGENT_COMPATIBILITY.md). Tool contents, prompts and credentials are excluded from gateway operational logs. Optional LangChain examples disable tracing, but deployments must independently review external telemetry settings.

Gemini native continuation keeps sensitive assistant parts, which may contain thought signatures, only in bounded process memory for 600 seconds by default; an operator may configure up to 1800 seconds and 256 entries (H02), which keeps this sensitive state in memory longer. Entries are bound to one configured target, gateway Bearer principal and complete conversation prefix; state is checked before dispatch and disappears on restart. A single shared Bearer key identifies a single principal, not separate people. No provider credential or raw user-message history is stored, but process memory and debugging access must be protected. Identical semantic tool arguments may be serialized differently by client frameworks; their parsed values are bound while original signed provider parts are replayed unchanged. See [ADR 010](decisions/010-gemini-continuation.md).

## M06-V shared gateway key trust boundary

The gateway has one Bearer key; every client using it is one principal. Gemini continuation entries are additionally bound to the exact target and the complete canonical conversation, and gateway-issued `gmc_` tool-call IDs are random, so a client cannot retrieve another conversation's metadata without already holding that full transcript (tested with concurrent clients sharing a key). This is not authentication between clients. A client that obtains another client's transcript can continue it; Gemini then receives the original hidden parts, which are never returned to clients. Text-only turns carry no random ID, so identical transcripts from different clients share an entry, and if their hidden parts differ the later save is rejected after the provider call and local reconciliation. Store capacity and quotas are shared, so one client can exhaust them for others; denial then occurs before any provider call. Treat all clients of one gateway as a single trust domain. Per-application authentication and multi-tenant isolation are deferred beyond v0.1.0 (owner decision, 2026-12-03). See the [M06-V report](milestones/M06_VALIDATION_REPORT.md#7-continuation-isolation-findings).

## M07.1 execution modes and offline mock

The execution mode is trusted operator configuration; requests cannot choose it. MOCK, the default, is fully synthetic. It never builds a provider adapter or HTTP client, never resolves a credential, and never opens the quota database. It records no cooldown or routing statistic and depends on no evidence freshness.

Gateway authentication, the body size limit, request validation and the shared request limits still apply. Live aliases are refused with `dispatch_denied`, and unknown aliases with 404. (M07.1 refused REPLAY and RECORD with 501; M07.3 implements them, see below.)

Offline modes refuse, at startup, any configuration that would otherwise suggest live behaviour: live inference enabled, paid fallback enabled, or a registry or quota policy file. `require_live_dispatch` guards each live entry point independently of the evidence guard.

Mock responses never echo prompts or tool results; they carry `X-ZeroCost-Synthetic: mock` and `system_fingerprint: zerocost-mock-v1`. They report `usage: null`, so they cannot be mistaken for provider consumption.

The alias prefix `mock-` (any case) is reserved for synthetic scenarios. Live registries and the legacy alias may not use it; the configuration is refused with a sanitized error and never renamed. A reserved alias never reaches a live provider, because the request path and every dispatch boundary refuse it.

Tests detect network access in two ways: the suite blocks sockets, and a fresh-interpreter test uses an audit hook. The Docker validation runs the default MOCK image with `--network none`. M07.1 stores no prompt or response; recording, replay and cache storage controls come later (see [ARCHITECTURE](ARCHITECTURE.md#m071-execution-modes-and-deterministic-mock)).

## M07.2 protected storage threat model

M07.2 adds storage primitives only. Nothing records, replays or caches requests, and the subsystem is disabled by default. Design: [ARCHITECTURE](ARCHITECTURE.md#m072-protected-storage-foundation).

| Threat | Control |
| --- | --- |
| Theft of the SQLite database alone | Payloads are AES-256-GCM encrypted under a key that is never stored in the database. Principals and fingerprints are keyed HMACs, so a stolen database cannot be used to test guessed prompts or gateway keys without the master key. |
| Accidental plaintext disclosure | No plaintext column or staging table, and no storage logging. Tests scan the database, WAL and SHM for synthetic markers. |
| Cross-principal retrieval | Every operation is filtered by the principal digest. Another principal's entry is reported exactly like a missing one. |
| Tampering and ciphertext substitution | All security-relevant row fields are associated data. Changed bytes, tags, metadata or swapped ciphertext fail authentication. |
| Cache-key manipulation | Fingerprints are keyed, principal-bound, category-separated and version-tagged, and accept only bounded byte input. |
| Unbounded growth | Entry size limit, transactional global logical budget, TTL and retention, cleanup. |
| Malformed or oversized content | Strict versioned envelope and typed payload. Size is checked before encryption, and decoded payloads are revalidated. |
| Wrong or missing key | Startup fails closed when storage is enabled. The database is bound to its master key by an HMAC verifier: another key is refused before any read, write or cleanup, and nothing is erased, overwritten or re-keyed. |
| Database substitution | Every transaction re-checks the binding and the random database identifier; a file replaced while the store is open is refused. |
| Nonce reuse | Each database has its own AES-256-GCM key. A persistent counter, reserved before every encryption, caps each key at 2³¹ encryptions. Nonce uniqueness is probabilistic (random nonces), not guaranteed. |
| Unsafe filesystem paths | Canonical absolute paths, no symlinks, owner-only files, sidecar checks, trusted-ancestor checks, quota-path collision refusal, foreign-database refusal. |
| Concurrency | `BEGIN IMMEDIATE` transactions with bounded waits. Tests use concurrent writers against a small budget and check the encryption counter. |

**Known limitations (no stronger claims are made):**

- A compromised running gateway, or anyone able to read its memory or environment, can obtain the key and plaintext. Python cannot guarantee that keys are erased from memory.
- Anyone who obtains the master key can decrypt every entry sealed under it, together with the database.
- Encryption does not replace authorization. All clients sharing the single gateway key are one principal, and the store does not separate applications that share that key.
- Deleting entries, `cleanup()` and `VACUUM` do not guarantee secure erasure from SSDs, filesystem snapshots, backups or freed SQLite pages.
- Visible metadata can leak limited information: aliases, categories, timestamps, sizes, row counts, key identifiers and access patterns.
- Authenticated encryption does not stop rollback to an older copy of the database, or the deletion of rows by someone with write access to the file.
- Permission checks reduce accidental exposure. They assume a trusted operating-system account and trusted parent directories, and they are not race-free (check, then open). They cannot stop root or other processes running as the same user, and non-POSIX platforms are refused.
- The encryption counter lives in the database. A restored backup or a second copy of the same database file resets or forks it; see [ARCHITECTURE](ARCHITECTURE.md#encryption-lifetime-and-random-nonces).
- Changing the gateway key gives clients a new principal with no access to the old entries. Changing the storage key makes the database refuse to open until the original key is restored. Key rotation is not implemented.
- The `size` column is not authenticated. Since M09.1 the logical budget is derived from the stored blob lengths, so altering `size` no longer distorts it; someone with write access can still delete or add rows, lower the encryption counter, or fill the disk (trusted-host assumption). Expiry trusts the system clock.
- The `cryptography` wheels bundle their own OpenSSL (4.1.1 in the locked 51.0.1 wheels), separate from the reviewed system OpenSSL 3.5.9. See [DEPENDENCY_SECURITY_REVIEW](DEPENDENCY_SECURITY_REVIEW.md).

## M07.3 record and replay threat model

RECORD persists eligible live completions; REPLAY serves them offline. Design and contracts: [ARCHITECTURE](ARCHITECTURE.md#m073-secure-record-and-offline-replay). The M07.2 storage controls and their retained limitations apply unchanged.

| Threat | Control |
| --- | --- |
| Recording without authorization | Disabled by default. RECORD needs `ZEROCOST_RECORDING_CONSENT=true`, live authorization and protected storage, all checked at startup. No request can grant consent or select a mode. LIVE never records. |
| Recording sensitive or unsafe content | Narrow scope: non-streaming text or validated JSON, no tools or tool history, complete (`stop`), `COMMITTED` accounting. Only text and finish reason are stored; no prompts, raw requests or responses, usage, provider metadata, tool calls or Gemini signatures. |
| Prompt disclosure from the store | Request identity is a keyed HMAC of a canonical document; neither the document nor the prompt is persisted. Tests scan the database, WAL and SHM for prompt, answer, key and canonical bytes. |
| Cross-principal replay | Principal derived after authentication from the bearer only; every lookup is principal-filtered. Another principal's recording returns the same 404 body and headers as a missing one. Discovery lists only configured aliases. |
| Replay silently going live | REPLAY builds no provider, registry or quota manager, resolves no credential, and the live boundary refuses it. Misses and errors never fall back. Tests make every live constructor and lookup raise during replay. |
| Stored alias used as authorization | Requested and stored response aliases must both be in `ZEROCOST_REPLAY_ALIASES`; the stored alias is authenticated metadata, never authorization. |
| Tampered or substituted recording | AES-256-GCM with authenticated metadata, key binding and per-transaction substitution checks (M07.2); the response contract is re-validated on replay. Failures return 500 `recording_integrity` without content. |
| Double spending | Duplicates, an in-flight duplicate in the same process, unsupported requests, a full budget and storage failures are refused before reservation. A storage failure after completion never re-dispatches. |
| Misreported consumption | Replay reports `usage: null` and is marked `X-ZeroCost-Synthetic: replay`; RECORD responses keep their real usage and are not marked synthetic. |

**Known limitations (no stronger claims are made):**

- Recorded completion text is sensitive. Encryption protects it at rest against theft of the database alone, not against a compromised gateway, the storage key holder or the operator. No redaction is applied or claimed.
- No atomicity between the quota database and the protected store: a crash after a provider completion leaves correct accounting without a recording.
- Across separate gateway processes, two identical RECORD requests can both dispatch; one recording is kept and both executions are accounted.
- The identity binds the requested alias, not the registry target: re-pointing an alias does not invalidate its recordings until they expire.
- Replacing an unexpired recording: delete that single entry with the M07.4 storage CLI (`delete --category recording --entry-id …`) or wait for expiry. Deleting the whole protected database is not recommended.
- All clients sharing the gateway key are one principal. Rotating the gateway key makes earlier recordings unreachable (not deleted).

## M07.4 exact cache and storage administration threat model

The opt-in LIVE exact cache reuses earlier eligible completions; the local storage CLI administers protected entries. Design and contracts: [ARCHITECTURE](ARCHITECTURE.md#m074-exact-cache-live-opt-in) and [administration](ARCHITECTURE.md#protected-storage-administration-m074). The M07.2 and M07.3 controls and limitations apply unchanged.

| Threat | Control |
| --- | --- |
| Cache enabled by accident or by a client | Disabled by default; needs `ZEROCOST_CACHE_ENABLED` and `ZEROCOST_CACHE_CONSENT`, LIVE mode, live inference, protected storage and no paid fallback, all checked at startup. MOCK, REPLAY and RECORD refuse cache settings. No request field or header affects it. |
| Serving a completion the caller may no longer use | Before every lookup: live dispatch guard, target and model authorization, zero-cost and billing policy, pricing and evidence validity and expiry, capability and request limits, verified quota scopes and enabled limits. On failure there is no lookup; the normal LIVE path returns its usual error. |
| Serving a response from another target or configuration | The keyed identity covers the requested and selected aliases and the effective target identity (bound-dispatch fingerprint, adapter, provider request controls). The stored alias must equal the authorized candidate. Unclassified registry, request or message fields fail closed (503 `cache_unavailable`). |
| Cross-principal disclosure | Principal derived after authentication; lookups are principal-filtered; another principal's entry is an ordinary miss. CLI listing, deletion and purge are restricted to the configured principal. |
| Hidden dispatch after a cache failure | Integrity, key, substitution and alias failures return 500 `cache_integrity`; storage failures before dispatch return 503 `cache_unavailable`; neither dispatches. Only "not found" and "expired" go live. |
| Double spending or misreported consumption | A hit makes no reservation, credential lookup, provider call, retry, cooldown or statistics change, and reports `usage: null`. Concurrent misses each dispatch and are each accounted (documented). A write failure after completion returns the live response and never retries. |
| Quota or cooldown bypass | A hit reuses an already accounted completion and does not dispatch; exhausted quota and cooldowns still block every new dispatch. This is an intended, documented difference between reuse and dispatch eligibility. |
| Persisting sensitive or unsafe output | Same narrow scope as RECORD; only text and finish reason are stored; no prompt, usage, tool call, provider metadata or Gemini state. Native Gemini targets are never cached. |
| Destructive administration | Deletes rows only (never files); `delete` needs an explicit category and random entry id; `purge` is a dry run unless `--confirm` repeats the category; `cleanup` touches only expired entries. No secret in argv; the CLI never creates a store, needs the valid master key, and loads no provider, quota or network code. Errors are fixed codes. |

**Known limitations (no stronger claims are made):**

- **Stochastic reuse:** a hit returns one earlier sample; with non-zero temperature a fresh call could differ. There is no per-request opt-out in v0.1.0.
- **Quota semantics:** a hit is served while quota is exhausted or a cooldown is active. Provider-side quotas are not consumed by hits, but the local ledger does not count served hits either.
- Cached text is sensitive; encryption protects it at rest against theft of the database alone, not against a compromised gateway, the storage key holder or the operator.
- No atomicity between the quota database and the protected store; no single-flight; no distributed lock. Concurrent identical misses each dispatch.
- The store-wide `cleanup` affects expired entries of every principal; `stats` reports store-wide aggregates (counts, bytes), not per-principal ones.
- The CLI uses the operator's master key and gateway key from the environment: whoever runs it can administer that principal (and, holding the master key, could derive any principal). It is a local operator tool, not an authorization boundary against the operator.
- Deleting rows does not guarantee secure erasure (M07.2 limitation).

## M08.1 metrics privacy and trust boundary

Design: [ARCHITECTURE](ARCHITECTURE.md#m081-observability-and-metrics).

| Threat | Control |
| --- | --- |
| Disclosure through metrics | Only declared metric names and closed label sets; values are counts, gauges and bucketed durations. No prompt, completion, tool content, key, bearer, storage key, credential, Gemini signature, body, request or principal fingerprint, provider message, account or credential identifier, path, alias or request id is ever a label or value. Tests scan the exposition for prompts, answers, keys, aliases, accounts, paths and ids. |
| Label injection and cardinality attacks | Values outside the allowed set become `other`; error codes are limited to code-defined gateway codes. Requests with hostile aliases, bearers and headers do not grow the exposition (tested). Memory is bounded by the inventory. |
| Unauthenticated scraping | `GET /metrics` requires the gateway bearer (existing shared-key check). There is no new authentication system. |
| Metrics influencing decisions | Nothing reads metrics; quota, routing, retry, fallback and dispatch are unchanged. Instrumentation failures are isolated and counted, and never change responses or accounting. |
| Side effects of scraping | The endpoint reads memory only: no provider, credential, quota database or protected-store access, and no mutation (tested, including in MOCK, where no quota database is created). |
| External exfiltration | No exporter, push, network or disk I/O; the operator pulls metrics. |

**Known limitations:**

- **One trust domain:** every holder of the shared gateway key can read the metrics, which describe all clients' aggregate activity (volumes, error mix, provider families, cache, replay and recording outcomes, timing). There is no separate metrics credential in v0.1.0.
- **Process-local:** counters reset on restart and are per worker. They are not evidence of usage or cost.
- **Aggregates leak something:** aggregate timing and counts can reveal activity patterns to a key holder.
- **Existing logs (reviewed):** the per-request log line carries a request id, a configured alias, `groq` or null, a duration and a sanitized outcome code. The diagnostics lines carry sanitized reason codes, configuration identifiers and local reservation ids. No change was needed for M08.1. Request ids remain in local logs only and never become metric labels.

## M08.2 quota audit history: privacy, integrity and failure model

Design: [ARCHITECTURE](ARCHITECTURE.md#m082-durable-quota-audit-history).

| Threat | Control |
| --- | --- |
| Sensitive data in audit history | Events are built only from ledger states, enumerated reasons, random reservation ids, limit ids and integer amounts, plus provider-reported token counts. Never stored: prompts, completions, tool content, bodies, gateway bearers, provider credentials, storage keys, Gemini signatures, request or principal fingerprints, exception text, provider bodies, environment, configuration documents, target, account, credential, model or alias identifiers, paths. Tests scan the outbox, the audit database files and exports for canaries. |
| Audit affecting enforcement | Nothing reads audit history to calculate quota or authorize. The only effect on the request path is the admission check, which can only refuse a **new** reservation before dispatch (`audit_backpressure`); it never triggers a retry, a fallback, a quota reset or fabricated accounting. |
| Lost or silently dropped events | Events commit atomically with their ledger transaction; acknowledgment happens only after the audit database commits; no cleanup removes pending events; unexpired history is never deleted for space; a full outbox refuses new work instead of dropping events. |
| Duplicates and conflicting replays | Idempotent insertion on the random `event_id`; identical re-delivery is ignored; conflicting content is an integrity failure that overwrites nothing. |
| Unsafe or foreign audit files | Protected-storage filesystem rules (owner-only directory and files, no symlink, canonical `*.sqlite3`); collisions with the quota ledger and protected storage, foreign databases and newer schemas are refused; nothing is repaired or reset. |
| External transmission | None: local SQLite only; the CLI prints to the local terminal. |
| Mode confusion | Refused in MOCK and REPLAY; MOCK, REPLAY and cache hits create no ledger activity and therefore no audit event; synthetic tests use synthetic ledgers only. |

**Known limitations:**

- **Metadata stays sensitive:** audit history reveals activity volume and timing, limit names, amounts, reservation ids and outcome mix. Protect the file like the quota ledger. It is not encrypted; no second cryptographic subsystem was added.
- **No tamper evidence:** a local user with write access can alter, delete or fabricate history in either database. Backups, restores and concurrently used copies of a ledger can produce history that no longer matches the ledger (see ARCHITECTURE).
- **Coverage gaps by design:** transitions before activation, while deactivated, or made by code older than M08.2 (which refuses v5 ledgers once restarted, but a still-running older process could write without events) are not in the history. Stop every gateway process before activating auditing.
- **Deactivation:** refused while events are pending or reservations are RESERVED or DISPATCHED; with UNKNOWN reservations only with `--accept-uncovered-unknown`, recorded as an incomplete end. Reactivation is a new epoch marked as following a gap.
- **Disk exhaustion:** capacities count events, not bytes. A failing audit filesystem stops delivery without loss; a failing ledger filesystem stops quota operations (fail closed), and no reconciliation is guaranteed then.
- **Trigger clock:** the manual marker clear is timestamped with SQLite's wall clock, not the ledger's monotonic transaction clock.
- **Trusted host:** the same POSIX trust assumptions as the quota ledger and protected storage apply.

## M08.3 operator diagnostics and recovery

- **Read-only guarantee:** the doctor never creates or migrates a file, recovers, prunes, renews evidence, drains, cleans up or activates auditing, never decrypts protected entries, and never builds a provider, resolves a credential or opens a socket. Tests compare database bytes and file lists before and after, and check in a subprocess that no provider, HTTP or credential module is loaded.
- **Privacy:** output names checks, statuses, enumerated reasons, counts, amounts, metric names, public aliases and UTC times. It never contains a secret, key, prompt, completion, file path, exception message, internal limit identifier, account or fingerprint. Invalid settings are reported by name only. The JSON report is still operational metadata: share it deliberately.
- **Evidence honesty:** the doctor distinguishes local facts, owner-attested statements and recorded evidence. Provider-side quota, pricing and evidence validity are always NOT_VERIFIED, and quota figures are labelled as local accounting.
- **Recovery safety:** recovery needs an exact confirmation phrase, revalidates inside one `BEGIN IMMEDIATE` transaction, and refuses a held execution lock, an unexpired lease or a live dispatch. It never changes an UNKNOWN state, charge or window, so UNKNOWN accounting is never weakened. It is captured by the audit outbox when coverage is active and changes nothing when refused.
- **Tightening:** read-only audit commands now refuse a shared audit directory, as the gateway does.
- **Limitations:**
  - execution-lock checks only see processes on the same host and filesystem;
  - opening a WAL-mode ledger read-only can create the `-wal` and `-shm` sidecar files SQLite needs; database contents are never written;
  - the evidence guard uses the real wall clock; an injected `now` (tests and examples only; the CLI has no clock option) changes quota times, not evidence decisions;
  - the operator, not the gateway, attests that a provider request reached a terminal state before `release-slot`;
  - backups and restores can make the ledger under-count recent usage, rewind the storage counter or diverge from audit history (see OPERATIONS).

## M08.4 failure-path guarantees and limits

- **Fail closed under failure:**
  - a ledger that is locked beyond its bounded timeout, read-only, corrupt, of a future schema, or whose clock is behind refuses before any provider call;
  - a ledger that fails at reconciliation never releases or commits the attempt, and never retries it.
- **No silent zero:** lost responses, killed processes and lost reconciliations end UNKNOWN, with the admission estimate charged and the concurrent slot kept. Recovery can free only the slot, never the charge.
- **No retry, no fallback** from audit, metrics, storage or ledger failures. Tested with real process kills and real SQLite locks.
- **Sanitization:** synthetic sentinels in provider exceptions, ledger SQLite errors and audit destination failures never reach:
  - responses;
  - logs;
  - CLI output;
  - metrics;
  - the outbox, audit status or doctor report.

  Neither do keys, prompts, accounts, paths or request fingerprints.
- **Limits:**
  - rollback detection is relative to the last committed ledger time;
  - host clock steps cause brief fail-closed refusals;
  - locks are single-host;
  - physical disk failure (full, I/O error, power loss) is NOT_VERIFIED. If the ledger cannot write, reconciliation is not guaranteed, and the gateway refuses rather than pretend.

## M09.1 security audit: corrections and stated limits

Full findings, scanner evidence and the risk register: [M09.1 report](milestones/M09_1_VALIDATION_REPORT.md). Earlier sections of this document describe each milestone as it was delivered; where an older sentence (for example the M01 "No quota counters or concurrency control exist") conflicts with a later section, the later section applies.

- **Not a prompt-injection defence.** The gateway forwards prompts, tool definitions, tool results and model output; it does not detect, filter or neutralize prompt injection, jailbreaks or malicious instructions in any of them. Model output (text, tool calls, JSON) is untrusted data for the client. The gateway never executes tools; agents and applications must validate tool arguments and authorize side effects themselves.
- **Bounded upstream bodies (M09.1-F03, F18).** Non-streaming Groq, Gemini (OpenAI-compatible and native) and OpenRouter responses are read through `providers/bounded.py`, which:
  - sends `Accept-Encoding: identity`;
  - refuses any other `Content-Encoding` before reading, so nothing is decompressed;
  - refuses a declared `Content-Length` above 1 MiB;
  - stops reading once 1 MiB of raw bytes has been received, error statuses included.

  A refusal is a generic `provider_response` error (local reasons `response_too_large`, `unsupported_content_encoding`), accounted as UNKNOWN with no retry or fallback. Whether real providers honour `identity` on non-streaming calls is NOT_VERIFIED: one that compressed anyway would fail closed. The streaming adapter reads raw bytes and never decompresses.
- **Unsupported ledger schemas are refused before any change (M09.1-F01).** The quota ledger checks `user_version` before switching to WAL, so a future-schema file keeps its exact bytes, journal mode included. The `.init.lock` file next to it is still created.
- **Storage budget ignores `size` (M09.1-F02).** See the M07.2 limitation above.
- **Container.** `compose.yaml` now runs with a read-only root filesystem, a `/tmp` tmpfs, no capabilities and `no-new-privileges`, as `scripts/validate_docker.sh` already did. The Debian base image ships SUID tools (`mount`, `su`, `passwd`...) and has unfixed util-linux, SQLite and other advisories (per-advisory dispositions: M09.1 report §16). These restrictions keep the gateway user from gaining privileges through them. A deployment that does not use compose must apply the same flags. M09.1 pinned the base images by tag only. M09.2 pins them by digest and removes pip from the runtime image ([OPERATIONS.md §6](OPERATIONS.md#6-updating-container-base-images)).
- **Ledger identity and substitution (M09.1-F15, deferred).** The quota ledger has no file identity marker. Anyone able to replace or edit it can roll consumption back (an older copy), substitute another ledger or an empty file, or plant triggers that run with SQLite's default `trusted_schema`. Owner-only permissions and the trusted single-host model are the only protections. A new identity mechanism would need a format change and is deferred.
- **System OpenSSL.** The image pins Debian `3.5.10-1~deb13u1` (fixes the November 2026 OpenSSL advisories, including CVE-2026-35190, a TLS 1.3 key-share out-of-bounds read reachable before certificate verification). Any other Python used to run the gateway must link OpenSSL 3.5.10 (or 4.0.4 / 4.1.1) or later.
