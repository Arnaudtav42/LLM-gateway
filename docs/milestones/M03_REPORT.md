# M03 — Quota Management Engine

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

## 1. Executive summary

**Status: READY_FOR_REVIEW** for the locally tested implementation, pending project-owner review. Both registry and legacy live paths now require durable quota reservations. Quota values and source completeness remain operator assertions; local accounting does not establish provider-side remaining capacity or billing protection. No M03 live inference was executed. Only the owner may mark this or prior milestones VALIDATED; license approval remains pending.

## 2. Initial repository state

All project files were untracked in the supplied Git workspace, which has no baseline commit. M02 functionality and owner-local files were preserved. Owner secret files and actual credentials were not read. No commit or push occurred.

## 3. M02 baseline validation

Before M03 changes, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q`, and `docker compose config` passed; **147 tests passed**. The previously reported Groq HTTP 200 and later dashboard entry remain owner-provided M01 evidence, not an independently observed M03 test. M02 authorization did not imply formal milestone or license approval.

## 4. Files created

`config/quotas.example.yaml`, `docs/M03_QUOTAS.md`, `docs/decisions/007-quota-transactions.md`, `docs/milestones/M03_REPORT.md`, `src/zerocost_gateway/cli.py`, `src/zerocost_gateway/providers/rate_limits.py`, `src/zerocost_gateway/quotas/{models,scope_resolver,estimator,windows,repository,manager}.py`, `tests/unit/test_quotas.py`, and `tests/integration/test_quota_api.py`.

## 5. Files modified

`.env.example`, `.gitignore`, `Dockerfile`, `compose.yaml`, `config/gateway.example.yaml`, `README.md`, `docs/{ARCHITECTURE,REQUIREMENTS,ROADMAP,SECURITY,TESTING,M02_CONFIGURATION}.md`, `src/zerocost_gateway/config/registry.py`, `src/zerocost_gateway/core/service.py`, `src/zerocost_gateway/domain/{contracts,errors}.py`, `src/zerocost_gateway/main.py`, `src/zerocost_gateway/providers/{http_adapter,litellm_adapter}.py`, `src/zerocost_gateway/settings.py`, `tests/conftest.py`, and `tests/integration/test_registry_providers.py`. Existing test fixtures were supplied synthetic quota policies; prior assertions were retained. All are reported untracked by Git, so the file distinction is based on the initial filesystem inspection.

## 6. Quota engine architecture

The completion service invokes the existing target-specific Zero Cost Guard, resolves quota scope policies, estimates demand, atomically reserves all limits, resolves the selected credential, repeats authorization, marks the reservation DISPATCHED, invokes one provider, and reconciles. SQLite work is sent to worker threads; no database transaction remains open during external I/O. The quota domain has no FastAPI, LiteLLM or provider SDK dependency. A clock, estimator and repository are injectable.

## 7. Quota scope resolution

Configured provider, account, project, credential, model and shared-model-group scopes matching a target are included automatically; explicitly attached organization and other scope IDs are retained. The registry validates associations. An explicit per-target scope-completeness attestation is mandatory; unknown, duplicate, disabled or uncovered scopes fail closed. Multiple credentials can share one scope and one target can consume multiple scopes. The engine cannot independently discover omitted provider scopes or other clients' consumption.

## 8. Configuration schema changes

Typed `quota_limits` define unique IDs, scope, request/token/input/output/concurrent metric, positive capacity, window, accounting basis, source, enabled state and estimate acceptance. Operator/provider-labelled evidence requires a reference and aware verification/expiry dates. Live requests require configured enabled request and total-token limits, at least one enabled limit for every applicable scope, explicit scope verification and enabled token estimation. Unsupported or stale policies are rejected. The checked-in sample values are synthetic and disabled.

## 9. Window management

Rolling and explicitly anchored fixed windows, timezone-aware calendar days and non-windowed concurrency are implemented. Timestamps are persisted in UTC, daylight-saving calendar changes use IANA timezones, and in-flight reservations remain counted across resets. Clock regression against persisted accounting fails closed. Snapshots expose reset times and return a next-eligible time only where it can be determined; `Retry-After` is omitted when it is uncertain.

## 10. Persistence schema

Python's standard `sqlite3` stores a versioned v1 schema with metadata, limit definitions, reservations, per-limit entries, cooldowns and a recovery cursor. Indexes support limit lookup; foreign keys are enabled. Records contain internal request IDs, limit/scope IDs, amounts and timestamps, not credentials, headers, prompts, completions or email addresses. The database is Git-ignored.

## 11. Transaction strategy

SQLite uses WAL and `BEGIN IMMEDIATE` with a three-second lock timeout. Initial WAL/schema setup is serialized with a bounded cross-process file lock, and the service reuses its quota manager; quota reservations themselves remain coordinated by SQLite transactions. A single transaction validates and writes all limits; no partial reservation survives failure. Definition signatures reject reinterpreting previously recorded scope, metric, window or accounting basis under the same limit ID. Persistence or clock errors fail closed. WAL/locking require a single trusted host and a local filesystem.

## 12. Reservation state machine

`RESERVED -> DISPATCHED -> COMMITTED` or `UNKNOWN`; undispatched work can become `RELEASED` or `EXPIRED`. Dispatch is durable before the provider call. A dispatched lease is never automatically released as unused. Release and commit are idempotent while retained records remain; invalid transitions fail. UUID reservation IDs are newly generated for each attempt. Cleanup removes finalized records after all relevant windows, so idempotency and request-ID deduplication are limited to the retention period.

## 13. Token estimation

An injectable offline estimator counts UTF-8 bytes and message framing and applies a configurable margin (`ZEROCOST_QUOTA_ESTIMATION_MARGIN_PERCENT`, default 25%); explicit output maximum is reserved separately. It is an approximation, **not a proven upper bound** for arbitrary models or provider admission algorithms. Each token policy must explicitly allow the estimator. Policies that cannot safely tolerate its uncertainty must remain disabled and fail closed. No tokenizer download or inference request is needed.

## 14. Usage reconciliation

Actual-basis policies commit returned usage where available, including overruns without clamping. Missing usage or ambiguous failures retain conservative reserved amounts as UNKNOWN. Estimated, reserved-maximum and provider-admission bases retain the reserved amount. Concurrent slots are released after a known completed response; uncertain in-flight slots remain reserved. Failures before dispatch release capacity. Reconciliation failure returns an error and does not issue another external request.

## 15. Provider rate-limit feedback

Safe `Retry-After` from upstream 429 responses is recorded as a conservative scope cooldown. Bounded zero-remaining and reset headers documented by [Groq](https://console.groq.com/docs/rate-limits) and [OpenRouter](https://openrouter.ai/blog/llm-api-rate-limits/) also reduce availability across applicable scopes. Positive or malformed headers never increase allowance. Gemini-specific remaining/reset metadata and arbitrary body metadata are not interpreted. No automatic retry or fallback is performed.

## 16. Crash recovery

Recovery expires undispatched leases in bounded batches. A per-reservation POSIX file lock is held from before dispatch through reconciliation. An orphaned dispatched entry is converted to UNKNOWN only after recovery obtains its nonblocking lock; locked work remains untouched. A persistent recovery cursor prevents bounded scans from permanently favoring the same IDs. Conservative request/token amounts age out only after their windows; unknown concurrent slots may remain indefinitely without reliable completion evidence. Bounded cleanup retains records needed for active windows and unknown concurrency. Unit tests include a child process that exits abruptly while holding the dispatch lock, followed by recovery in another process.

## 17. Legacy configuration handling

M01 and M02 authorization and Zero Cost Guard branches remain separate to preserve their validated semantics, but both call the **same** quota reservation, dispatch and reconciliation service. This is the documented alternative to risky wholesale configuration unification. Legacy live use now requires `ZEROCOST_QUOTA_POLICY_FILE`, explicit scope IDs and `ZEROCOST_QUOTA_SCOPES_VERIFIED=true`; missing settings deny execution. Owner-attested localhost and expiry restrictions remain unchanged. See [migration instructions](../M03_QUOTAS.md).

## 18. Local quota inspection

`python -m zerocost_gateway.cli quotas status` uses a read-only database connection, performs no provider calls or secret resolution, and prints public aliases, local metrics/capacity, used/reserved/unknown amounts and available reset information. It labels results as local accounting, not provider remaining quota. It requires a configured policy and an initialized database.

## 19. Dependencies added

None. SQLite and POSIX locking use Python's standard library. The existing lockfile and previous dependency security review remain applicable; no full repeat dependency audit was performed. The POSIX-lock approach is restricted to the documented single-host local-filesystem deployment.

## 20. Tests added

Added real temporary SQLite tests for fixed, rolling, DST calendar and concurrent windows; atomic all-limit failures; multiple scopes; insufficient capacity; usage overruns and missing usage; policy validation and clock regressions; expiry, cleanup, crash recovery and duplicate IDs; multiple-connection stress; read-only CLI confidentiality; API 429 and both-configuration fail-closed paths; shared credentials; persistence and reconciliation failures; provider cooldowns; and process-exit lock recovery. The existing suite retains its prior assertions and uses synthetic quota fixtures.

## 21. Actual commands executed

- Baseline `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, `.venv-local/bin/pytest -q`, `docker compose config`.
- `.venv-local/bin/ruff format ...`, `.venv-local/bin/ruff check .`, `.venv-local/bin/ruff format --check .`, targeted quota tests, and `.venv-local/bin/pytest -v` / `-q`.
- `UV_PROJECT_ENVIRONMENT=.venv-local UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv-v1/bin/uv sync --locked --offline --all-groups`.
- Five repeated runs of the SQLite multi-connection stress and concurrent shared-target API tests, followed by 12 repeated runs of the fresh-database stress and the M02 concurrent multi-provider test after fixing an initialization race.
- `docker compose config`, `docker compose build`, two `docker run --rm --network none` executions sharing a uniquely named temporary volume, and a separate isolated `ZoneInfo("Europe/Paris")` check. The temporary volume was removed after testing. These checks were repeated against the image built after the initialization-race fix.
- An unprivileged Docker build initially failed because the sandbox could not access the Docker daemon socket; the subsequent authorized escalated build and isolated checks succeeded. An intermediate Ruff format check failed after a new test was added; formatting was applied and the checks were rerun successfully.

