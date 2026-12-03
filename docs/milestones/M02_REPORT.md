# M02 — Provider Registry & Credential Management

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

## 1. Executive summary

**Status: READY_FOR_REVIEW**, for the offline implementation. Explicit, configuration-driven targets now support Groq, Gemini Developer API and OpenRouter. No M02 live inference was executed. Gemini and OpenRouter live behavior remains **NOT VERIFIED**; local controls and owner assertions do not guarantee provider billing behavior. M00, M01 and M02 have not been formally marked VALIDATED. The proposed license remains unconfirmed.

## 2. Initial repository state

All repository files were untracked in the supplied Git workspace; there were no tracked changes to distinguish. Existing files and local owner configuration were preserved. Owner secret files were not read. No commit or push was made.

## 3. Previous milestone baseline

Before implementation, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q` and `docker compose config` passed; pytest reported **95 passed**. No live inference was performed for baseline validation. The owner had technically reviewed M00 and M01; formal milestone validation was not inferred.

## 4. Owner-confirmed M01 live inference evidence

The owner reports that the localhost Groq smoke test returned HTTP 200 and, after dashboard reporting delay, appeared in the Groq usage dashboard. This is owner-reported, not independently observed by the assistant. Response content, latency and token usage were not supplied. The M01 implementation and validation reports record this later evidence separately from their historical snapshots.

## 5. Files created

`config/gateway.example.yaml`, `docs/M02_CONFIGURATION.md`, `docs/milestones/M02_REPORT.md`, `src/zerocost_gateway/config/registry.py`, `src/zerocost_gateway/credentials/manager.py`, `src/zerocost_gateway/providers/factory.py`, `src/zerocost_gateway/providers/http_adapter.py`, `tests/unit/test_registry.py`, and `tests/integration/test_registry_providers.py`.

## 6. Files modified

`.env.example`, `.gitignore`, `README.md`, `pyproject.toml`, `uv.lock`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`, `docs/milestones/M01_REPORT.md`, `docs/milestones/M01_VALIDATION_REPORT.md`, `examples/smoke_groq.py`, `src/zerocost_gateway/core/service.py`, `src/zerocost_gateway/main.py`, `src/zerocost_gateway/security/guard.py`, `src/zerocost_gateway/settings.py`, `tests/conftest.py`, and `tests/unit/test_smoke_preparation.py`. Git reports all files as untracked because no baseline commit exists; the distinction here is from the initial filesystem inspection.

## 7. Registry architecture

Frozen typed definitions and read-only indexes are constructed at startup. A unique public alias resolves directly to one target and its provider, account, optional project, model, credential and scopes. The existing completion service orchestrates a guard, late secret resolution and one adapter call. There is no selection, fallback or hot reload.

## 8. Configuration schema

Safe YAML rejects duplicate keys, unknown fields, oversized files, malformed metadata, duplicate IDs and aliases, and mismatched or unknown references. Disabled example configuration contains no evidence or real credentials. `ZEROCOST_REGISTRY_FILE` opts in; without it the existing static environment configuration is retained. Errors are sanitized. The owner guide documents each security field and restart behavior.

## 9. Credential management

The manager uses only the target's configured environment reference, checks its enabled and account/project authorization relationships, rejects invalid/missing/placeholder values using the existing resolver, and returns a masked secret for the adapter. Credential references are excluded from model serialization and repr. No credentials were accessed or recorded during implementation. Secrets must never be stored in YAML.

## 10. Multi-account support

Multiple authorized accounts, projects, credentials and models are represented by explicit IDs. Cross-account, cross-project and cross-provider relationships are rejected. The configuration remains a static local snapshot and does not create external resources.

## 11. Quota scope representation

Provider, organization, account, project, credential, model and shared-model-group references are represented; a target can have multiple scopes and several targets can share a scope. Relationships are checked. No counters, reservations, scheduling or independent quota assumptions are implemented.

## 12. Provider integrations

Groq retains the LiteLLM adapter and explicit Groq endpoint. Gemini and OpenRouter use direct HTTPX adapters behind the same provider interface. They use fixed official endpoints, explicit models and credentials, a bounded timeout, disabled redirects/proxy discovery/transport retries, normalized outputs and sanitized errors. OpenRouter requires one full upstream endpoint slug, disables fallbacks, requires requested parameters and sets a zero prompt/completion price ceiling; automatic models and BYOK are disallowed by policy. Provider-side adherence is not independently verified. Gemini API keys use the Developer API, not Vertex.

## 13. Credential isolation controls

