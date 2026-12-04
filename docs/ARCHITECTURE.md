# Architecture

## Current implementation and target

The modular monolith implements authenticated completions, a provider registry, scoped SQLite quota accounting, bounded routing and per-attempt security enforcement. M06 adds offline-verified agent paths for explicitly configured compatible Groq and OpenRouter models and text streaming for all three adapters. Owner-reported live evidence (M06-V, 2026-12-04) covers only the scoped v0.1.0 matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md); other paths, including Gemini and OpenRouter streaming and OpenRouter tools, remain live-unverified or deferred. Cloudflare, cache and record/replay remain planned. Model eligibility, pricing, availability and account limits require current verification before live use. The diagrams and domain descriptions below include target design; milestone updates distinguish implemented behavior.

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

Each fallback attempt repeats authorization, quota reservation and Zero Cost Guard checks. Do not retry or switch provider after any streaming response has been partially delivered. MOCK returns deterministic synthetic data and REPLAY returns an existing recording, both with no external network; missing recordings are explicit errors and neither falls back to LIVE. RECORD invokes an authorized live request and stores a response only by explicit opt-in. LIVE invokes an authorized external request. Cache/replay hits must still respect authentication, authorization, privacy, and request matching. These modes are unimplemented.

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

Groq retains the LiteLLM single-attempt handler. Gemini Developer API and OpenRouter use direct HTTPX adapters behind the same provider interface: explicit credentials and fixed official endpoints avoid implicit SDK discovery, provider routing and hidden retries. OpenRouter constrains a single explicit upstream, disables fallback, sets a zero price ceiling and requires target-specific evidence that BYOK is disabled. User-facing requests cannot supply any adapter parameters. All provider credentials remain server side; no external endpoint is client-controlled. See [configuration](M02_CONFIGURATION.md).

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
