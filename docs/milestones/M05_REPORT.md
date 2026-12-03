# M05 — Zero Cost Security Enforcement report

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

## 1. Executive summary

**Status: READY_FOR_REVIEW**, subject to owner review; not VALIDATED. M05 hardens the existing gateway's authorization, quota reservation and dispatch boundaries. The full clean-environment offline suite passes, as do repeated focused security tests, Ruff and isolated Docker checks. M05 did not execute live inference and does not certify external billing or security. M06–M09 remain TODO.

## 2. M04 baseline validation

Before M05 changes, the local baseline passed Ruff lint and formatting, `pytest -q` (**204 passed**), and `docker compose config`. The repository had no baseline commit: project files appeared as untracked. Existing files and unrelated owner-local configuration were preserved; no owner API keys were accessed. The 204-test baseline is a local observation, not formal validation of M04.

## 3. Files created

- `src/zerocost_gateway/security/dispatch.py`
- `tests/unit/test_security_m05.py`
- `docs/M05_SECURITY.md`
- `docs/decisions/009-bound-dispatch.md`
- `docs/milestones/M05_REPORT.md`

## 4. Files modified

- Security and dispatch: `src/zerocost_gateway/security/guard.py`, `security/credentials.py`, `core/service.py`, `domain/contracts.py`, `domain/errors.py`, `settings.py`, `cli.py`.
- Registry, quota and routing: `config/registry.py`, `quotas/models.py`, `quotas/manager.py`, `quotas/repository.py`, `routing/models.py`, `routing/planner.py`, under `src/zerocost_gateway/`.
- Providers: `src/zerocost_gateway/providers/http_adapter.py` and `providers/litellm_adapter.py`.
- Regression fixtures and tests: `tests/conftest.py`, `tests/unit/test_quotas.py`, `tests/unit/test_routing.py`, `tests/integration/test_registry_providers.py`.
- Documentation and examples: `.env.example`, `config/gateway.example.yaml`, `README.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`, `docs/M02_CONFIGURATION.md`, `docs/M03_QUOTAS.md`, `docs/M04_ROUTING.md`.

No application dependency was added or upgraded for M05.

## 5. Execution-path audit

