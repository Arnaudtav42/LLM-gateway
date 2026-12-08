# Architecture

## v0.1.0 implemented component map (M09.2)

This diagram shows only what v0.1.0 implements, with the module that implements each box. The sections after it record the milestone history and part of the target design (for example Cloudflare and hot reload), which v0.1.0 does **not** implement.

```mermaid
flowchart TD
  Client["OpenAI-compatible client<br/>(SDK, LangChain, curl)"] --> API["HTTP API: bearer authentication, request limits<br/>main.py"]
  API --> Service["Completion orchestration<br/>core/service.py"]
  Service -->|"MOCK (default)"| Mock["Deterministic synthetic engine<br/>core/mock.py"]
  Service -->|REPLAY| Replay["Offline replay of recordings<br/>core/recording.py"]
  Service -->|"LIVE / RECORD"| Cache{"Exact cache<br/>(LIVE only, opt-in)<br/>core/cache.py"}
  Cache -->|"hit, re-authorized"| Service
  Cache -->|miss or disabled| Routing["Physical alias or virtual-model routing<br/>routing/"]
  Routing --> Guard["Zero-cost guard and dispatch authorization<br/>security/"]
  Guard --> Ledger[("Quota ledger: bound reservations<br/>quotas/ (SQLite, authoritative)")]
  Ledger --> Adapter["Provider adapter: LiteLLM or httpx<br/>providers/"]
  Adapter --> Bounded["Bounded transport: identity encoding, 1 MiB cap<br/>providers/bounded.py"]
  Bounded --> Remote["Authorized free-tier API<br/>(Groq, Gemini, OpenRouter)"]
  Adapter -->|"usage reconciliation"| Ledger
  Credentials["Credential references<br/>credentials/, security/credentials.py"] --> Adapter
  Replay --> Store[("Protected store: encrypted, principal-bound<br/>storage/ (SQLite)")]
  Cache --> Store
  Service -->|"RECORD: eligible results"| Store
  Ledger -. "same transaction outbox" .-> Audit[("Quota audit history<br/>audit/ (opt-in, observational)")]
  Service -. "fixed-label counters" .-> Metrics["Process-local metrics<br/>observability/ (observational)"]
```

Reading the diagram:

- **Authoritative state:** the quota ledger is the only accounting authority. Every provider attempt holds a reservation bound to its dispatch, which is reconciled afterwards; an ambiguous outcome stays charged as `UNKNOWN`.
- **Observational state:** metrics and the audit history never decide anything. A metrics or audit failure never causes a retry, a fallback or an accounting change. An audit backlog refuses only *new* reservations (`audit_backpressure`).
- **Offline modes:** MOCK and REPLAY never reach the guard, the ledger, the adapters or the network. MOCK is the default.
- **Tools:** the gateway never executes tools. Tool calls are returned to the client, which runs them locally.
- **Operator CLIs:** `doctor`, `quotas.admin`, `storage.admin` and `audit.admin` work directly on the local databases. They are not part of the request path.
- **Not in v0.1.0:** Cloudflare, hot reload, external telemetry and paid fallback.

## Current implementation and target