## 22. Actual test results

M02 baseline: **147 passed**. Final full suite: **172 passed**; Ruff lint and format checks passed after formatting. A subsequent validation run exposed one intermittent 503 during concurrent first-use database initialization (170 passed, one failed). The WAL/schema initialization race was fixed with a bounded cross-process initialization lock and a per-service manager; the affected concurrent test and fresh-database stress test passed in 12 consecutive reruns before the final 172-test pass. Locked offline sync resolved 74 project/package entries and checked 72 installed packages. The main pytest process blocks socket connections and DNS; the crash subprocess executes only local accounting code. No provider credentials or live inference were used.

## 23. Concurrency test results

A stress test opened separate SQLite connections for **40 parallel attempts** against capacity five: exactly **5 reservations** succeeded and the final reserved count was five. The ASGI integration test sent **20 concurrent requests** through two credentials sharing a quota: exactly **5 returned 200**, **15 returned 429**, and the fake provider was invoked exactly five times. Both concurrency tests passed in five repeated runs. After an intermittent multi-provider initialization failure was reproduced and fixed, that test and the fresh-database multi-connection stress test also passed in 12 consecutive reruns.

## 24. Docker persistence validation

`docker compose config` and the final locked image build passed. Two successive containers with `--network none` shared a temporary named volume: the first created a synthetic SQLite reservation as UID **10001**, and the second, also UID **10001**, read **one persisted reservation**. The second container served the expected health and version responses. `ZoneInfo("Europe/Paris")` loaded in the isolated image. No provider keys or inference calls were used. This confirms local Docker volume behavior, not crash-proof backup or multi-host storage.