Secret values are scoped to a call and not stored in registry objects or logged. Tests issue concurrent synthetic requests across providers and two credentials for one account, checking the precise destination, model, Bearer value and total number of outbound attempts. There is no process-global credential mutation or implicit cloud credential discovery by the new adapters.

## 14. Zero Cost Guard changes

The registry guard checks live settings and policies, enabled/authorized components, per-target provider/account/project/credential/model evidence, official documentation host, expiry, free eligibility, billing protection, bounded output and verified zero-price metadata. Owner attestation remains limited to the special local launcher and a loopback request, a free account with no registered payment method, explicit authorization and at most 24 hours. OpenRouter also requires evidence tied to the selected upstream and BYOK-disabled assertion. Assertions are operator-provided and not independent proof; no stale evidence is renewed automatically. The M01 guard remains intact for the legacy environment configuration.

## 15. Smoke client improvements

`examples/smoke_groq.py --model ALIAS` sends one bounded local request only when explicitly confirmed, validates the response, and prints status, alias, text, real usage if available and duration. It does not print raw errors, headers or keys. No smoke client was run during M02.

## 16. Backward compatibility

Omitting `ZEROCOST_REGISTRY_FILE` preserves the legacy M01 static target and owner-local launcher workflow. The separate configuration/guard branches use the same service and public API; no evidence is copied to the registry or other accounts. This is a deliberate deviation from a single internal registry representation, preserving validated legacy semantics at the cost of maintaining two guard paths. Both paths remain covered by regression tests.

## 17. Dependencies changed

PyYAML is now an explicit direct dependency, constrained to `>=6.0.2,<7`; version 6.0.4 was already present transitively in the existing lockfile. No new distribution or major upgrade was required. `uv.lock` was updated; LiteLLM remains pinned at 1.111.1. The existing dependency security review and documented residual Debian risks remain applicable; this is not a new complete audit. SafeLoader is used instead of arbitrary Python object construction.

## 18. Tests added

Registry schema, aliases, duplicate and cross-account/provider references, multiple accounts/projects/models/credentials, overlapping scopes, evidence mismatch/expiry/local policy and denied-call tests; mocked provider success/failure/redirect/timeout, exact endpoint and credential, concurrent credential isolation, one-attempt behavior, OpenAI SDK compatibility, and smoke response/output checks. Existing M00/M01 assertions remain in place. The autouse fixture blocks external socket connections and DNS.

## 19. Commands actually executed