The modular monolith implements authenticated completions, a provider registry, scoped SQLite quota accounting, bounded routing and per-attempt security enforcement. M06 adds offline-verified agent paths for explicitly configured compatible Groq and OpenRouter models and text streaming for all three adapters. Owner-reported live evidence (M06-V, 2026-12-04) covers only the scoped v0.1.0 matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md); other paths, including Gemini and OpenRouter streaming and OpenRouter tools, remain live-unverified or deferred. M07.1 implements execution-mode selection and the deterministic offline MOCK engine (see [M07.1 execution modes](#m071-execution-modes-and-deterministic-mock)); M07.2 the protected storage; M07.3 RECORD and offline REPLAY (see [M07.3](#m073-secure-record-and-offline-replay)). Cloudflare and the exact cache remain planned. Model eligibility, pricing, availability and account limits require current verification before live use. The diagrams and domain descriptions below include target design; milestone updates distinguish implemented behavior.

```mermaid
flowchart LR
  Client --> API[HTTP API]
  API --> App[Application orchestration]
  App --> Domain[Domain models and policies]
  App --> Execution[Execution modes and exact cache]
  App --> Routing[Routing and capability selection]
  Routing --> Security[Authorization and Zero Cost Guard]
  Routing --> Quotas[Multi-scope quotas]
  Execution --> Adapters[Provider adapters]
  Adapters --> Remote[Authorized remote APIs]
  Adapters --> Credentials[Credential references]
  Quotas --> Storage[SQLite persistence]
  Execution --> Storage
  App --> Observability[Sanitized observability]
```

HTTP maps public requests/responses and authentication; orchestration controls the lifecycle; domain owns framework-independent concepts and policy rules. Providers normalize external APIs via adapters; credentials resolve authorized secret references; quotas manage scoped limits and reservations; routing filters and ranks; security enforces authorization and cost; execution handles live, record, replay and mock; cache handles exact matches; storage persists state; observability records sanitized metrics. Dependencies point inward toward domain and application-defined interfaces; domain imports neither FastAPI nor provider SDKs. Infrastructure implements interfaces and is injected at the composition boundary. External I/O will be asynchronous.

## Target request lifecycle

```mermaid
flowchart TD
  A[1 Authenticate client] --> B[2 Validate and normalize]
  B --> C[3 Identify execution mode]
  C --> D[4 Check cache or replay eligibility]
  D -->|eligible hit| R[16 Return compatible response]
  D -->|missing replay| E[Explicit error]
  D -->|continue| F[5 Extract capabilities]
  F --> G[6 Estimate tokens and compute]
  G --> H[7 Identify authorized candidates]
  H --> I[8 Filter incompatible or unsafe]
  I --> J[9 Rank eligible targets]
  J --> K[10 Atomically reserve all quotas]
  K --> L[11 Apply Zero Cost Guard]
  L --> M[12 Execute provider request]
  M --> N[13 Normalize response]
  N --> O[14 Reconcile actual consumption]
  O --> P[15 Record sanitized metrics]
  P --> R
  M -->|eligible failure before streaming| H
```

Each fallback attempt repeats authorization, quota reservation and Zero Cost Guard checks. Do not retry or switch provider after any streaming response has been partially delivered. MOCK returns deterministic synthetic data and REPLAY returns an existing recording, both with no external network; missing recordings are explicit errors and neither falls back to LIVE. RECORD invokes an authorized live request and stores a response only by explicit opt-in. LIVE invokes an authorized external request. Cache/replay hits must still respect authentication, authorization, privacy, and request matching. M07.1 implements MOCK; M07.3 implements RECORD and REPLAY (exact, principal-bound recordings only); the exact cache (M07.4) is unimplemented.

Exhausted quota or unsupported capability returns an explicit error if no eligible target remains. Invalid credentials are excluded and surfaced safely; provider rate limits may trigger another authorized eligible target only after respecting limits. Timeouts and unknown request consumption must be accounted for conservatively, with reservations reconciled according to evidence rather than assuming no usage. Missing replay is an error. Unknown or expired pricing, unverified billing or authorization fails closed. Untrusted provider errors are sanitized; expose stable OpenAI-compatible error shapes where practical, avoid leaking credentials and internal details, and distinguish retryable failures from policy denial. No retry after partial streaming delivery.

## Domain and relationships

```mermaid
erDiagram
  PROVIDER ||--o{ ACCOUNT : has
  PROVIDER ||--o{ MODEL : offers
  ACCOUNT ||--o{ PROJECT : contains
  PROVIDER ||--o{ CREDENTIAL : issues
  ACCOUNT ||--o{ CREDENTIAL : owns
  PROJECT o|--o{ CREDENTIAL : scopes
  QUOTA_SCOPE ||--o{ QUOTA_LIMIT : contains
  ROUTING_TARGET }o--o{ QUOTA_SCOPE : subject_to
  QUOTA_RESERVATION }o--o{ QUOTA_LIMIT : reserves
  ROUTING_TARGET }o--|| PROVIDER : selects
  ROUTING_TARGET }o--|| ACCOUNT : selects
  ROUTING_TARGET }o--o| PROJECT : selects
  ROUTING_TARGET }o--|| CREDENTIAL : selects
  ROUTING_TARGET }o--|| MODEL : selects
```

- **Provider:** id, name, adapter_type, enabled, free_access_policy; an external inference service.
- **Account:** id, provider_id, organization_reference, enabled, billing_policy, usage_policy; an authorized external account or organization.
- **Project:** id, account_id, external_reference, enabled; optional provider-side project.
- **Credential:** id, provider_id, account_id, optional project_id, secret_reference, enabled. Database records refer to secrets, never plaintext API keys. Resolve only in server-side authorized context; multiple credentials can belong to one account/project.
- **Model:** id, provider_id, external_model_id, capabilities, context_window, pricing_metadata, pricing_verified_at, enabled. Pricing and eligibility must be current and independently verified.
- **QuotaScope:** actual provider-defined boundary: provider, organization, account, project, credential, model or shared model group. Multiple credentials can share one scope and each target can be subject to multiple overlapping scopes. Do not infer independence from different keys, email addresses or projects.
- **QuotaLimit:** id, scope_id, metric, capacity, window_type, window_duration, reset_policy. Future metrics include requests/minute and /day, tokens/minute and /day, concurrent requests and provider-specific compute units.
- **QuotaReservation:** id, request_id, applicable_limits, reserved_amounts, status, created_at, expires_at. All applicable limits must be reserved atomically before an external call; reconcile actual usage, handle expiry and ambiguous outcomes conservatively.
- **RoutingTarget:** provider_id, model_id, account_id, optional project_id, credential_id and quota_scope_ids. Eligibility derives from explicit authorization, capabilities, current policy and all applicable quotas.

Multiple authorized accounts and organizations are supported in the target design; neither account creation nor bypassing provider controls is permitted. Scope links and actual reset semantics must come from verified provider policies; independently configured scopes are valid only when provider-authorized and verified. Schema and persistence are deliberately deferred.

## Trade-offs

A modular monolith and future SQLite persistence minimize operational overhead but limit horizontal scaling and require careful transaction/locking design for quota correctness. LiteLLM is an adapter implementation aid, not a domain dependency or proof of provider compatibility. Provider data and billing behavior can change; fail-closed checks may reduce availability. Local estimates cannot guarantee zero charges; provider-side billing controls and verified account eligibility are necessary. Exact caching and recordings raise privacy, retention and authorization questions; conservative defaults are essential.

## M01 implemented request path

`/v1/*` checks a separate bearer secret, validates a bounded text-only request, resolves the one configured alias and target, checks the independent fail-closed guard, resolves the environment-backed credential reference and calls the injected provider once. The Groq LiteLLM adapter uses the fixed official endpoint and an HTTP transport that rejects a second request, redirects and environment proxies. It normalizes the original response, preserving absent usage as null, and sanitizes errors. LiteLLM itself has a connection retry path, so disabling retry parameters alone is insufficient. Offline transport tests exercise connection failure, timeout, 401, 429 and 503. The public alias is the only identifier returned to clients. The fake provider is injected in tests only; it is not an execution mode.

The verification status, expiry, provider documentation and owner-held evidence reference are configuration assertions, not independent proof of billing protection. Quota accounting and authorization beyond one static target are not implemented. LiteLLM 1.111.1 expects an optional `service_tier` response field; the adapter supplies null to the library when absent while retaining original provider data for the public result and usage.

## M02 implementation update

The optional startup YAML registry contains frozen provider, account, project, credential-reference, model, quota-scope, target, evidence and policy objects. References and duplicate IDs/aliases are checked before serving. Each public alias names exactly one target. Completion checks that target's enabled/authorized components, live policy, free eligibility, billing evidence, expiry and token bounds before late secret resolution and a single provider call. Multiple scopes and credentials can overlap; there is no quota enforcement or selection. The existing M01 environment configuration remains a separate compatibility configuration and guard branch in the same completion service; it is not automatically converted to registry objects. This deliberate compatibility trade-off requires both guard paths to remain tested.

Groq retains the LiteLLM single-attempt handler, with a transport-free preflight of the exact outbound request before durable dispatch (H04.1). Gemini Developer API and OpenRouter use direct HTTPX adapters behind the same provider interface: explicit credentials and fixed official endpoints avoid implicit SDK discovery, provider routing and hidden retries. OpenRouter constrains a single explicit upstream, disables fallback, sets a zero price ceiling and requires target-specific evidence that BYOK is disabled. User-facing requests cannot supply any adapter parameters. All provider credentials remain server side; no external endpoint is client-controlled. See [configuration](M02_CONFIGURATION.md).

## M03 quota execution path

Both the registry and legacy configuration branches feed the same SQLite quota manager after their existing zero-cost guard. It resolves scopes, reserves every limit atomically, resolves the selected secret, repeats authorization, records dispatch, invokes one provider, and reconciles without holding a database transaction during network I/O. SQLite WAL, immediate transactions and per-reservation local POSIX locks coordinate connections and recovery. Reservations spanning windows remain conservative; orphaned dispatched work becomes UNKNOWN. Uncertain concurrent slots are retained until reliable reconciliation. The policy's scope completeness and local token estimator are operator assertions, not provider-side truth. See [quota design and operator setup](M03_QUOTAS.md) and [ADR 007](decisions/007-quota-transactions.md).

## M04 deterministic routing

Registry virtual aliases name explicit target IDs and a bounded routing profile. A planner applies the existing Zero Cost Guard, supported capabilities and approximate context bounds, then inspects M03 local quota snapshots before scoring; a score never overrides a mandatory check. The completion service obtains a fresh M03 reservation and repeats authorization for each selected target. A cooldown check and durable dispatch occur in one SQLite transaction. One normalized upstream 429 can lead to another attempt only when an explicitly enabled profile names the owner-verified independent pair and provider, account and configured scope checks agree. Ambiguous failures and persistence failures never trigger fallback. Physical aliases remain exact. Virtual responses name the selected physical public alias. The local read-only inspection command uses cold process-local statistics. See [routing setup](M04_ROUTING.md) and [ADR 008](decisions/008-deterministic-routing.md).

## M05 common dispatch security

Legacy and registry configuration adapters normalize evidence into one fail-closed authorization evaluator. The shared completion boundary validates the exact target, adapter, supported request capabilities and pricing; creates a unique request/attempt/target/scopes/demand-bound reservation; and verifies its binding in the same SQLite transaction as cooldown checks and the one-time dispatch transition. It repeats policy checks after lock waits. Fallback re-enters the same boundary. Schema v3 preserves historical usage and pins full quota-policy revisions. Trusted programmatic injection is not exposed as a client request. See the [execution-path audit and upgrade guide](M05_SECURITY.md) and [ADR 009](decisions/009-bound-dispatch.md).

## M06 agent and stream path

Bounded function definitions and tool histories remain data; the client executes tools. The registry must explicitly assert both upstream and gateway model capabilities. Virtual tool histories are rejected; clients pin later turns to the returned physical alias. The approximate estimator includes full message, tool and output-schema representations. JSON responses are validated after quota reconciliation. A bounded SSE bridge dispatches one upstream request through the same quota and authorization boundary and keeps the reservation until completion or conservative UNKNOWN handling. Stream tool fragments are validated and forwarded without execution. Streaming Groq uses a direct single-attempt HTTPX transport to make lifecycle control explicit; non-streaming Groq keeps its LiteLLM adapter. See [agent compatibility](M06_AGENT_COMPATIBILITY.md).

## M06.1 Gemini native continuation

An explicitly configured Gemini signature policy selects the fixed native `generateContent` adapter for non-streaming requests. A bounded in-memory store retains original ordered assistant parts and binds them by HMAC to the authenticated principal, exact target and conversation prefix. Subsequent tool results are mapped back to the original function calls in native order. Metadata and native-body demand are checked through the existing authorization, reservation and dispatch path. Missing or expired state fails closed; no signature is fabricated. This is a per-process continuation aid, not a general session API. See [ADR 010](decisions/010-gemini-continuation.md).

## M07.1 execution modes and deterministic mock

`ZEROCOST_EXECUTION_MODE` is trusted operator configuration (`security/modes.py`). No header, body field, tool argument, prompt or alias can select or change it: unknown body fields fail validation, and mode headers are ignored.

| Mode | Implemented behaviour (M07.1) | Never |
| --- | --- | --- |
| `mock` (default) | Deterministic synthetic responses for the fixed scenario aliases. `/v1/models` lists only those aliases. A configured live alias returns 403 `zero_cost_policy` (`dispatch_denied`); any other alias returns 404. | Provider adapter, HTTP client, DNS, credential lookup, quota database or reservation, cooldown, routing statistic, evidence check |
| `replay`, `record` | M07.1 returned 501 `execution_mode_unavailable`. **Superseded by M07.3**; see [M07.3](#m073-secure-record-and-offline-replay). | Fallback to `mock` or `live` |
| `live` | The M06 behaviour, unchanged. | Mock aliases (they are unknown, 404) |

Startup (`build_service`) refuses contradictory offline configurations: `LIVE_INFERENCE_ENABLED=true`, `PAID_FALLBACK_ENABLED=true`, `REGISTRY_FILE` or `QUOTA_POLICY_FILE` with an offline mode. In an offline mode, it builds a service with no provider, registry or quota manager. LIVE startup is unchanged.

Network isolation is structural. The mock path returns before any live code: `CompletionService.complete` routes MOCK to `core/mock.py`, which performs no I/O. `require_live_dispatch` additionally refuses every non-LIVE mode at the live entry points (`complete`, `_registry_complete`, `_execute`). It does this independently of the evidence guard, which still refuses non-LIVE modes as before. No socket is patched in production code.

### Offline authorization: shared and mode-specific checks

| Check | MOCK | LIVE |
| --- | --- | --- |
| Gateway Bearer authentication, request body size limit, request schema (`CompletionRequest`) | shared | shared |
| `enforce_request_limits` (schema bytes and depth, tool count and size, tool arguments and results) | shared | shared, via `enforce_capabilities` |
| `max_tokens` ≤ `ZEROCOST_MAX_OUTPUT_TOKENS` | 400 `invalid_request` | 403 `unsafe_request_bounds` |
| Alias authorization | fixed mock catalog | registry or legacy target |
| Scenario capability (tools, JSON, text) | per scenario, 400 `unsupported_capability` | registry capabilities |
| Result post-check (tool calls, JSON output) | shared `_post_check` | shared `_post_check` |
| Provider keys, pricing, billing evidence, quota scopes, credential | not required, never read | required |

MOCK never grants live access, and clients cannot register scenarios or authorize aliases.

### Scenarios

| Alias | Scenario | Result |
| --- | --- | --- |
| `mock-text` | text-success | Fixed text; cut to the budget with `finish_reason=length` when the budget is smaller. |
| `mock-agent` | tool-success | Exactly one declared function. First turn: one call (`call_mock_<digest>`) with arguments synthesized from the schema subset. After the tool result: fixed text (`tool_choice` `auto` or `none`). |
| `mock-json` | structured-output | Requires `json_object` (`{"result":"synthetic"}`) or `json_schema` in the supported subset. Refuses unsupported schemas or a budget that cannot hold the whole document. |
| `mock-rate-limit` | rate-limit | 429 `provider_rate_limit`, `Retry-After: 1`. No cooldown is recorded. |
| `mock-unavailable` | provider-unavailable | 503 `provider_unavailable`. |
| `mock-timeout` | timeout | 504 `provider_timeout`, immediately, with no sleep. |
| `mock-invalid` | invalid-response | A malformed payload rejected by the live `normalize_response`: 502 `provider_response`. |
| `mock-truncated` | truncated-response | Exactly `max_tokens × 4` UTF-8 bytes, `finish_reason=length`. |

Supported schema subset: `type` (a single string), `properties`, `required`, boolean `additionalProperties`, `items`, `enum`, `const`, `minLength`/`maxLength` (≤ 256), `minItems` (≤ 8)/`maxItems`, numeric `minimum`/`maximum`, `title` and `description`. The output is validated against the schema before it is returned.

The synthetic budget unit is one output token = 4 UTF-8 bytes. `usage` is always `null`, because the mock consumes nothing and reports no provider usage. Identifiers derive from a SHA-256 of the canonical request, and `created` is 0. No clock, randomness, eval, filesystem access or tool execution is involved.

Successful payloads pass through the same `normalize_response` shape validation used for live responses, and through the shared post-check. Synthetic streaming is not part of M07.1: `stream: true` returns 400 `unsupported_capability`.

### Reserved `mock-` namespace

Public aliases starting with `mock-` belong only to the synthetic scenarios. Matching ignores case (`MOCK-Text` is reserved too), while all other aliases are still matched exactly. The rule lives in `domain/contracts.py` (`is_reserved_mock_alias`). It is enforced fail closed:

| Layer | Behaviour |
| --- | --- |
| Registry load | Any physical `public_model_alias` (enabled or not) or virtual alias in the namespace refuses the whole configuration with the sanitized `ConfigError("Public alias uses the reserved mock- namespace")`. The alias is never renamed or echoed. |
| Legacy startup | `ZEROCOST_PUBLIC_MODEL` in the namespace is refused by `build_service` in every mode (`ExecutionModeConfigurationError`). |
| LIVE request | A request for a reserved alias returns 404 `model_not_found` before routing, credentials, quotas or dispatch. |
| Dispatch boundaries | `require_live_dispatch` refuses a reserved alias (`dispatch_denied`) in `complete`, `_registry_complete` (requested and resolved alias) and `_execute` (requested and routed alias). This holds even if startup validation was bypassed. |
| LIVE `/v1/models` | A reserved legacy alias is never listed. |
| MOCK | Only the fixed catalog is served; any other `mock-` alias returns 404. |

Aliases that merely contain `mock` (`smoke-mock`, `mockery`, `mock_text`) are unaffected.

### Response marking

In MOCK mode, every HTTP response carries `X-ZeroCost-Synthetic: mock`. Completions also carry `"system_fingerprint": "zerocost-mock-v1"`, which is a standard OpenAI field.

There are no other non-standard body fields, so the OpenAI SDK and LangChain parse mock responses unchanged. LIVE responses carry neither marker.

### Not implemented in M07.1

RECORD, REPLAY, exact or semantic cache, persistent request or response storage, encryption, and synthetic streaming. The storage decisions recorded in the [roadmap](ROADMAP.md#m07---cache-record-replay--mock) apply to M07.2 and later.

## M07.2 protected storage foundation

`src/zerocost_gateway/storage/` provides the storage primitives for RECORD and REPLAY (wired in M07.3, below) and the future exact cache (M07.4). In M07.2 itself it was not wired into the completion path; since M07.3, only RECORD and REPLAY open it. It is disabled by default (`ZEROCOST_STORAGE_ENABLED=false`). When disabled, no key is required, nothing is created, and MOCK and LIVE are unchanged.

| Module | Responsibility |
| --- | --- |
| `crypto.py` | Master-key parsing, HKDF subkeys, the key verifier, per-database AES-256-GCM keys, principals, keyed fingerprints, the envelope |
| `payload.py` | The typed payload contract `StoredCompletion` v1 |
| `files.py` | Path, symlink, ownership and permission checks (POSIX) |
| `repository.py` | `ProtectedStore`: the dedicated SQLite database, schema v2, key binding, transactional operations |
| `config.py` | Startup validation (`build_service`) and `open_protected_store` |
| `errors.py` | Sanitized storage errors |
| `keygen.py` | `python -m zerocost_gateway.storage.keygen` |

### Keys and derivation

- **Master key:** `ZEROCOST_STORAGE_KEY` holds `zgk1_` followed by unpadded base64url of 32–64 random bytes. Parsing is strict: canonical encoding only, the length is checked, and obviously repetitive material is refused.
- **What the gateway never does with it:** generate it, derive it from a password or the gateway key, store it in SQLite, or print it. It is a `SecretStr`, and errors never include it.
- **Subkeys:** HKDF-SHA256 (salt `zerocost-protected-storage-v1`) derives separate 256-bit subkeys, each with its own `info` label:
  - an AEAD root, from which each database gets its own AES-256-GCM key (below);
  - key verification;
  - principal;
  - one fingerprint key per category (`recording`, `exact_cache`);
  - a non-secret 64-bit `key_id`, which is stored with each entry.

  The HKDF `info` is the length-prefixed encoding of `zerocost-storage`, the purpose label and an optional context, so labels and contexts cannot run together.
- **Per-database key:** a new database gets a random 128-bit `database_id` (`os.urandom`). Its AES-256-GCM key is `HKDF(AEAD root, "aead/aes-256-gcm/v1", database_id)`. Two databases sharing one master key therefore never share an encryption key, a nonce space or an encryption budget, and a row copied from one into the other fails authentication.
- **Key binding:** the database stores `database_id`, `key_id` and `HMAC-SHA256(key-check subkey, "zerocost-storage-key-check" ‖ 1 ‖ database_id)`, written in the same transaction as the schema. Opening checks the HMAC in constant time. Under another master key the store raises `StorageKeyError("key_mismatch")` before any entry is read, written or cleaned up, so no store object exists. The `key_id` alone is not trusted: forging it cannot make another key acceptable. The master key, and anything from which it could be recovered, is never stored. A missing or damaged binding row is refused (`unsupported_schema` or `key_mismatch`) and never recreated.
- **Every transaction re-checks the binding.** If the file at the path was replaced while the store was open, by a database under another key (`key_mismatch`) or another database under the same key (`database_substituted`), the operation is refused.

### Key changes and principal stability

- **Principals are stable across restarts.** A principal depends only on the storage master key and the authenticated gateway bearer, not on the process, the client or the time. Restarting with the same two keys gives the same principals and fingerprints.
- **Changing the gateway authentication key** (`ZEROCOST_API_KEY`): clients using the new key map to a new principal. The new principal cannot read, delete, or overwrite entries of the old principal, even when it holds an old fingerprint (`StorageEntryNotFound`). The old entries stay encrypted and unreachable until their retention expires and `cleanup()` removes them. There is no principal migration. Reverting to the old gateway key makes them reachable again until they expire.
- **Changing the storage master key** (`ZEROCOST_STORAGE_KEY`): the existing database refuses to open (`key_mismatch`) and the gateway fails at storage open. Nothing is erased, overwritten or re-keyed, and no new key namespace is created in that file. Restoring the original key restores access. To start over, the operator must stop the gateway and move or delete the old database deliberately. Rotation and re-encryption are deferred.
- **Applications sharing one gateway key are one principal.** The store does not isolate them from each other; see [SECURITY](SECURITY.md#m06-v-shared-gateway-key-trust-boundary).

### Envelope (format 1)

- **Cipher:** AES-256-GCM with a 96-bit nonce from `os.urandom` for every encryption. The 128-bit tag is appended to the ciphertext.
- **Associated data:** every security-relevant field of the row, in a length-prefixed encoding with the domain label `zerocost-envelope`:
  - format version and `key_id`;
  - entry ID, category and principal digest;
  - fingerprint version and fingerprint;
  - alias, `created` and `expires`;
  - payload version.

  Changing any of these, or moving a nonce and ciphertext to another row, fails authentication.
- **Failures:** decryption is all-or-nothing, and any failure raises `StorageIntegrityError`. An unknown envelope or payload version raises `StorageFormatError`, and nothing ever falls back to plaintext.
- **Encryption budget:** see the next section.

### Encryption lifetime and random nonces

The `cryptography` documentation requires that an AES-GCM nonce never be reused with the same key. NIST SP 800-38D §8.3 limits random 96-bit nonces to 2³² encryptions per key. The store caps each database key at `MAX_ENCRYPTIONS_PER_KEY` = 2³¹.

- **What is guaranteed:** at most 2³¹ encryptions under one database key, as long as the database file is the only copy in use (see below). Nonces are random, so their uniqueness is **probabilistic, not deterministic**: no nonce registry or counter-based nonce is used. The probability of any collision after *n* encryptions is at most about n²/2⁹⁷: about 2⁻³⁵ at the cap, and about 2⁻⁵⁷ after a million writes.
- **How the counter is enforced:** before every encryption, `put` runs its own `BEGIN IMMEDIATE` transaction. It increments the persistent `key_usage` counter in the database and refuses at the cap (`nonce_budget`). The counter commits before sealing, so:
  - **restarts and multiple processes:** the counter is in the database file, not in memory;
  - **concurrent writers:** `BEGIN IMMEDIATE` serializes the increments (tested with 6 writer threads, each with its own store instance);
  - **failed writes:** a write that fails after sealing (conflict, budget, database error) still counted its encryption, so the counter can over-count but never under-count;
  - **deleted or expired entries:** deletion and cleanup never decrease the counter;
  - **multiple databases sharing one master key:** each has its own key and its own counter (per-database keys above).
- **Limits of the guarantee:** a counter in a file cannot see other copies. Restoring an older backup, or running two copies of one database file (same `database_id`, same key), resets or forks the counter, and both copies can then encrypt under the same key. Operators must not run a restored copy alongside the original, and must not restore a backup taken long before the counter approached the cap. Someone with write access to the file can also lower the counter. When the cap is reached, writes are refused; rotation is deferred.

### Principals and fingerprints

- **Principal:** a principal is `HMAC-SHA256(principal subkey, "zerocost-principal-v1" ‖ bearer)`. It comes from `principal_for_authenticated_bearer` and must be called only with a bearer that `main.authenticate` has already verified. The raw gateway key is never stored, and no principal is taken from bodies, prompts, headers, tool arguments or provider metadata.
- **Trust domain:** the gateway has one shared key, so all its clients are one principal and one trust domain. The store still enforces principal-bound reads, writes and deletes, and tests use several synthetic principals.
- **Fingerprint:** `HMAC-SHA256(category subkey, "zerocost-fingerprint" ‖ version ‖ category ‖ principal ‖ canonical bytes)`. The input must be `bytes` (a `str` is refused as an ambiguous encoding), non-empty and at most 1 MiB. Categories use separate keys and are part of the message.
- **No normalization yet:** request normalization is not defined here. The exact cache-key definition belongs to M07.4.

### Payload contract (v1)

`StoredCompletion` is strict and rejects unknown fields. It holds:

- `version`;
- `content`: string or `null`;
- `finish_reason`: `stop`, `length` or `content_filter`;
- optional `usage`.

It has no field for tool calls, provider metadata, Gemini thought signatures, credentials, gateway secrets, headers or prompts. It does not make arbitrary content safe: M07.3 must decide which completions may be stored.

### Schema (SQLite, `user_version` 2, `application_id` 0x5A435053)

| Table | Contents |
| --- | --- |
| `entries` (STRICT) | `id` (random 128-bit hex), `principal` (32-byte digest), `category`, `fingerprint_version`, `fingerprint` (32 bytes), `alias`, `created`, `expires`, `format`, `payload_version`, `key_id`, `nonce`, `ciphertext` (with tag), `size`; unique `(principal, category, fingerprint)` |
| `store_meta` (STRICT, one row) | `database_id` (16 random bytes), `key_id`, `key_verifier` (32-byte HMAC) |
| `key_usage` (STRICT) | `key_id`, `encryptions` (persistent per-database encryption counter) |

- **Plaintext columns:** aliases, timestamps, categories and key identifiers are stored in plaintext and authenticated. `size` is plaintext but **not** authenticated: it is written on insert from the nonce and ciphertext lengths and never used to read or decrypt. Since M09.1 it is not read for accounting either: the budget, `stats`, `available_bytes` and `list_entries` derive the logical size in SQL from `length(nonce) + length(ciphertext)`, so an altered `size` cannot distort the budget (the column is kept for format compatibility).
- **Initialization:** creating the schema, the key binding and setting `application_id` and `user_version` happen in one transaction.
- **Refused databases:** a foreign database (for example a quota database), a newer schema, the unreleased v1 development schema (no key binding), a missing binding or a failed `quick_check` is refused, never reset or migrated.

### Operations, limits and retention

- **API:** `put`, `get`, `delete`, `cleanup` and `stats`. `put` refuses a live duplicate (`StorageConflictError`) and replaces an expired one.
- **Transactions:** every transaction first re-verifies the key binding. `put` uses two `BEGIN IMMEDIATE` transactions with a bounded busy wait (3 s): the first reserves one encryption in the counter; after sealing, the second prunes expired rows, checks for duplicates and the global logical budget, and inserts the row.
- **Time:** expiry uses the system clock. A clock set backwards extends entry lifetimes until it catches up; a clock set forwards expires them early. Neither exposes another principal's data.
- **Budget behaviour:** when the budget is exhausted, writes are refused (`StorageBudgetExhausted`). Unexpired entries are never evicted, and quota data is never touched.

| Setting | Default | Bounds |
| --- | --- | --- |
| `ZEROCOST_STORAGE_CACHE_TTL_SECONDS` | 3600 | 60–86400 |
| `ZEROCOST_STORAGE_RECORDING_RETENTION_SECONDS` | 604800 | 3600–2592000 |
| `ZEROCOST_STORAGE_MAX_ENTRY_BYTES` (plaintext payload) | 262144 | 1024–1048576 |
| `ZEROCOST_STORAGE_BUDGET_BYTES` (logical) | 104857600 | 1 MiB–1 GiB |

**Logical usage** is the stored nonce, ciphertext and tag. Row metadata, indexes, SQLite pages, the freelist, the WAL and filesystem overhead are not counted, so the files can be larger than the budget. Deleted space is reused but not returned to the filesystem. Operators may run `VACUUM` and a WAL checkpoint while the gateway is stopped; see SECURITY.

### Filesystem

`ZEROCOST_STORAGE_DATABASE` must meet all of these:

- an absolute, canonical path ending in `.sqlite3`, with no symlink anywhere;
- different from the quota database and its sidecars.

Ownership and permissions:

- **Directory:** a real directory owned by the gateway user, with no group or other access. Only the final directory is created (0700), and only if it is missing.
- **Database:** created with `O_EXCL | O_NOFOLLOW` at mode 0600.
- **Existing files:** the database and the `-wal`, `-shm` and `-journal` sidecars must be regular files, owned by the gateway user, and 0600 or stricter. They are checked before every connection.
- **Ancestors:** every parent directory must be a real directory owned by root or the gateway user, and must not be writable by group or others unless the sticky bit is set (like `/tmp`). Otherwise another local user could rename or replace the storage directory.
- **Sidecars:** SQLite creates `-wal` and `-shm` itself, using the database file's mode (0600). The check after initialization, and before every connection, refuses them if that does not hold.

**Trust assumptions.** These checks assume that the gateway's operating-system account, root and the parent directories are trusted. They are not race-free: between a check (`lstat`) and SQLite opening the file, a process with write access to the directory could swap it. Only root or the gateway user can do that in an accepted layout, and both can read the files and the key anyway. They do not protect backups, snapshots or copies.

Anything else is refused and never repaired. Only POSIX is supported. Paths are never derived from requests, and entry identifiers are random hex that is never used in a path.

### Failure semantics

| Error | HTTP-style status (for future use) | When |
| --- | --- | --- |
| `StorageDisabledError` | 503 | Store opened while disabled |
| `StorageKeyError` | 503 | Missing, invalid or weak key; database bound to another key (`key_mismatch`); principal or fingerprint from another key |
| `StorageEntryNotFound` | 404 | No entry, **including another principal's entry** (indistinguishable) |
| `StorageEntryExpired` | 404 | This principal's entry is past `expires` |
| `StorageConflictError` | 409 | A live entry already exists |
| `StorageIntegrityError` | 503 | Authentication failure (wrong key, tampering, swapped data) |
| `StorageFormatError` | 400 | Unsupported envelope or payload version, bad category, alias, principal or fingerprint input |
| `StoragePayloadTooLarge` | 413 | Plaintext payload over the entry limit |
| `StorageBudgetExhausted` | 507 | Logical budget would be exceeded |
| `StorageUnavailableError` | 503 | Database error, unsafe path or permissions, collision, foreign database, unsupported schema, integrity check, platform, encryption budget (`nonce_budget`), database replaced while open (`database_substituted`) |

Messages are fixed, and no storage code logs. Nothing falls back to MOCK, LIVE or plaintext.

## M07.3 secure record and offline replay

RECORD captures eligible live completions in the M07.2 protected store; REPLAY serves those exact recordings offline. **Replay is not a cache:** it is a separate operator-selected mode, it serves only exact matches of this principal's recordings, and RECORD never serves stored content. The automatic exact cache is M07.4.

### Mode policy matrix

| Mode | What it does | Startup requires | Never |
| --- | --- | --- | --- |
| `mock` (default) | M07.1, unchanged | gateway key | live path, storage |
| `live` | M06, unchanged | every M05/M06 live setting | recording (it never opens the store, even with `ZEROCOST_STORAGE_ENABLED=true`) |
| `record` | The unchanged live pipeline, plus persistence of eligible results | every live setting, `ZEROCOST_LIVE_INFERENCE_ENABLED=true`, `ZEROCOST_RECORDING_CONSENT=true`, protected storage (key and path; the store is opened at startup) | paid fallback, serving stored content, recording ineligible output |
| `replay` | Exact recordings only, offline | protected storage, `ZEROCOST_REPLAY_ALIASES` | live settings, registry or quota files, provider adapter, credential, quota reservation, cooldown, routing statistic, fallback to live or mock |

- **Contradictions refused at startup:** `ZEROCOST_RECORDING_CONSENT` outside `record`; `ZEROCOST_REPLAY_ALIASES` outside `replay`; paid fallback outside `live` (LIVE keeps its own refusal); in `replay`, live inference, registry or quota files, duplicate or `mock-` replay aliases; a wrong storage key or unsafe path in `record` or `replay`.
- **The mode stays trusted configuration.** No header, body field or alias selects it; unknown body fields fail validation.
- **The live boundary:** `require_live_dispatch` and the evidence guard (`_authorize_common`) now accept LIVE and RECORD only. Every other check is unchanged.

### Recording consent and scope

`ZEROCOST_RECORDING_CONSENT=true` is the operator's explicit authorization to persist completion text from this workload. RECORD mode alone is not enough, and no request header can grant consent. Completion text can contain sensitive data; it remains sensitive when encrypted, encryption does not make arbitrary data safe, and no general-purpose redaction can guarantee that secrets are removed. The operator decides which workloads may be recorded.

| Recorded (all must hold) | Refused before dispatch (400 `recording_unsupported`) | Returned to the client but not recorded |
| --- | --- | --- |
| Non-streaming; no `tools`, `tool_choice` or tool history; text, `json_object` or `json_schema` output; response complete (`finish_reason: stop`), non-empty text, no tool call; validated by the gateway (including the JSON schema); accounting `COMMITTED` with provider usage | streaming, `stream_options`, declared tools, `tool_choice`, tool calls or tool results in the history | truncated (`length`), `content_filter`, empty text, no usage or `UNKNOWN` accounting |

Failed, malformed or rejected provider responses (for example invalid JSON for a schema, or an undeclared tool call) raise their normal errors and are never recorded. Gemini continuation state and thought signatures are never stored: only text requests are recordable, and the payload has no field for them.

### Request identity (recording fingerprint)

`core/recording.py` builds one canonical UTF-8 JSON document (sorted keys, no whitespace, `allow_nan=False`) from the validated request, and the service keys it with the M07.2 HMAC fingerprint (`recording` category, bound to the principal and versioned). Only the 32-byte digest is stored, never the document, prompt or raw request.

| Field | Identity treatment |
| --- | --- |
| `identity_version` (1), `contract` (`zerocost/chat.completions/v1`) | Constants; bump on any contract change |
| `model` | The **requested** public alias (virtual or physical) |
| `messages` | Order, role and exact content; no Unicode or whitespace normalization |
| `temperature`, `top_p` | `null` when omitted (the provider default applies), else the float value (`1` and `1.0` match) |
| `max_tokens` (or `max_completion_tokens`) | Always present: the gateway always sends it, so the default 128 equals an explicit 128 |
| `stop` | Exact form: `"x"` differs from `["x"]` |
| `response_format` | Omitted (`null`) differs from `{"type":"text"}`; the full JSON schema is included |
| `stream` | Always `false` (streaming is refused) |
| `tools`, `tool_choice`, `stream_options`, tool messages | Refused before identity is computed |

The execution mode is not part of the identity, so a RECORD request and the same REPLAY request match. A field added to `CompletionRequest` or `ChatMessage` without a decision in `core/recording.py` makes recording and replay fail closed (`recording_unsupported`). Lone surrogates are already refused by the request contract. Semantic matching is out of scope.

The identity does not cover the registry: if an alias is later pointed at another target, existing recordings for that alias still match until they expire.

### Principal

`main.authenticate` verifies the bearer first; only then, in RECORD and REPLAY, it derives `principal = HMAC(principal subkey, bearer)` (M07.2) and passes it to the service. It is stable across restarts, never stored raw, and never taken from bodies, prompts, headers, tool content or provider metadata. All clients sharing the gateway key are one principal and one trust domain. Changing the gateway key changes the principal: old recordings become unreachable (indistinguishable from missing) until they expire. There is no identity migration.

### Physical and virtual aliases

- The fingerprint binds the **requested** alias. The store's authenticated `alias` field holds the **response** alias: the physical alias for a physical request, the selected physical public alias for a virtual one (the M06 contract). No payload extension was needed.
- REPLAY serves a request only if its requested alias is in `ZEROCOST_REPLAY_ALIASES` (otherwise 404 `model_not_found`, as for any unknown alias), and the stored response alias must also be listed (otherwise 403 `replay_alias_unauthorized`). A stored alias is never authorization by itself.
- No live routing, target identifier or provider model identifier is used or exposed.

### RECORD sequence and failure semantics

1. Authentication; principal derivation.
2. Pre-dispatch checks (nothing reserved yet): scope; consent and store present; identity; no unexpired recording (409 `recording_exists`); the same request not in flight in this process (409 `recording_in_progress`); the remaining logical budget can hold a maximum-size entry (507 `storage_budget_exhausted`); the store answers (otherwise 503 `recording_unavailable`).
3. The unchanged live pipeline: authorization, quota reservation, bound dispatch, response validation, reconciliation. `QuotaRepository.finish` now returns the state it committed; the result carries it as `accounting`.
4. Eligibility of the result (above), then `put` into the protected store.

After step 3 the live completion is final. **A storage failure never fails the request, never repeats the provider call and never changes the accounting:** the validated live completion is returned with `X-ZeroCost-Recording: not_recorded` and a sanitized `X-ZeroCost-Recording-Reason` (`response_ineligible`, `accounting_unconfirmed`, `recording_exists`, `payload_too_large`, `storage_budget_exhausted`, `storage_unavailable`). A successful recording returns `X-ZeroCost-Recording: recorded`. RECORD responses are live output: no synthetic marker, real usage.

There is no atomicity across the quota database and the protected store: a crash between provider completion (accounted) and the storage commit leaves a correctly accounted completion without a recording. Nothing is ever recorded before accounting is final.

### Duplicate policy

A recording is a captured execution, not a refreshed cache entry. An unexpired recording for the same principal and identity is never overwritten: RECORD refuses the request before dispatch (409 `recording_exists`) and never returns the stored content. Concurrent identical requests in one process: the second is refused before dispatch (409 `recording_in_progress`). Across processes, both may dispatch; the first commit wins, and the other returns its live completion with `not_recorded` / `recording_exists` (both executions are accounted). To replace a recording, it must first be removed by the operator or expire. Since M07.4, the operator deletes exactly that recording with the storage CLI (`python -m zerocost_gateway.storage.admin list --category recording`, then `delete --category recording --entry-id <id>`; see [Protected storage administration](#protected-storage-administration-m074)); the next RECORD of the same request then dispatches and records again. Deleting the protected database to replace one recording is not recommended: it destroys every other recording and cache entry. The duplicate policy itself is unchanged: an unexpired recording is still never overwritten by RECORD.

### REPLAY

Sequence: authentication and principal; scope check (400 `recording_unsupported`); requested alias authorized (else 404); request limits; identity; `get` from the store (principal-filtered, key binding, authenticated metadata, expiry, payload format); response alias authorized; response contract re-validated (`finish_reason: stop`, the request's JSON schema).

| Outcome | Status and code |
| --- | --- |
| Hit | 200, the recorded text; `usage: null`; `system_fingerprint: zerocost-replay-v1`; a fresh `chatcmpl-replay-…` id |
| No recording, or another principal's | 404 `replay_not_found` (identical body and headers) |
| Expired | 404 `replay_expired` |
| Tampered, undecryptable or unsupported entry, or contract mismatch | 500 `recording_integrity` |
| Response alias not authorized | 403 `replay_alias_unauthorized` |
| Store unavailable | 503 `storage_unavailable` |

Every REPLAY response, including errors, carries `X-ZeroCost-Synthetic: replay`. Historical provider usage is not stored and never reported. `/v1/models` lists exactly `ZEROCOST_REPLAY_ALIASES`, never aliases found in storage. REPLAY performs no credential lookup, quota reservation, cooldown or routing-statistic update, and the live boundary still refuses it.

### Errors and retries

| Code | Status | When | Retry? |
| --- | --- | --- | --- |
| `recording_disabled` | 503 | RECORD without store or consent (normally refused at startup) | No: configuration |
| `recording_unsupported` | 400 | Request outside the recordable scope | No |
| `recording_exists` | 409 | Unexpired recording exists | No: wait for expiry, or delete that one recording with the M07.4 storage CLI |
| `recording_in_progress` | 409 | Same request being recorded | After the first completes (it will then be `recording_exists`) |
| `recording_unavailable` | 503 | Store check failed before dispatch | Only after the operator fixes storage |
| `storage_budget_exhausted` | 507 | Budget cannot hold another recording | After cleanup or a larger budget |
| `replay_not_found`, `replay_expired` | 404 | Miss | No |
| `recording_integrity` | 500 | Corrupt or unsupported recording | No |
| `replay_alias_unauthorized` | 403 | Response alias not authorized | No: configuration |
| `storage_unavailable` | 503 | Store failed in REPLAY | Only after the operator fixes storage |

The gateway never retries. OpenAI SDKs retry 409 and 5xx by default; RECORD and REPLAY clients should set `max_retries=0`. A retried 409 or 5xx is refused again before dispatch, so a retry cannot spend quota twice.

### Retention and key custody

Recordings use the M07.2 recording retention (default 7 days, `ZEROCOST_STORAGE_RECORDING_RETENTION_SECONDS`) and the logical budget. Expired recordings are pruned by the next write or by `cleanup()`; there is no background worker. The storage key must be stored like a credential, outside the repository; losing it makes every recording unreadable, and a different key makes the store refuse to open.

## M07.4 exact cache (LIVE, opt-in)

Implementation: `core/cache.py` (scope, identity, field classification, headers), `CompletionService._cached_complete` and its helpers in `core/service.py`, the `exact_cache` category of the M07.2 `ProtectedStore`. The cache wraps the unchanged LIVE pipeline; it adds no provider call, retry, fallback, permission or quota rule.

### Activation

| Setting | Default | Meaning |
| --- | --- | --- |
| `ZEROCOST_CACHE_ENABLED` | `false` | Turns the exact cache on |
| `ZEROCOST_CACHE_CONSENT` | `false` | Explicit operator consent to persist eligible completion text and to reuse it (both are required) |

`build_service` refuses at startup (`ExecutionModeConfigurationError`): either switch outside `ZEROCOST_EXECUTION_MODE=live` (MOCK, REPLAY and RECORD never cache); one switch without the other; the cache without protected storage (`ZEROCOST_STORAGE_ENABLED`); the cache without `ZEROCOST_LIVE_INFERENCE_ENABLED`; the cache with paid fallback. The cache does not enable live inference: it requires it. With the cache enabled, LIVE opens the protected store at startup, so a wrong key, path or database fails before serving; without it, LIVE never opens the store. A request can neither enable, disable nor bypass the cache.

### Scope

Cached: non-streaming chat completions without tool declarations, `tool_choice`, `stream_options` or tool history, with text, `json_object` or `json_schema` output (the M07.3 recordable scope). Stored only when the completed response is non-empty text, `finish_reason: stop`, no tool call, validated by the gateway (including the request's JSON schema) and accounted `COMMITTED`.

Never cached: streaming, tools, tool history, native Gemini targets (`gemini_signature_policy` set: provider continuation state), empty or truncated output, `UNKNOWN` accounting, provider errors. Usage, provider identifiers and provider metadata are never stored (the payload is text plus `finish_reason`).

Requests outside the scope are not refused: they follow the normal LIVE path and carry `X-ZeroCost-Cache: bypass` with `X-ZeroCost-Cache-Reason: request_ineligible` (non-streaming responses only; streaming responses carry no cache header).

**Stochastic output.** A hit returns one earlier sampled completion for an identical request. With a temperature above zero (or the provider default) a new call could have produced different text. Enabling the cache is the operator's consent to that reuse; clients that need fresh sampling must not use a gateway with the cache enabled (no per-request opt-out exists in v0.1.0).

### Identity

`canonical_cache_document` builds one canonical UTF-8 JSON document. `StorageKeys.fingerprint` keys it with the `exact_cache` HMAC subkey (separate from the `recording` subkey, so the namespaces never collide) and binds the principal. Only the 32-byte digest is persisted.

| Component | Source |
| --- | --- |
| Principal | keyed into the fingerprint (M07.2) |
| `cache_identity_version` | `CACHE_IDENTITY_VERSION` (1) |
| Request contract and full canonical request | M07.3 `canonical_request`: contract version, requested alias, every message, `temperature`, `top_p`, `max_tokens`, `stop`, `response_format` |
| `requested_alias`, `selected_alias` | the alias the client sent and the physical alias that served it |
| `target_identity` | sha256 of: the bound-dispatch target fingerprint of `binding_for` (provider, target, model, account, project, credential and secret reference, upstream model, OpenRouter upstream routing; legacy: the legacy equivalents and `provider_model`), the target id, the provider adapter type, the OpenRouter reasoning policy, the Gemini signature policy and the exact Groq reasoning controls |

Excluded on purpose: renewable evidence timestamps and references, pricing timestamps, quota scopes and policies, priorities. They are rechecked as authorization before every hit, never keyed, so a routine evidence renewal does not orphan entries.

**Fail closed on unclassified fields.** `FIELD_CLASSIFICATION` assigns every field of the registry `Target`, `Model`, `Provider`, `Credential` and `Account` models to identity, authorization or descriptive. A field added to one of these models without a decision, or a request/message field missing from the M07.3 field lists, makes every cacheable request fail with 503 `cache_unavailable` before any lookup or dispatch.

### Authorization before every hit

Before any lookup, `_cache_candidates` applies the current LIVE authorization of each physical alias, without a reservation or a secret: `require_live_dispatch`, `enforce_registry` (or `enforce` for the legacy target: target and model authorization, zero-cost and billing policy, pricing and evidence validity and expiry, owner attestation, request limits), `enforce_capabilities`, and `manager.policies` (verified scope and enabled limits). No credential is resolved to serve a hit. If authorization fails there is no lookup: the request continues through the normal LIVE path, which raises its usual error.

**Routing.** Using an already accounted completion is distinct from dispatch eligibility: quota availability and cooldowns govern new dispatches only. For a physical or legacy alias, the alias itself is the only candidate. For a virtual alias, `RoutingPlanner.evaluate` runs as usual (read-only) and the candidates are, in order: the eligible targets in the normal ranked order, then targets excluded *only* for `quota_exhausted` (which includes cooldown), in configured order. Targets excluded for security policy, capability or quota configuration are never candidates. The first candidate with a live entry wins. No routing redesign was needed.

A configuration change to a target's identity makes its entries unreachable (a miss); they expire normally.

### Hit

200 with the stored text, `finish_reason: stop`, the physical alias as `model`, `usage: null`, `system_fingerprint: zerocost-cache-v1`, a fresh `chatcmpl-cache-…` id, and `X-ZeroCost-Cache: hit`. The stored response alias must equal the authorized candidate it was keyed for, and the payload is re-validated against the request (JSON and schema). A hit makes no reservation, credential lookup, provider call or retry, and changes no cooldown or routing statistic. It does not extend the entry's TTL. No target, provider, account or entry identifier appears in the response.

### Miss

Before dispatch, the store must answer and the budget is checked (`available_bytes` must hold a maximum-size entry). Then the unchanged LIVE pipeline runs. After it, the result is stored if eligible. The live response is returned with `X-ZeroCost-Cache: miss` and `X-ZeroCost-Cache-Write: stored`, or `not_stored` with `X-ZeroCost-Cache-Reason` (`response_ineligible`, `accounting_unconfirmed`, `target_ineligible`, `cache_entry_exists`, `payload_too_large`, `storage_budget_exhausted`, `storage_unavailable`).

### Failures

| Situation | Behaviour |
| --- | --- |
| No entry, or expired entry | Miss: next candidate, then the normal LIVE path |
| Authentication failure of the entry, unsupported format, key mismatch, database substitution, stored alias differs from the candidate, stored usage, contract mismatch | 500 `cache_integrity`, no dispatch |
| Store unavailable at lookup or at the pre-dispatch budget check; identity contract drift | 503 `cache_unavailable`, no dispatch |
| Budget cannot hold another entry | The request goes live; `not_stored` / `storage_budget_exhausted` |
| Store failure after the live completion | The live response is returned (`not_stored` / `storage_unavailable`); no retry, accounting unchanged |
| Another principal's entry | Invisible: an ordinary miss |

There is no atomicity across the quota database and the protected store: a crash after the accounted completion and before the store commit leaves an accounted completion without an entry.

### Retention and concurrency

- TTL `ZEROCOST_STORAGE_CACHE_TTL_SECONDS` (default 3600 s), entry limit `ZEROCOST_STORAGE_MAX_ENTRY_BYTES` (default 256 KiB), shared logical budget `ZEROCOST_STORAGE_BUDGET_BYTES` (default 100 MiB).
- Hits never extend the TTL. An expired entry is replaced atomically by the next stored miss (the same `BEGIN IMMEDIATE` transaction prunes expired rows and inserts).
- Cache writes never evict anything: a full budget means `not_stored`. Recordings are never evicted for the cache.
- No single-flight and no distributed lock: concurrent identical misses each dispatch and each are accounted; the first commit is kept and the others return `not_stored` / `cache_entry_exists`.

## Protected storage administration (M07.4)

`python -m zerocost_gateway.storage.admin` (`storage/admin.py`) is a local operator tool. It reads the same trusted environment as the gateway (`ZEROCOST_STORAGE_ENABLED`, `ZEROCOST_STORAGE_DATABASE`, `ZEROCOST_STORAGE_KEY`, and `ZEROCOST_GATEWAY_API_KEY` for principal-scoped commands). It accepts no secret on the command line, never creates a store (a missing database is an error), opens an existing one only under the valid master key, and imports no provider, quota, registry, routing, credential or network code.

| Command | Scope | Effect |
| --- | --- | --- |
| `stats` | store-wide aggregates | counts by category, logical bytes, budget, entry limit, expired pending cleanup, encryption counter and limit, schema version |
| `list [--category C] [--limit N]` | the configured principal | metadata only: random entry id, category, response alias, created, expires, expired flag, size; newest first; default 50, at most 500 |
| `delete --category C --entry-id ID` | one entry of the principal | deletes that row; a missing entry, a wrong category and another principal's entry all give `storage_entry_not_found` |
| `cleanup` | store-wide, expired only | deletes entries already expired (unusable anyway) for every principal |
| `purge --category C [--confirm C]` | the principal's entries in one category | without `--confirm`: dry run reporting the count; `--confirm` must repeat the category; reports the count deleted |

It deletes rows only, never the database file, its WAL or its directory. Output is JSON; errors are one sanitized line (`storage admin: <code>`, exit 2). Entry ids are random and reveal nothing about the request. Running it while the gateway runs is safe at the SQLite transaction level; a deleted entry simply becomes a miss.

## M08.1 observability and metrics

Implementation: `observability/metrics.py` (collector, inventory, Prometheus rendering), `RequestMetrics` and `GET /metrics` in `main.py`, and observation calls at the existing boundaries in `core/service.py`. There is no new dependency, background worker, disk or network I/O, or external telemetry.

### Semantics

- **Observational only.** No code reads a metric to authorize, route, reserve, retry, fall back or dispatch. Metrics are not the quota ledger and not billing evidence: the ledger remains the only accounting record (M08.1 left schema v4 unchanged; M08.2 adds an opt-in, additive v5 outbox).
- **Process-local.** One collector per `CompletionService`, created at startup. Counters start at zero when the process starts (`zerocost_process_start_time_seconds` shows when). Each worker process has its own collector. There is no durable or distributed aggregation; persistent history is M08.2.
- **Bounded.** Every metric and label is declared in `INVENTORY`, and each label has a closed set of allowed values. Any other value is recorded as `other`. Error codes are restricted to the codes of `GatewayError` subclasses defined in the code, plus `request_too_large`, `invalid_request` and `internal_error`. Histograms keep fixed buckets (0.005 s to 120 s, plus `+Inf`), a sum and a count, never samples. Memory is bounded by the declarations, whatever the input.
- **Isolated.** A failure inside the collector increments `zerocost_metrics_errors_total` and never reaches the caller. Only `Exception` is caught, so cancellation is never swallowed. Every public observation method is guarded as a whole, so an observation placed before mandatory quota reconciliation cannot prevent it, and counting a failure never re-enters the guarded path. The in-flight gauge is a plain integer under the lock, so it cannot drift. One lock makes updates thread-safe, since quota and storage calls run in worker threads. Rendering copies one consistent snapshot.
- **Clock.** Durations use `time.monotonic()` and are in seconds.

### Inventory

| Metric | Type | Labels (allowed values) | Event |
| --- | --- | --- | --- |
| `zerocost_gateway_requests_total` | counter | `mode` (mock, replay, record, live); `outcome` (success, error, cancelled, interrupted) | one per HTTP request to `/v1/chat/completions`, authenticated or not, at its end |
| `zerocost_gateway_responses_total` | counter | `mode`; `status_class` (2xx–5xx) | the HTTP status sent (500 when an unhandled exception escapes) |
| `zerocost_gateway_errors_total` | counter | `mode`; `code` (sanitized gateway error codes) | a request that ended with a gateway error code, including in-stream errors |
| `zerocost_gateway_requests_in_flight` | gauge | `mode` | +1 on receipt, −1 in a `finally` after the last body byte |
| `zerocost_gateway_request_duration_seconds` | histogram | `mode`; `outcome` | receipt to last response byte (whole stream) |
| `zerocost_gateway_streams_total` | counter | `mode`; `outcome` (success, error, interrupted) | one per started SSE stream, at its terminal event |
| `zerocost_authentication_failures_total` | counter | `endpoint` (completions, models, metrics) | a gateway authentication refusal (401) |
| `zerocost_provider_attempts_total` | counter | `provider` (groq, gemini, openrouter); `outcome` (success, rate_limited, timeout, invalid_response, authentication_error, error, cancelled) | one per actual upstream invocation, after the bound dispatch transition |
| `zerocost_provider_attempt_duration_seconds` | histogram | `provider`; `outcome` | duration of that invocation (the whole stream when streaming) |
| `zerocost_routing_fallback_attempts_total` | counter | none | a virtual-alias attempt started after an earlier dispatched attempt failed |
| `zerocost_quota_reservations_total` | counter | none | `reserve` returned a reservation (RESERVED) |
| `zerocost_quota_refusals_total` | counter | `reason` (quota_exhausted, cooldown) | `reserve` or `check_cooldowns` raised `LocalQuotaExhausted` |
| `zerocost_quota_transitions_total` | counter | `state` (DISPATCHED, COMMITTED, UNKNOWN, RELEASED) | `dispatch` returned (DISPATCHED); `finish` returned its state (COMMITTED or UNKNOWN); `release` returned (RELEASED) |
| `zerocost_provider_confirmed_tokens_total` | counter | `provider`; `kind` (prompt, completion) | provider-reported usage of a completion whose `finish` returned COMMITTED |
| `zerocost_cache_lookups_total` | counter | `outcome` (hit, miss, bypass, integrity_error, unavailable) | one cache decision per cache-enabled request |
| `zerocost_cache_writes_total` | counter | `outcome` (stored, or a `not_stored` reason) | after a live miss |
| `zerocost_cache_lookup_duration_seconds` | histogram | none | protected-store lookup of the cache candidates |
| `zerocost_replay_lookups_total` | counter | `outcome` (hit, not_found, expired, integrity_error, alias_unauthorized, unavailable, unsupported, model_not_found) | one per REPLAY request |
| `zerocost_replay_lookup_duration_seconds` | histogram | none | protected-store read of a recording |
| `zerocost_recordings_total` | counter | `outcome` (recorded, the `not_recorded` reasons, refused_duplicate, refused_in_progress, refused_unsupported, refused_unavailable, refused_budget, refused_disabled) | RECORD persistence or pre-dispatch refusal |
| `zerocost_mock_completions_total` | counter | `outcome` (success, scenario_error) | MOCK synthetic completions; scenario errors are never provider failures |
| `zerocost_metrics_errors_total` | counter | none | internal collector failure |
| `zerocost_process_start_time_seconds` | gauge | none | Unix time at collector start |

**Quota counters count what the ledger reports:** the returned state of each ledger call made by the gateway, never a state inferred from the HTTP status. A raised ledger error records no transition. `finish` is idempotent and reports the stored state. `release` is counted when it returns, including when the reservation had already ended, in which case it is a no-op. The ledger's internal transitions are **not** counted (expiry of stale RESERVED rows, DISPATCHED→UNKNOWN recovery at startup, pruning); `quota status` remains the source for those. Confirmed tokens are provider-reported usage on COMMITTED completions only. Estimates, `UNKNOWN` accounting, replayed history and synthetic usage are never added. No "saved tokens" or "saved calls" metric is derived.

### Timing boundaries and lifecycle

- **Gateway request:** `RequestMetrics` is the outermost middleware on `/v1/chat/completions` only. It starts at receipt and ends when the last body message is sent; a stream is therefore measured until it ends.
  - The outcome is `success` for a complete response below 400 with no in-stream error.
  - It is `cancelled` if the task is cancelled before a response starts, `interrupted` if the response started but did not complete (client disconnect, send failure, cancellation mid-stream), and `error` otherwise.
  - Exactly one observation is made per request, in a `finally` block, so the in-flight gauge always returns to its previous value.
- **Stream:** the streaming route wraps the SSE generator and records one terminal outcome: `success` after `[DONE]`, `error` after an in-stream error event (whose code is also recorded on the request), or `interrupted` when the generator is closed early. A stream refused before it starts is an ordinary error response and is not a stream.
- **Upstream attempt:** measured around `provider.complete`, after the reservation has moved to DISPATCHED. The outcome is classified from the exception type, and the observation is made before the existing reconciliation code runs. Cache hits, replays and mock completions never reach this boundary, so they never contaminate upstream latency.
- **Cache and replay lookups:** measure only the protected-store read in its worker thread.

### Endpoint

`GET /metrics` returns the Prometheus text exposition format 0.0.4 (`text/plain; version=0.0.4`). It requires the gateway bearer, using the existing shared-key check (401 `authentication_error` otherwise; failures are counted). It reads memory only:
- it never derives a storage principal or touches the service, provider, credentials, the quota database or the protected store;
- it does not count as an LLM request;
- `/health`, `/version` and `/v1/models` are unchanged.

### Mode isolation

- **MOCK** records gateway and `zerocost_mock_*` metrics only.
- **REPLAY** records gateway and `zerocost_replay_*` metrics only.
- **LIVE and RECORD** record gateway, provider and quota metrics; RECORD adds `zerocost_recordings_total`.
- **Exact-cache hit:** records the gateway and `zerocost_cache_*` metrics only.
- **Exact-cache miss:** follows ordinary live accounting.

No mode boundary changed: metrics add no provider, credential, quota or storage access.

## M08.2 durable quota audit history

Implementation: the transactional outbox inside the quota ledger (`quotas/outbox.py`, called from `quotas/repository.py`), an independent audit database (`audit/store.py`), bounded delivery (`audit/delivery.py`), gateway wiring (`audit/config.py`, `core/service.py`) and the operator CLI (`audit/admin.py`). Disabled by default. Audit history is observational and historical: nothing reads it to calculate quota, authorize, route, reserve or dispatch. The quota ledger remains the only source of truth for enforcement and accounting.

### Quota ledger lifecycle (schema v4, inspected for M08.2)

Tables: `reservations` (id, request_id, state, created, expires, ended, inflight, logical_request_id, target_id, target_fingerprint), `entries` (reservation_id, limit_id, scope_id, reserved, consumed), the pins `definitions`, `policy_revisions` (signature, format), `scope_revisions`, `target_revisions`, `evidence_revisions`, plus `cooldowns`, `target_cooldowns`, `recovery_cursor` and `metadata` (last committed time; clock regression is refused). States: RESERVED, DISPATCHED, COMMITTED, UNKNOWN, RELEASED, EXPIRED; `inflight` marks a held concurrent slot. Every mutation below is one SQLite `BEGIN IMMEDIATE` transaction; none is held open across a provider call or another database.

| Operation (transaction) | Transition | Effect |
| --- | --- | --- |
| `reserve` (runs `_recover` first) | none → RESERVED | **accounting:** reserved (estimated) amounts held against every limit |
| `_recover` (in `reserve`, `recover()` at startup and the M05 manual command) | RESERVED → EXPIRED (lease passed, at most 256) | **accounting:** releases the hold |
| `_recover` | DISPATCHED → UNKNOWN, `inflight=1` (no live worker holds the POSIX lock) | **accounting:** amounts stay charged; the slot stays held |
| `dispatch` | RESERVED → DISPATCHED, `inflight=1` | operational (amounts unchanged) |
| `release` | RESERVED → RELEASED (a no-op on RELEASED or EXPIRED) | **accounting:** releases the hold |
| `finish` (usage known) | DISPATCHED or UNKNOWN → COMMITTED, `inflight=0`, `consumed` set | **accounting:** confirmed (actual basis) or reserved (other bases) amounts; optional cooldowns |
| `finish` (ambiguous or usage missing) | DISPATCHED → UNKNOWN | **accounting:** reserved amounts stay charged; slot held if the call may still run |
| M05 manual marker clear (raw SQL, all processes stopped) | UNKNOWN `inflight` 1 → 0 | **accounting:** frees the concurrent slot only |
| `cleanup` (startup and before each reservation) | COMMITTED, RELEASED, EXPIRED, UNKNOWN → deleted, once ended before the longest window (UNKNOWN with a held concurrent slot is kept) | **deletes history** |
| `_definitions` (pins, evidence renewal) | none | configuration, not reservation history (not audited) |

### Transactional outbox (schema v5)

Migration v4 → v5 is additive and happens only when auditing is activated (`QuotaRepository(audit=True)`), in the existing initialization transaction, under the existing cross-process initialization lock: it adds `audit_state` (ledger id, active flag, coverage epoch, last delivery status), `audit_outbox` (pending events) and one trigger. All existing rows, amounts, pins, fingerprints, evidence and cooldowns are untouched (tested); a failure rolls everything back and leaves v4; repeated or concurrent activation is a no-op; versions above 5 are refused. A ledger that never enables auditing stays at v4 and remains readable by M08.1. A v5 ledger is refused by M08.1 code (fail closed); there is no automatic downgrade.

**Capture is decided by the ledger, not by the process configuration:** while `audit_state.active = 1`, every transaction above appends its event to `audit_outbox` in the same transaction, including `recover()` run by the M05 manual procedure. The manual concurrent-marker clear is raw SQL, so a v5 trigger captures exactly that change (UNKNOWN stays UNKNOWN, `inflight` 1 → 0, `ended` unchanged), in the same transaction. A rolled-back ledger transaction leaves no event; a committed one always has its event.

**Configuration:** `ZEROCOST_AUDIT_ENABLED=true` with LIVE or RECORD activates coverage at startup; MOCK and REPLAY refuse it (they have no quota ledger and never open one). A disabled gateway refuses to start on a ledger whose auditing is active (`audit_unavailable`, reason `active_on_ledger`): coverage ends only through the explicit `deactivate` command, which records `coverage_ended`.

**Deactivation policy** (refuse rather than end coverage silently incomplete; one `BEGIN IMMEDIATE` transaction; nothing deleted, no quota row changed):

| Condition at deactivation | Result |
| --- | --- |
| Pending outbox events (including while the audit database is unavailable or full, or the outbox is at capacity) | refused, `deactivation_pending_events`: drain first, so the ended period is complete in the audit database |
| RESERVED or DISPATCHED reservations | refused, `deactivation_open_reservations`: stop the gateway; let work finish, or recover it (M05) |
| UNKNOWN reservations | refused, `deactivation_unknown_reservations`, unless `--accept-uncovered-unknown`: their later transitions (late reconciliation, manual marker clear, pruning) will not be recorded, and `coverage_ended` states `coverage_complete: false` with the uncovered counts |
| None of the above | `coverage_ended` with `coverage_complete: true`; the CLI then delivers it immediately |

After deactivation, every reservation can still be reconciled (it is simply not recorded), the ledger stays at schema v5, and a disabled gateway opens it normally. Reactivation starts a new epoch whose `coverage_started` states `follows_uncovered_gap: true`.

**Compatibility, rollback and backup:** v5 is never downgraded. M08.1 and older code refuse a v5 ledger at startup, even after deactivation (checked by running the M08.1 commit against a synthetic deactivated v5 ledger: refused, unchanged). Rolling back to an older gateway therefore needs a backup of the ledger taken before activation (with every gateway process stopped), and restoring it loses every quota transition made since, which can under-count usage inside current windows: do not roll back while windows that include post-backup work are still open, or accept the conservative choice of keeping the v5 ledger with auditing deactivated. Audit history is never needed to restore quota state.

### Event contract (version 1)

| Field | Meaning |
| --- | --- |
| `event_id` | random 128-bit hex, generated at capture; encodes nothing about the request |
| `version`, `epoch` | event contract version; coverage epoch (incremented at each activation) |
| `occurred` | ledger transaction time (UTC; injected clock in tests). Manual marker clears use SQLite's wall clock |
| `kind`, `reason` | enumerated (below) |
| `reservation_id` | the ledger's random reservation id (correlation); never exposed in metrics or completion responses |
| `from_state`, `to_state`, `inflight` | the transition and the resulting concurrent marker |
| `quantities` | per limit, from the ledger rows: `limit`, `reserved` (estimate held), `consumed` (charged at COMMITTED, else null), and `metric` / `basis` where the limits are known |
| `detail` | `provider_usage` (provider-reported tokens: the only confirmed usage) on COMMITTED; on `coverage_started` a labelled current-state snapshot (`snapshot_not_history`, counts by state) and `follows_uncovered_gap`; on `coverage_ended` `coverage_complete` and the uncovered UNKNOWN and concurrent-marker counts |

| Kind | Reasons |
| --- | --- |
| `coverage_started`, `coverage_ended` | `audit_activated`, `audit_deactivated` |
| `reservation_created` | `admitted` |
| `reservation_dispatched` | `dispatched` |
| `reservation_released`, `reservation_expired` | `released_before_dispatch`, `lease_expired` |
| `reservation_committed` | `usage_reconciled` (from DISPATCHED), `late_reconciliation` (from UNKNOWN) |
| `reservation_unknown` | `outcome_uncertain`, `usage_missing`, `orphan_recovered` |
| `concurrent_marker_cleared` | `manual_marker_clear` |
| `reservation_pruned` | `retention_window_elapsed` (final state and amounts survive the deletion) |

UNKNOWN quantities are conservatively charged reservations, never confirmed usage. Aggregations count each reservation once by its latest event (`status` reports `reservations_by_latest_state`). Not persisted: prompts, completions, tool content, bodies, keys, bearers, credentials, storage keys, Gemini signatures, request or principal fingerprints, logical request and attempt ids, target, account, credential, model and alias identifiers, exception text, provider bodies, environment, configuration documents and paths. Limit ids (operator configuration names) remain visible.

### Delivery, deduplication and failures

`audit/delivery.py` drains in bounded batches (500 events, at most 100,000 per call): read pending events (short read transaction) → insert and commit in the audit database → only then delete exactly the persisted events from the outbox. Delivery is at-least-once with idempotent insertion on `event_id`, not distributed exactly-once. A crash before the destination commit leaves everything pending; a crash after it re-delivers identical duplicates, which are ignored and then acknowledged (no duplicate rows, tested). The same `event_id` with different content is an integrity failure: the batch rolls back, nothing is overwritten or acknowledged. Failures (`destination_busy`, `destination_unavailable`, `destination_full`, `integrity_conflict`, `ledger_unavailable`) are recorded in `audit_state` (best effort) and counted in metrics; one attempt per drain, no retry loop, no provider call, no quota change.

The gateway drains at startup (the audit database is opened or created then; unsafe paths, foreign databases and unsupported schemas stop startup) and opportunistically just before a new reservation, at most once per `ZEROCOST_AUDIT_DRAIN_INTERVAL_SECONDS` (default 30), in a worker thread, with no quota transaction or provider call of that request in progress. There is no background worker. Drain failures never fail, retry or re-route a request.

**Identity limits:** `ledger_id` is random per ledger. A restored ledger backup re-delivers its old pending events as harmless duplicates, but audit history may then describe reservations the restored ledger no longer has. Two copies of one ledger used concurrently share a `ledger_id` and interleave in one history. There is no cryptographic tamper evidence: anyone who can write the files can alter history.

### Capacity, backpressure and mandatory reconciliation

`ZEROCOST_AUDIT_OUTBOX_MAX_EVENTS` (default 10,000; 100–1,000,000) bounds pending events. Each unfinished reservation still owes a bounded number of mandatory events (its claim: RESERVED 4, DISPATCHED 3, UNKNOWN 2 or 1). `reserve` admits new work only while `pending + claims + 5 <= capacity` and otherwise raises `audit_backpressure` (503) before any insert or dispatch. Virtual routing does not fall back on it, and it is never retried. Mandatory transitions (dispatch, release, expiry, reconciliation, orphan recovery, the manual marker clear) are never refused, because their events were claimed at admission. So already accepted work always reconciles, even with the destination down, and the outbox stays within the capacity. Operational pruning is deferred when there is no free room (old rows are already outside every window). Coverage events are explicit operator actions and may exceed the capacity by one event each.

Claims cover every terminal path (tested as an invariant: `pending + claims` never grows except by at most 5 at admission):

| Path from admission | Events after `reservation_created` | Claim |
| --- | --- | --- |
| released before dispatch, or lease expiry (in `reserve` or startup `recover`) | 1 | 4 |
| dispatch → COMMITTED (normal completion) | 2 | 4 |
| dispatch → UNKNOWN (timeout, cancellation, missing usage, or orphan found by `recover`) → manual marker clear → late COMMITTED | 4 | 4 |

Repeated idempotent calls (a second `release`, `finish` or `recover`, a second marker clear) record nothing. The only transition not claimed is a repeated `finish` with usage still missing on an UNKNOWN reservation (UNKNOWN → UNKNOWN); it reconciles nothing, so it is refused (rolled back, ledger unchanged) when it does not fit. Lowering the capacity while reservations are outstanding only refuses new admissions and defers pruning; claimed events of accepted work are still recorded, so the outbox may stay above the new capacity until delivery.

### Audit database, retention and coverage

Its own SQLite file (`application_id` "ZCAU", `user_version` 1, STRICT tables, WAL, bounded lock waits), with the protected-storage filesystem rules: absolute canonical `*.sqlite3` path, no symlink, owner-only directory (0700) and files (0600), checked and never repaired. Foreign databases (a quota ledger, protected storage, anything else) and newer schemas are refused; nothing is ever reset.

- **Capacity:** `ZEROCOST_AUDIT_MAX_EVENTS` (default 1,000,000; 1,000–100,000,000) bounds rows; a full destination stops delivery (`destination_full`, nothing acknowledged, events stay pending, then backpressure once the outbox fills), and unexpired history is never deleted to make room.
- **Logical versus physical capacity:** both limits count events, not bytes. Disk use is the SQLite pages plus the WAL and freelist of each file. If the disk or filesystem fails, the audit database refuses writes (delivery fails, events stay pending). If the *quota ledger* itself cannot write, nothing is guaranteed: reservations, reconciliation and capture all fail closed together (`quota_unavailable`), as before M08.2.
- **Retention:** `ZEROCOST_AUDIT_RETENTION_DAYS` (default 30; 1–3650). An event expires at `max(occurred, delivered) + retention` and is removed only by the explicit `cleanup` command (schedule it if needed). Coverage boundary events are never removed, and the latest removed `occurred` time is recorded (`history_removed_through`). An event delivered after its own retention period is flagged `late` and kept one full period. Pending outbox events are never removed by any cleanup.
- **Size:** each event is small (bounded by the number of limits of one reservation). `status` reports logical bytes and physical file bytes; the physical file (pages, WAL, freelist) is larger and does not shrink without a manual `VACUUM`.
- **Coverage:** `status` (`coverage`) and the first line of `export` list the recorded periods (ledger, epoch, start, end, whether the end was complete, whether it follows a gap) and the retention boundary; before the first period and between periods nothing was recorded. History starts at activation. Earlier transitions are not invented: `coverage_started` carries only a labelled snapshot of counts by state. A reservation created before activation and pruned under coverage gets an observed `reservation_pruned` event. Rows deleted before activation cannot be recovered.

### Operator CLI

`python -m zerocost_gateway.audit.admin` with the trusted environment (`ZEROCOST_QUOTA_DATABASE`, `ZEROCOST_AUDIT_DATABASE`, retention and capacity settings). It never creates a database and never loads provider or credential code.

- **Read-only (SQLite `mode=ro`):**
  - `status`: coverage, pending and claimed events, oldest pending age, last success and sanitized last failure, audit database aggregates;
  - `history` (newest first, at most 500, filters by reservation, kind and time);
  - `export` (JSON Lines: a first `{"record": "coverage"}` line, then at most 1,000,000 events, oldest first).
- **Mutating:**
  - `drain` (bounded by `--max-events`);
  - `cleanup` (dry run unless `--confirm`; expired events only);
  - `deactivate --confirm END_AUDIT_COVERAGE [--accept-uncovered-unknown]` (policy above; delivers `coverage_ended` immediately).

Read-only commands never create or migrate a database, never run quota recovery, cleanup or evidence renewal (no `QuotaRepository` is constructed), never change a reservation and never call a provider (tested on a v4 ledger with an expired lease and an orphaned dispatch: bytes and states unchanged).

Timestamps are UTC ISO 8601. Full diagnostics: M08.3 (`doctor`).

### Metrics

`zerocost_audit_events_delivered_total`, `zerocost_audit_delivery_failures_total{reason}`, `zerocost_audit_outbox_pending` (pending events observed after this process's last drain) and `zerocost_audit_backpressure_refusals_total`. These are process-local and observational, with no reservation ids, contents or paths. A metric is not audit history.

## M08.3 operator diagnostics and safe maintenance

Operator procedures, the JSON contract and the backup method are in [OPERATIONS](OPERATIONS.md). This section covers the design.

### Doctor

- **Entry point:** `python -m zerocost_gateway.doctor [--json] [--skip-integrity]` (`doctor.py`) is a thin CLI around `diagnostics/checks.py`. It builds `Settings` from the environment; a validation error becomes a `configuration.settings` ERROR that names the offending settings only, never their values.
- **Checks:** `run(settings, now=...)` evaluates five components in a fixed order: configuration, evidence, quota, storage, audit. Each component runs inside `_guarded`: a `GatewayError` becomes `<component>.unavailable` (ERROR), and any other exception becomes `<component>.internal_error` (ERROR, `internal_failure: true`, exit code 3) without its message. One failing component never hides the others.
- **Result:** every check has a status (OK, WARNING, ERROR, DISABLED, NOT_APPLICABLE, NOT_VERIFIED) and a basis (`local_fact`, `owner_attested`, `recorded_evidence`, `not_verified`). The summary status is the worst status present; NOT_VERIFIED, DISABLED and NOT_APPLICABLE never raise it above OK. Output is bounded (at most 64 targets and 32 limits per target are listed; the rest are counted).
- **Evidence:** registry targets are evaluated by the authoritative `security.guard.enforce_registry`; a legacy single target by `guard.enforce`. The doctor reuses the guard's decision and adds the validity window. It never renews evidence, and provider-side truth is always NOT_VERIFIED.

### Read-only interfaces

The doctor and the read-only `quotas.admin` commands use only these paths:

- **Quota ledger:** `QuotaRepository(read_only=True)` opens the file with SQLite `mode=ro` and skips initialization, recovery and pruning.
  - `inspect()` runs SELECT statements and an optional `PRAGMA quick_check`. It returns the schema, states, expired leases, held dispatch locks, cooldowns and a bounded list of unresolved rows.
  - `reservation(rid)` describes one reservation.
  - `lock_held(rid)` opens an existing execution-lock file and probes it with a non-blocking `flock`; it never creates the file.
- **Availability:** `manager_for(read_only=True)` with the repository clock pinned to the doctor's `now`. `_availability` gained presentation-only fields: `window`, plus `earliest_release_at` and `full_release_at` for rolling windows. They are computed from the same counted rows, and enforcement does not read them.
- **Protected storage:** `ProtectedStore(read_only=True)` uses `files.check_open_only`, which applies the path, ancestor, owner and mode checks but creates nothing. It opens with `mode=ro`, verifies the application id, version and key binding, runs `quick_check`, and refuses every write transaction (`StorageUnavailableError("read_only")`). Only statistics are read; nothing is decrypted.
- **Audit database:** the open-only `AuditStore` (read-only or `create=False`) now also uses `check_open_only`. This fixes an M08.2 gap: the read-only audit CLI accepted a group-accessible directory that the gateway refuses.

The doctor never constructs `QuotaManager` for writing, `AuditDelivery`, a provider adapter or a credential resolver, and imports no provider SDK or HTTP client (verified in a subprocess).

### Recovery

`python -m zerocost_gateway.quotas.admin` (`quotas/admin.py`):

- **Read-only commands:** `unresolved` and `preview` use the read-only repository. `preview` reports the operation, whether it is permitted, the refusal reason and the expected change.
- **`recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES`:** calls the existing M05 `recover_orphaned_dispatches` path. Expired-lease DISPATCHED reservations become UNKNOWN with conservative charges.
- **`release-slot --reservation ID --confirm CONFIRMED_TERMINAL_PROVIDER_REQUEST`:** calls `QuotaRepository.release_concurrent_marker`, which in one `BEGIN IMMEDIATE` transaction:
  - revalidates the reservation (exists, UNKNOWN, holds a concurrent slot, no live gateway work);
  - takes the reservation's execution lock without blocking (a held lock means `in_progress`);
  - clears `inflight` with a guarded `UPDATE` (rowcount must be 1).

  The state, charges and window membership are unchanged: the conservative UNKNOWN accounting stays until the window releases it. On a v5 ledger with active coverage, the M08.2 trigger records the change as `concurrent_marker_cleared`. Concurrent attempts succeed exactly once. Refusals raise `QuotaRecoveryRefused` (HTTP-style 409, enumerated reasons) and change nothing.
- **Writers:** both writing commands refuse a missing ledger and any schema other than 4 or 5. They never migrate.

## M08.4 reliability boundaries

M08.4 changed no production code. It verified, with actual process interruption where relevant, the failure boundaries below. Details and the acceptance matrix are in [M08_4_VALIDATION_REPORT](milestones/M08_4_VALIDATION_REPORT.md).

- **Ledger clock:** `_time` is the only writer of `metadata.last_time`.
  - Write transactions sample the clock after `BEGIN IMMEDIATE`. Read transactions establish their snapshot before the clock read.
  - A clock behind the last committed time is refused (`QuotaPersistenceError`, HTTP 503) at every operation, also after restart.
  - A refusal before dispatch makes no provider call. The reservation stays RESERVED until its lease expires, then becomes EXPIRED without charge.
  - A refusal at reconciliation leaves the attempt DISPATCHED. Admission recovery later makes it UNKNOWN with its estimate charged.
  - Detection is relative to the last committed time.
- **Process death:** every lifecycle point has a defined, conservative state.

  | Death point | State |
  |---|---|
  | Before dispatch | RESERVED |
  | At the provider, or before reconciliation | DISPATCHED, then UNKNOWN with the slot kept |
  | After reconciliation | COMMITTED |

  The OS releases the execution lock, and the next admission (or `quotas.admin recover-orphans`) recovers the orphan. Nothing is retried.
- **Recovery locking:** `release_concurrent_marker` holds the ledger write lock from validation to commit. Startup, admission and dispatch wait for it (bounded) and cannot interleave. A killed recovery changes nothing.
- **Audit capacity:** permanent coverage markers count toward `ZEROCOST_AUDIT_MAX_EVENTS`. When they fill the destination, delivery stops (`destination_full`) and backpressure follows. Nothing is deleted.
- **Test harness:** `tests/conftest.py::host_clock_steps_isolated` gives in-process tests that use the *default* ledger clock a non-decreasing wall clock, so a host NTP step cannot fail tests that are not about clocks. Production keeps `utc_now`, and clock tests inject their own clocks.