The [execution-path matrix](../M05_SECURITY.md#execution-path-audit) covers legacy and registry physical targets, virtual aliases, 429 fallback, the owner smoke client, local inspection, injected test dependencies, and operational and inference endpoints. All public inference paths use the completion service's shared policy and bound-dispatch boundary. Programmatic direct adapter/repository calls are trusted internal interfaces, not HTTP interfaces; the local implementation is not an operating-system egress firewall.

## 6. Findings and severity classifications

These are engineering risk assessments of design gaps, not claims that an actual charge or exploit occurred.

| Severity | Finding | M05 response |
| --- | --- | --- |
| HIGH | Earlier quota reservations did not durably bind the logical request and exact configured target to dispatch. | Bind request, attempt, target, scopes and demand; check atomically at dispatch and reconciliation. |
| HIGH | Quota configuration drift could change policy or scope meaning around existing usage. | Pin and check policy, scope membership and target revisions; fail closed on drift. |
| HIGH | OpenRouter's documented per-request charge was not covered by prompt/completion ceilings alone. | Require verified zero `request_price` and send a zero per-request ceiling as well. |
| HIGH | Legacy verification could be ambiguous about evidence source, pricing and the target to which evidence applied. | Require explicit evidence source, pricing and context verification, and exact target associations. |
| MEDIUM | Physical targets needed the same capability/context checks as routing candidates. | Enforce supported parameters and verified bounds at the common boundary. |
| MEDIUM | Process-wide LiteLLM settings could influence outbound headers or a misdirected SDK request. | Restrict headers, exact destination, model, credentials and allowed body at the single-attempt transport. |

## 7. Security changes implemented

Shared target and capability checks run before reservation and again at dispatch after lock waits. Requests are revalidated and protected from in-process mutation using a transient digest; neither the digest nor prompts are persisted. Public schemas reject provider keys, destinations, header injection and unsupported features. Diagnostic reason categories are sanitized. [M05 security documentation](../M05_SECURITY.md) describes guarantees and assumptions.

## 8. Unified authorization status

Legacy and registry configuration normalize evidence into a common fail-closed evaluator. Owner-attested and independently provider-verified sources remain distinct; neither is independently authenticated by local configuration. Exact account, optional project, credential and model association, current timestamps, authorization, free eligibility and billing protection are required. Owner-attested execution retains the direct-loopback and no-forwarded-trust restrictions.

## 9. Dispatch enforcement architecture

The completion service validates the chosen target and request, obtains a quota reservation, resolves the explicit credential late, repeats authorization and request checks, and executes the atomic dispatch transition before one adapter invocation. Physical aliases, virtual targets and each allowed fallback pass through the same boundary. A programmatically injected provider remains a trusted test/integration dependency and cannot be selected by an HTTP client.

## 10. Reservation integrity

SQLite schema v3 associates reservations with a logical request, unique attempt, target fingerprint, scope and limit set, and demand. Dispatch verifies all of these, state, expiry, policy revisions and cooldowns in one transaction. Reconciliation checks the same binding and limit set. Reuse, expiry, release, incomplete bindings, changed demand or wrong target fail closed. Schema migration preserves v2 accounting; historical unbound entries cannot authorize target-bound service dispatch. First v3 use pins the current policies, so operators must check historical configuration before upgrading.

## 11. Billing evidence validation

Missing, expired, contradictory, mismatched or unverified evidence is denied. Legacy live use now requires explicit `owner_attested` or `provider_verified` source, verified pricing and context metadata and matching evidence identifiers. Owner assertions are not represented as provider-side independent proof. OpenRouter requires explicit zero request, prompt and completion price assertions plus the existing verified target-specific policy. These assertions and provider controls may become stale; the application cannot guarantee that an external provider will not charge.

## 12. Provider-specific policies

Groq retains its single-attempt LiteLLM transport. Gemini and OpenRouter use fixed official HTTPS endpoints through direct HTTPX adapters. No grounding, paid auxiliary features, arbitrary provider parameters or client-supplied headers are passed through. OpenRouter remains restricted to an explicitly configured upstream with fallback disabled, BYOK-disabled evidence and zero ceilings including per-request price. Reviewed 2026-12-01: [Groq LiteLLM](https://console.groq.com/docs/litellm), [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), [OpenRouter provider routing](https://openrouter.ai/docs/guides/routing/provider-selection). Provider interpretation remains an external dependency.

## 13. Credential isolation

Credentials are resolved by configured environment reference only, as late as practical, and are excluded from public responses, object representations and diagnostics. A secret reference cannot be assigned across different account/project boundaries. The software cannot detect identical secret values supplied through different environment variable names; operators must verify actual ownership and isolation.

## 14. Outbound network restrictions

Provider endpoints are fixed, TLS verification is explicit, and redirects and environment proxy discovery are disabled. The Groq transport validates the exact endpoint, bearer credential, allowed headers, model and permitted body, and rejects a second SDK attempt. Tests exercise SDK misdirection and underlying outbound-attempt counts with mocked transports. The pinned SDK is trusted local code; transport controls are not protection against a compromised runtime or host.

## 15. Fallback security

Only the existing explicitly configured M04 rate-limit fallback policy applies. Each permissible attempt has its own reservation and repeats authorization, evidence, capability, quota and cooldown checks. An unauthorized first-ranked target is excluded; evidence expiry before a subsequent attempt prevents dispatch. Ambiguous consumption, timeout and reconciliation failure do not trigger unauthorized fallback.

## 16. Legacy compatibility

Legacy and registry inputs continue to use one completion service and common authorization evaluator. The legacy `legacy` verification source no longer authorizes live inference. Migration requires reverified source, pricing and context metadata and target-specific evidence associations; optional project evidence must match. No private configuration was changed or automatically renewed. See the [migration guide](../M05_SECURITY.md#evidence-and-compatibility-migration) and example settings.

## 17. Security test traceability

The [requirement-to-test matrix](../M05_SECURITY.md#security-requirement-to-test-traceability) identifies representative tests for authentication, schema, evidence and locality, target/pricing binding, reservation integrity, pre-dispatch denial, request injection, network isolation, fallback, ambiguity, concurrency and secret handling.

## 18. Tests added

M05 adds unit and integration coverage for wrong/reused/expired/released/incomplete reservations, policy/scope/target drift, v2-to-v3 accounting preservation, legacy evidence binding, request mutation, physical capability checks, public parameter injection, adapter and endpoint misdirection, credential reference isolation, and secret-safe representations. Routing tests exercise unauthorized candidates, successful bound fallback, evidence expiry before fallback, uncertain outcomes and concurrent quotas. Existing assertions and earlier milestone regression tests remain in the suite.

## 19. Actual commands executed

- Baseline: `.venv-local/bin/ruff check .`; `.venv-local/bin/ruff format --check .`; `.venv-local/bin/pytest -q`; `docker compose config`.
- Reproducible installation: `UV_PROJECT_ENVIRONMENT=.venv-local UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv-v1/bin/uv sync --locked --offline --all-groups`.
- Final checks: `.venv-local/bin/ruff check .`; `.venv-local/bin/ruff format --check .`; `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q`.
- Focused security selection: five consecutive clean-environment pytest runs of concurrent credential/target isolation, shared quota concurrency, unauthorized target filtering, bound fallback, expired fallback evidence, ambiguous timeout, wrong-target zero-call denial and LiteLLM SDK misdirection.
- Container checks: `docker compose config`; `docker compose build`; isolated `docker run --network none` checks using a temporary named volume, synthetic configuration and two successive non-root containers. Temporary volume removed afterward.

No real provider inference was executed. Ruff initially reported one unformatted modified test; it was formatted and the final checks passed.

## 20. Actual test results

Final full suite: **245 passed in 4.97 seconds** in a clean environment. Focused security selection: **10 passed per run, five runs**. Ruff lint passed and the final format check reported **72 files already formatted**. Locked offline sync resolved 74 and checked 72 packages. Automated tests use offline provider fakes or mocked transports; the test setup blocks external socket/DNS access in the pytest process.

## 21. Docker validation

Compose configuration and image build passed. Two isolated `--network none` containers ran as UID 10001 against the same temporary volume: a synthetic bound reservation persisted across container replacement under schema v3, `/health` and `/version` responded correctly, and unauthenticated `/v1/models` returned 401. No provider credentials or real network calls were used. This validates local container behavior, not provider connectivity.

## 22. Specification deviations

- Legacy and registry configuration remain separate input adapters, but share the evaluator and dispatch service. The new legacy evidence/context requirements are a deliberately fail-closed compatibility change.
- The low-level quota repository retains unbound accounting-only operations for prior internal quota tests; an unbound reservation cannot authorize a target-bound completion-service dispatch. Direct programmatic adapter/repository access is trusted process code and is not a public route.
- `provider_verified` is an operator assertion of independently obtained evidence; the gateway cannot independently verify it. No provider-side evidence or charge guarantee is fabricated.
- No live inference or manual mutation of uncertain production reservations was performed.

## 23. Acceptance criteria matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| M04 regression tests and full offline suite | PASS | Baseline 204; final 245 tests. |
| Live execution paths audited; shared authorization and dispatch | PASS | [Path matrix](../M05_SECURITY.md#execution-path-audit), common boundary and security tests. |
| Valid reservation and no cross-attempt reuse; legacy/virtual/fallback protections | PASS | Bound-dispatch, drift, fallback and migration tests. |
| Expired/mismatched evidence and owner locality | PASS | Owner-attestation, target binding and fallback expiry tests. |
| Credential isolation, approved destinations, no hidden retries | PASS | Mocked outbound, concurrency and actual installed LiteLLM path tests. |
| Unsupported parameters and pre-dispatch denials | PASS | Schema, capability and zero-provider-invocation tests. |
| No unauthorized fallback after ambiguous failures; safe diagnostics | PASS | Timeout/reconciliation and sanitized diagnostic tests. |
| Focused security tests and Ruff | PASS | Five focused runs; lint and format checks. |
| Docker configuration and isolated operation | PASS | Compose config/build and two non-root offline containers. |
| Documentation/report complete; M06–M09 TODO | PASS | This report, referenced security guide and roadmap. |
| Real provider execution under M05 policy and external billing controls | NOT VERIFIED | No live test authorized or executed during M05; local assertions cannot prove provider behavior. |

## 24. Residual risks

External pricing, account eligibility, provider behavior and billing protection can change or be incorrectly attested. Local quota estimates do not account for other clients or prove provider quota independence. Runtime, dependencies, configuration and SQLite integrity are trusted. A compromised host, SDK or direct internal code path is outside the public HTTP boundary. Use local POSIX storage and stop old processes before schema upgrade; back up accounting and validate current configuration before revision pinning. UNKNOWN concurrent work may require independent provider evidence before an operator can safely clear a slot; correlation may be unavailable because provider request IDs are not persisted. See the [recovery procedure](../M05_SECURITY.md#manual-recovery-of-uncertain-concurrent-slots). Existing dependency-review residual risks remain applicable.

## 25. Recommendations for M06

Wait for the project owner to review and validate M05 before starting M06. Preserve the shared dispatch boundary, bound reservations, provider restrictions and fail-closed evidence semantics when introducing agent compatibility. Reverify provider/account/model terms and obtain explicit live-test authorization before any future live execution; do not treat this report as a billing or security certification.
