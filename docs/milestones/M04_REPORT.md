# M04 — Smart Routing & Automatic Fallback

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

## 1. Executive summary

**Status: READY_FOR_REVIEW** for the offline implementation, pending project-owner review. Explicit virtual aliases now use deterministic security- and quota-aware routing, and bounded fallback after an explicitly permitted provider 429. Ambiguous failures never cause a second dispatch. No M04 live inference or real-provider routing verification was performed. Earlier milestones and the proposed license have not been formally approved by inference.

## 2. Initial repository state

All project files were untracked in the supplied Git workspace, which has no baseline commit. Existing files and owner-local configuration were preserved. No owner credential or secret file was accessed. No commit or push was made.

## 3. M03 baseline validation

Before M04 changes, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q` and `docker compose config` passed; **172 tests passed**. Prior Groq live success remains owner-reported M01 evidence; post-M03 and M04 live behavior was not verified. This prompt authorized M04 without formal validation of prior milestones.

## 4. Files created

`src/zerocost_gateway/routing/{models,planner,scoring}.py`, `tests/unit/test_routing.py`, `docs/M04_ROUTING.md`, `docs/decisions/008-deterministic-routing.md` and `docs/milestones/M04_REPORT.md`.

## 5. Files modified

`config/gateway.example.yaml`, `README.md`, `docs/{ARCHITECTURE,REQUIREMENTS,ROADMAP,SECURITY,TESTING,M02_CONFIGURATION}.md`, `docs/milestones/M03_REPORT.md`, `src/zerocost_gateway/cli.py`, `src/zerocost_gateway/config/registry.py`, `src/zerocost_gateway/core/service.py`, `src/zerocost_gateway/domain/errors.py`, `src/zerocost_gateway/quotas/{manager,repository}.py`, `tests/unit/test_quotas.py` and `tests/integration/test_registry_providers.py`. Git reports all files untracked; this distinction comes from the initial filesystem inspection.

## 6. Routing architecture

A framework-independent planner discovers only explicitly configured targets, applies mandatory security, capability and quota checks, scores eligible candidates deterministically, and returns a ranked decision. The existing completion service obtains a fresh M03 reservation, rechecks authorization and quota policy, records dispatch, invokes one provider and reconciles each attempt. No separate quota-accounting implementation, external LLM, routing framework, retry loop or distributed service was introduced.

## 7. Virtual alias schema

Typed `routing_profiles` and `virtual_models` define unique public aliases, explicit target IDs, strategy, bounded candidate/attempt budgets, deadline, optional weights and separately authorized independent target pairs. Duplicate IDs/targets, unknown references, physical-alias collisions, recursive references, invalid weights and invalid budgets are rejected. The example profiles and aliases remain disabled and synthetic.

## 8. Candidate discovery

A virtual alias considers only its configured target list, in configuration order up to the evaluation cap. A physical alias still resolves to exactly one physical target and never automatically substitutes another. Disabled virtual aliases and unknown aliases fail safely.

## 9. Mandatory filtering

Each candidate passes the existing target-specific Zero Cost Guard before scoring, including account/project/credential authorization, billing evidence, expiry and local-owner restrictions. The planner checks upstream and gateway text support, supported generation parameters, known context window and output bounds, and advisory M03 quota/cooldown availability. No unrelated provider credentials are resolved during candidate evaluation. The selected credential is resolved only after reservation. Authorization and quota policy are checked again after any dispatch lock wait and before the provider call.

## 10. Scoring strategies

`balanced`, `latency`, `quality` and `quota_preserving` use a normalized weighted average of configured priority, the most restrictive quota headroom, observed latency, observed reliability and configured quality preference. Missing latency and quality are neutral 0.5; reliability uses `(success+1)/(success+failure+2)`. Default weights and formulas are in [routing setup](../M04_ROUTING.md). Invalid, negative, nonfinite or all-zero weights are rejected. Ties are stable by public physical alias and target ID. Quality is an operator preference, not an invented benchmark; scores cannot override exclusions.

## 11. Atomic selection

Quota snapshots are advisory. Each selected candidate obtains a unique atomic M03 reservation and unique attempt ID. Scope and target cooldowns are checked in the same SQLite transaction that marks dispatch; authorization and quota policy are rechecked after the transaction wait. A lost reservation or pre-dispatch candidate failure can move to another explicitly configured candidate without counting a provider attempt. No database transaction is held during provider I/O.

## 12. Fallback decision matrix

| Condition | Behavior |
| --- | --- |
| Local quota/cooldown rejection, reservation race | Consider another eligible candidate; no external attempt counted. |
| Credential or authorization failure before dispatch | Release the undispatched reservation and consider another candidate. |
| Confirmed provider 429 | Conservatively reconcile; allow another attempt only when profile fallback is enabled and each failed/alternative pair is explicitly owner-asserted independent, with different provider/account IDs and disjoint configured scopes. |
| Provider auth failure, 5xx, timeout or malformed response | Stop; no automatic second dispatch. |
| Client cancellation, deadline, persistence or reconciliation failure | Stop; retain conservative accounting and never automatically dispatch again. |
| Zero-cost policy failure | Exclude or stop; never permit paid execution. |

Same-provider credential rotation is never used for 429 fallback. The owner assertion and local scope IDs do not independently prove real provider or aggregator-upstream independence.

## 13. Attempt budgets and deadlines

Profiles default to two actual provider attempts; the validated hard maximum is three. Candidate evaluations default to 16 and are capped at 32. The total deadline uses monotonic time and is checked before dispatch and again before provider invocation; the existing adapter timeout remains in force. A deadline expiring after durable dispatch but before network invocation leaves conservative UNKNOWN accounting. Cancellation does not trigger a fallback. There is no recursive fallback or hidden SDK retry.

## 14. Cooldown handling

M03 provider/account/project/shared-scope cooldowns remain enforced. M04 adds persistent target-specific cooldowns and an additive SQLite schema migration to version 2. Scope and target cooldowns are rechecked atomically with dispatch. A test confirms target-specific cooldown does not invent an independent scope cooldown; shared quotas are still honored. Cooldowns survive service restart. Missing or ambiguous upstream reset information does not increase local capacity.

## 15. Quota reconciliation

Every dispatched attempt has its own reservation. A 429 is marked UNKNOWN and remains conservatively charged under the M03 policy; a successful fallback is reconciled independently. Provider timeout, malformed responses, cancellation and reconciliation failure do not release uncertain consumption or initiate another call. SQLite's existing WAL, foreign keys, locks and storage remain in use.

## 16. Local routing statistics

A bounded process-local store records observed provider successes/failures and EWMA latency (alpha 0.2); counts are capped at 1000 per category per target and at most 1024 targets are retained. Local quota rejection does not count as provider failure. No prompts, responses, credentials or automatic quality benchmarks are stored. Statistics reset on restart and do not claim authoritative provider reliability.

## 17. Routing inspection CLI

`python -m zerocost_gateway.cli routing inspect <virtual-alias> --max-tokens 16` prints public aliases, sanitized exclusions, local quota headroom/cooldowns, scoring components and predicted ranking. It uses a read-only database connection, performs no reservation or inference, resolves no credentials, and cannot guarantee later availability. A separate CLI process uses cold-start in-memory statistics. `--owner-local` is an inspection-only simulation, not live authorization.

## 18. Legacy compatibility

The M01 legacy physical workflow remains in place and shares the M03 quota service. Virtual routing requires registry configuration. Existing separate authorization/guard branches remain a documented compatibility debt; neither bypasses quota reservation, dispatch tracking or reconciliation. Model-list and response compatibility are preserved. For a virtual request, response `model` is the selected **physical public alias**, not a private account or credential ID.

## 19. Security considerations

All targets must remain explicitly authorized and independently verified for free eligibility, actual quota scopes and effective provider-side billing controls. Configured pair independence and token/context estimates are operator assertions, not provider proof. No provider credentials are logged, included in routing diagnostics, or inspected for unrelated candidates. Existing dependency residual risks remain. M04 does not guarantee no external billing, provider availability or authoritative quota synchronization.

## 20. Tests added

Added virtual alias and profile validation; guard, context and parameter filtering; scoring and missing-data behavior; atomic reservation races; explicit independent fallback and same-provider exclusion; timeout, cancellation, deadline, persistence and authorization failure behavior; read-only CLI confidentiality; OpenAI SDK compatibility; concurrent shared-quota routing; schema migration; target cooldowns; and SQLite clock-snapshot ordering. Existing M00–M03 assertions remain. The synthetic three-target test exhausts the first target, receives a 429 from the second, and returns the third target's completion; reservation states are COMMITTED, UNKNOWN and COMMITTED. Its timeout variant verifies no fallback.

## 21. Actual commands executed

- M03 baseline: `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q`, `docker compose config`.
- `.venv-local/bin/ruff format ...`, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, targeted routing/quota tests and full `.venv-local/bin/pytest -v` / `-q`.
- `UV_PROJECT_ENVIRONMENT=.venv-local UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv-v1/bin/uv sync --locked --offline --all-groups`.
- Ten repeated runs of the multi-provider concurrency, virtual shared-quota concurrency, authorized 429 fallback and ambiguous-timeout tests; five additional repeated runs after the final authorization recheck.
- `docker compose config`, `docker compose build`, and two `docker run --rm --network none` executions sharing a uniquely named temporary volume and mounting the disabled example registry read-only. The temporary volume was removed after testing.
- An intermediate full test run exposed an intermittent `quota_persistence` 503 in the pre-existing concurrent multi-provider test; repeated execution reproduced it. The SQLite read-snapshot/clock ordering was corrected and regression tested. Initial new test runs also failed because imports had been removed before the tests were added; imports were restored. Intermediate Ruff formatting errors were corrected. A Docker rebuild failed on a PyPI DNS lookup for the pinned LiteLLM wheel; a subsequent retry succeeded. No failures are hidden by the final results below.

## 22. Actual test results

M03 baseline: **172 passed**. Final full offline suite: **204 passed**; Ruff lint and formatting passed. Locked offline sync resolved 74 project/package entries and checked 72 installed packages. The primary pytest process blocks socket connections and DNS; the existing crash-recovery subprocess performs local accounting only. No provider credentials or live inference were used.

## 23. Concurrency results

The virtual shared-scope API test sends 20 simultaneous requests against capacity five: **5 return 200**, **15 return 429**, and the fake provider is called exactly five times. The three-target synthetic test makes exactly two provider attempts after the first target is locally exhausted; each has its own reservation. The ambiguous-timeout variant makes one provider attempt and no fallback. These scenarios and the pre-existing multi-provider concurrency test passed ten consecutive runs, with five further passes after the final authorization recheck.

## 24. Docker validation

`docker compose config` passed. The first final image build attempt failed because the PyPI hostname could not be resolved; the retry completed with locked dependencies. Two successive `--network none` containers shared a temporary named quota volume: UID **10001** created a reservation, and UID **10001** in the replacement container read **one persisted reservation** with SQLite schema **2**. The disabled example registry loaded; health and version returned expected responses and unauthenticated model listing returned **401**. No live provider request was performed.

## 25. Specification deviations

1. Provider 429 fallback is more restrictive than the broadest permitted design: it requires different providers/accounts, disjoint configured scopes and explicit owner-asserted independent target pairs. Same-provider independent accounts are not automatically used after 429.
2. Provider authentication errors and 5xx never trigger fallback; no provider-specific safe post-dispatch semantics are assumed. Ambiguous outcomes stop immediately.
3. Statistics are bounded and process-local rather than persisted; the read-only CLI starts with neutral observations. Context estimates are approximate and cannot prove an upper bound.
4. Organization quota scopes still require explicit association where M03 cannot infer them; the legacy and registry guard branches remain separate. Provider-side quota, identity, billing and true pair independence are not independently synchronized.

## 26. Acceptance criteria matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| M00–M03 regressions and full offline suite | PASS | 204 tests; baseline 172 passed. |
| Explicit virtual aliases and deterministic strategies | PASS | Typed validation, strategy, tie-breaking and synthetic API tests. |
| Security/capability/quota filtering and non-overridable scoring | PASS | Guard, context, parameters, quota and invalid-weight tests. |
| Shared quotas, atomic reservation and races | PASS | 20-request shared-scope test, reservation-race and final cooldown tests. |
| Bounded fallback, independent reservations and no ambiguous duplicate dispatch | PASS | Three-target 429 success, timeout, cancellation, persistence and attempt-budget tests. |
| Provider and target cooldowns | PASS | Persistent scope and target cooldown checks, restart and transaction tests. |
| Physical aliases, legacy path and OpenAI SDK | PASS | Existing regressions and virtual SDK test. |
| Read-only sanitized routing inspection | PASS | Synthetic CLI test checks unchanged accounting and absence of internal identifiers. |
| Ruff and locked offline dependency installation | PASS | Final checks succeeded; no dependencies changed. |
| Docker build, non-root and persistent storage | PASS | Build retry and two isolated UID 10001 containers. |
| Documentation, ADR and M04 report | PASS | Updated architecture, security, testing, roadmap, examples and owner guide. |
| M05–M09 remain TODO | PASS | Roadmap unchanged for later milestones. |
| Real-provider routing and provider-side quota/billing | NOT VERIFIED | No M04 live inference or account inspection was performed. |
| Hosted CI, formal milestone validation and license approval | NOT VERIFIED | No hosted CI or owner validation was inferred. |

## 27. Known limitations

No authoritative provider quota synchronization, hot reload, distributed coordination, streaming, tools, automatic quality benchmarking or live M04 verification. Local context/token estimates are approximate. Process-local statistics reset on restart; CLI inspection uses cold statistics. Fallback requires an owner-asserted pair and cannot prove aggregator-upstream independence. Unknown concurrent slots may remain reserved. Provider availability, costs and quotas can change independently of local configuration.

## 28. Exact owner configuration instructions

See [M04 routing setup](../M04_ROUTING.md) for private registry profile and virtual-alias fields, scoring weights, independently verified target pairs, attempt/deadline limits, physical response-model semantics, and the exact read-only inspection command. Complete [M03 quota setup](../M03_QUOTAS.md) and independently verify each target's billing and eligibility first. Checked-in examples remain disabled; no credentials are needed for review.

## 29. Recommendations for M05

Wait for explicit project-owner review and validation of M04. Then strengthen the Zero Cost Guard and provider-side evidence handling without relaxing per-attempt authorization, local quota reservation, conservative ambiguous-consumption handling or bounded fallback. Keep real-provider routing unverified until separately authorized and evidenced. Do not infer formal owner or license approval.