## 25. Security considerations

No dispatch is authorized by an advisory snapshot alone; the persisted reservation and existing Zero Cost Guard are mandatory. Neither local quota checks nor free-price assertions can guarantee no billing. The owner must verify account eligibility, provider-side billing controls, all shared quota scopes and actual token admission rules. Approximate estimates can be wrong and cannot represent every provider policy. Other applications can consume the same external quota. Environment secrets can be visible to sufficiently privileged processes. Deleting, replacing or restoring stale SQLite/WAL state can lose consumption history; stop live use if storage integrity is uncertain. Previous dependency risks remain documented.

## 26. Specification deviations

1. SQLite uses Python's standard-library `sqlite3` rather than adding SQLAlchemy; v1 schema initialization and `PRAGMA user_version` provide minimal migration handling.
2. Legacy and registry authorization/guard branches remain separate, while every live path shares one quota engine; normalization would risk changing existing guard semantics.
3. Organization relationships not inferable from M02 entities require explicit target scope association and operator completeness attestation.
4. Provider policies requiring a proven token upper bound or unsupported admission conversion cannot be guaranteed by the approximate estimator and must remain disabled. Reset and remaining headers are interpreted only for the documented bounded cases described above.
5. Unknown concurrent slots are retained indefinitely when completion cannot be proved; no automatic reset or public administrative endpoint exists. Idempotency for removed historical reservations is retention-bounded.

