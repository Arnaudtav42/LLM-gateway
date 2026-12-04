# Architecture

## Current implementation and target

The modular monolith implements authenticated completions, a provider registry, scoped SQLite quota accounting, bounded routing and per-attempt security enforcement. M06 adds offline-verified agent paths for explicitly configured compatible Groq and OpenRouter models and text streaming for all three adapters. Owner-reported live evidence (M06-V, 2026-12-04) covers only the scoped v0.1.0 matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md); other paths, including Gemini and OpenRouter streaming and OpenRouter tools, remain live-unverified or deferred. M07.1 implements execution-mode selection and the deterministic offline MOCK engine (see [M07.1 execution modes](#m071-execution-modes-and-deterministic-mock)); Cloudflare, cache and record/replay remain planned. Model eligibility, pricing, availability and account limits require current verification before live use. The diagrams and domain descriptions below include target design; milestone updates distinguish implemented behavior.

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

Each fallback attempt repeats authorization, quota reservation and Zero Cost Guard checks. Do not retry or switch provider after any streaming response has been partially delivered. MOCK returns deterministic synthetic data and REPLAY returns an existing recording, both with no external network; missing recordings are explicit errors and neither falls back to LIVE. RECORD invokes an authorized live request and stores a response only by explicit opt-in. LIVE invokes an authorized external request. Cache/replay hits must still respect authentication, authorization, privacy, and request matching. M07.1 implements MOCK and the explicit refusal of REPLAY and RECORD; recording, replay storage and cache are unimplemented.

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

## M07.1 execution modes and deterministic mock

`ZEROCOST_EXECUTION_MODE` is trusted operator configuration (`security/modes.py`). No header, body field, tool argument, prompt or alias can select or change it: unknown body fields fail validation, and mode headers are ignored.

| Mode | Implemented behaviour (M07.1) | Never |
| --- | --- | --- |
| `mock` (default) | Deterministic synthetic responses for the fixed scenario aliases. `/v1/models` lists only those aliases. A configured live alias returns 403 `zero_cost_policy` (`dispatch_denied`); any other alias returns 404. | Provider adapter, HTTP client, DNS, credential lookup, quota database or reservation, cooldown, routing statistic, evidence check |
| `replay`, `record` | `/v1/models` and every completion return 501 `execution_mode_unavailable` until M07.3. | Fallback to `mock` or `live`, credential, dispatch, persistence |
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