- Baseline `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q`, `docker compose config`.
- `uv lock` and `uv sync --locked --all-groups` using the prepared uv executable and local environment; an initial offline lock attempt failed because required resolver metadata was not cached, and an authorized network-enabled resolution then succeeded. `UV_PROJECT_ENVIRONMENT=.venv-local UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv-v1/bin/uv sync --locked --offline --all-groups` subsequently passed.
- `.venv-local/bin/ruff format .`, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -v` and `.venv-local/bin/pytest -q`; selected new tests were also run separately.
- `docker compose build`; `docker run --rm --network none` with the disabled example registry mounted read-only and an in-container Python probe for runtime UID, health, version and unauthenticated model listing.

## 20. Actual test results

Baseline: **95 passed**. An intermediate full run reported five failures caused by an incorrect new test invocation of the service; the tests were corrected to pass the local-context flag to the method, and the final full offline run reported **147 passed**. Ruff lint and format checks passed (final checks are repeated after report generation). Locked offline sync passed, resolving 74 project/package entries and checking 72 installed packages. No provider credentials or live provider access were used.

## 21. Docker validation

Compose configuration and final image build passed, including locked dependency installation with the pinned image uv. The final image was run with `--network none`, mounted disabled registry, and no credentials. Runtime UID was **10001**, health returned the expected `ok` response, version returned `0.1.0`, and unauthenticated model listing returned **401**. A live provider or fake-inference container call was not made; the inference path is covered by offline ASGI/mock-transport tests.

## 22. Official provider documentation sources

Reviewed 2026-12-01: [Groq LiteLLM](https://console.groq.com/docs/litellm), [rate limits](https://console.groq.com/docs/rate-limits), [billing](https://console.groq.com/docs/billing-faqs); [Gemini API](https://ai.google.dev/gemini-api/docs), [pricing](https://ai.google.dev/gemini-api/docs/pricing), [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits), [LiteLLM Gemini](https://docs.litellm.ai/docs/providers/gemini); [OpenRouter](https://openrouter.ai/docs), [pricing](https://openrouter.ai/pricing), [free models](https://openrouter.ai/collections/free-models), [provider selection](https://openrouter.ai/docs/guides/routing/provider-selection), [LiteLLM OpenRouter](https://docs.litellm.ai/docs/providers/openrouter). Availability, eligible pricing, account controls and data handling must be rechecked before live use.

## 23. Security considerations

Provider-side billing controls and current account/model eligibility are indispensable; local flags, zero values and a documentation URL are not independent proof. OpenRouter BYOK and upstream selection must be reviewed at the account and provider level. Gemini free-tier inputs/outputs may be used for service improvement; OpenRouter routes data to a selected upstream. Avoid sensitive prompts. Existing LiteLLM supply-chain and Debian residual risks remain in the previous dependency review. Local environment secrets are exposed to sufficiently privileged processes. No security certification is claimed.

## 24. Specification deviations

1. To preserve M01 behavior exactly, legacy configuration remains a second configuration/guard branch rather than being converted to a single internal registry. It shares the completion service and provider interface; this creates ongoing dual-path test and maintenance cost.
2. Gemini and OpenRouter use small direct HTTPX adapters rather than LiteLLM because explicit fixed endpoints and one-attempt transport are easier to constrain without implicit credential discovery or hidden SDK retries.
3. Organization scope entity IDs are opaque configuration aliases; no organization registry or independent external verification exists. Quota metadata is informational.

## 25. Acceptance criteria matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| M00/M01 regression and offline unit/integration tests | PASS | 147 full-suite tests, including earlier regressions; socket/DNS blocked. |
| Three provider adapters; Groq preserved | PASS | Registry plus concurrent mocked transport integration and existing LiteLLM tests. |
| Multiple accounts, projects, models and credentials | PASS | Typed schema and referential tests. |
| Explicit secret resolution and concurrent isolation | PASS | Secret manager and synthetic concurrent transport tests. |
| Shared and overlapping scope associations | PASS | Configuration and invalid association tests; no accounting. |
| Invalid configuration and target-specific guard fail closed | PASS | Sanitized loader and denied-call policy tests. |
| No automatic retry, routing or paid fallback | PASS | Mocked outbound attempt counts and OpenRouter restrictions; upstream behavior is not independently proven. |
| API compatibility and smoke client | PASS | OpenAI SDK/ASGI tests and bounded smoke-client tests. |
| Ruff and locked installation | PASS | Local checks and locked offline sync. |
| Docker configuration, build, non-root and local endpoints | PASS | Compose config, image build, isolated UID/endpoint probe. |
| Documentation and M02 report | PASS | Updated architecture, requirements, security, testing, roadmap and setup. |
| M03 and later remain TODO | PASS | Roadmap unchanged for later milestones. |
| Groq live verification | PASS | Owner-reported HTTP 200 and subsequent usage-dashboard entry; not independently observed. |
| Gemini and OpenRouter live verification | NOT VERIFIED | No live request authorized or executed during M02. |
| Hosted CI and external provider billing enforcement | NOT VERIFIED | No hosted CI or provider-account inspection performed. |
| Formal milestone and license approval | NOT VERIFIED | Owner approval was not inferred. |

## 26. Live verification status per provider

Groq: owner-confirmed earlier localhost request. Gemini and OpenRouter: implemented and offline transport tested, but not live verified and disabled in the illustrative configuration. No M02 live tests were run.

## 27. Known limitations

No quota enforcement, retries, automatic routing/fallback, credential rotation, dynamic discovery, database, streaming, tool calls or public mock mode. Registry changes require restart. Free eligibility and billing protection can change at the provider; the gateway cannot independently verify or guarantee them. OpenRouter pricing controls and BYOK assertions rely on provider behavior and accurate owner evidence. No configured test proves real provider model availability or account eligibility.

## 28. Exact owner setup instructions

See [M02 configuration and owner-only commands](../M02_CONFIGURATION.md), including exact clean-shell secret entry, registry variables, loopback launcher, explicit-alias smoke invocation and cleanup. The existing M01 `.env.owner-local` procedure remains available in the [M01 validation report](M01_VALIDATION_REPORT.md) when the registry variable is unset. Do not copy evidence to another target or run a smoke test with unverified billing protection.

## 29. Recommendations for M03

After explicit owner review and validation of M02, design provider-defined overlapping quota limits, atomic reservations and reconciliation under concurrency, retaining fail-closed authorization and the existing explicit-target behavior. Keep Gemini and OpenRouter disabled until independently authorized and verified by the owner. Do not infer milestone or license approval.