## 27. Acceptance criteria matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| Previous regression and full offline suite | PASS | 172 tests, including existing behavior and synthetic quota policies. |
| Applicable configured scopes, required limits and fail-closed validation | PASS | Scope, missing/disabled, cross-reference and evidence tests; completeness is operator-attested. |
| Request, token and concurrency accounting; fixed, rolling and calendar windows | PASS | SQLite, boundary, overrun and DST tests. |
| Persistent SQLite and atomic multi-limit reservations | PASS | Transaction tests, isolated Docker volume persistence and no partial writes. |
| Cross-connection concurrency and shared credentials | PASS | 40-attempt and 20-request stress checks, repeated five times. |
| Unknown consumption and crash recovery | PASS | Conservative accounting, active-lock, abrupt-process-exit and recovery tests; uncertain slots remain held. |
| Legacy and registry paths require reservations; denied calls never dispatch | PASS | API tests and common completion-service quota path. |
| Local 429, upstream feedback, guard and one-attempt behavior | PASS | Error mapping, cooldown, security and existing transport tests. |
| Read-only local quota inspection | PASS | Synthetic CLI test checks output and secret-reference isolation. |
| Ruff and locked offline installation | PASS | Final lint/format and locked sync succeeded. |
| Docker build, non-root and persistent volume | PASS | UID 10001, two isolated containers and persisted reservation. |
| Documentation, ADR and M03 report | PASS | Updated project documents and this report. |
| M04–M09 remain TODO | PASS | Roadmap retains future status. |
| Provider-side quota synchronization and actual remaining capacity | NOT VERIFIED | External quota/account state was not queried; not required for offline readiness. |
| New live inference or M03 real-provider behavior | NOT VERIFIED | No live request executed. |
| Hosted CI, formal milestone validation and license approval | NOT VERIFIED | No hosted CI or owner validation was inferred. |

## 28. Known limitations

No provider quota synchronization, automatic routing, fallback, credential rotation, distributed coordination or public quota reset. Local accounting cannot see other clients, prove scope completeness, or prevent charges. POSIX locking assumes one trusted host and reliable local storage. An unresolved concurrent slot requires reliable evidence and reviewed intervention; automatic expiry would be unsafe. Quota history and request-ID deduplication expire after retention. Some upstream metadata and provider-specific accounting policies are unsupported.

## 29. Exact owner configuration instructions

See [M03 quota setup and legacy migration](../M03_QUOTAS.md) for registry fields, `ZEROCOST_QUOTA_POLICY_FILE`, scope attestation, SQLite path, estimator limitations, read-only status command and Docker volume. Use independently verified account-specific limits and preserve billing evidence; sample limits are not real values. Existing M01 smoke instructions will now fail closed until the additional quota configuration is supplied. No owner key is needed for review or tests.

## 30. Recommendations for M04

Wait for explicit owner review and validation of M03. Then design quota-aware selection and fallback around advisory snapshots followed by a fresh atomic reservation and full authorization per attempt. Retain conservative unknown-consumption behavior, no retries after partial streaming, and all provider-side eligibility/billing checks. Do not infer formal owner or license approval.

## Later M04 regression finding

During M04 development, an intermittent `quota_persistence` error was reproduced under concurrent read snapshots. The M04 change establishes the SQLite read snapshot before reading the clock, preventing a concurrent writer's newer timestamp from being mistaken for clock regression. A deterministic regression test and repeated multi-provider concurrency runs were added. The M03 results above remain the historical results observed at that milestone.
