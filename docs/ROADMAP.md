# Roadmap

Only the project owner may mark a milestone VALIDATED. Future milestones are targets, not implemented. Operational validation, baseline preparation and the 2026-12-03 owner decisions are recorded in [M06-V](milestones/M06_VALIDATION_REPORT.md). M07 starts only after M06 is validated.

## M00 - Project Bootstrap & Architecture

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Establish a safe, testable project foundation.
- **Scope:** Scaffold, operational endpoints, documentation, CI and container.
- **Dependencies:** None
- **Deliverables:** Architecture, settings, tests, report.
- **Acceptance criteria:** Operational endpoints and local checks pass; review report and unverified checks.

## M01 - Core Gateway & Provider Abstraction

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Establish the core API and adapter boundary.
- **Scope:** OpenAI-compatible chat/model contracts and provider interfaces without unsafe live assumptions.
- **Dependencies:** M00 technically reviewed; formal owner validation remains pending. M01 development explicitly authorized.
- **Deliverables:** API contracts, normalization, provider abstraction and tests.
- **Acceptance criteria:** Compatible contract tests pass with a mock provider; no live CI.

## M02 - Provider Registry & Credential Management

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Represent authorized providers and credentials.
- **Scope:** Registry, accounts, organizations, projects, models and secret references.
- **Dependencies:** M01
- **Deliverables:** Startup registry, explicit secret resolution and provider adapters; no persistence.
- **Acceptance criteria:** Authorization and cross-account isolation tests pass; no plaintext keys in database.

## M03 - Quota Management Engine

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Track provider-defined quota limits safely.
- **Scope:** Shared and independent scopes, atomic reservations and reconciliation.
- **Dependencies:** M02
- **Deliverables:** Quota model, transactions and concurrency tests.
- **Acceptance criteria:** All applicable limits reserve atomically under concurrency; unknown usage is conservative.

## M04 - Smart Routing & Automatic Fallback

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Choose eligible targets and safely recover.
- **Scope:** Capability and quota-aware filtering, ranking and fallback.
- **Dependencies:** M03
- **Deliverables:** Routing policies and failure handling.
- **Acceptance criteria:** Every attempt repeats authorization and reservations; partial streams never retry.

## M05 - Zero Cost Security Enforcement

- **Status:** VALIDATED (owner decision, 2026-12-03) within the documented offline implementation scope.
- **Review:** External report-based technical review, then owner validation. Live verification statuses in the milestone reports are unchanged; owner validation is not live validation.
- **Objective:** Enforce verified free-only execution.
- **Scope:** Fail-closed guard, billing eligibility, pricing freshness and per-attempt policy.
- **Dependencies:** M04
- **Deliverables:** Guard and security regression tests.
- **Acceptance criteria:** Unknown or stale pricing and unsafe billing are denied on every attempt.

## M06 - Agent Compatibility

- **Status:** VALIDATED (scoped; owner decision, 2026-12-04) within the v0.1.0 capability matrix in [M06_VALIDATION_REPORT §27.10](milestones/M06_VALIDATION_REPORT.md). The original live criterion requiring zero `UNKNOWN` reservations was **not met**; the owner explicitly accepted the narrower scope with documented limitations. Earlier decision (2026-12-03, superseded): READY_FOR_REVIEW until owner-operated live validation.
- **Review:** External report-based technical review: acceptable within the offline implementation scope. Not owner VALIDATED; not live validated. Live procedure: [LIVE_VALIDATION.md](LIVE_VALIDATION.md).
- **Objective:** Support common agent interactions.
- **Scope:** Tool calling, streaming and external client examples.
- **Dependencies:** M05
- **Deliverables:** Compatibility contracts and examples.
- **Acceptance criteria:** Tool and stream tests pass without live access; interrupted streams do not retry.
- **M06.1 (Gemini native tool continuation): VALIDATED (scoped; owner decision, 2026-12-04).** Native non-streaming continuation on a physical Gemini alias passed live; virtual Gemini selection followed by native continuation was not exercised live.
- **M06.2 (2026-12-04): VALIDATED (owner decision, 2026-12-04).** Real v3→v4 migration and evidence renewal passed owner-operated (no inference).
  - Renewable quota evidence (schema v4 migration), the `UNKNOWN` lifecycle audit and LangChain alias hardening.
  - Live campaign closed with documented limitations: the "no `UNKNOWN`" criterion was not met.
  - A scoped v0.1.0 acceptance decision is proposed for the owner. See [M06_VALIDATION_REPORT §27](milestones/M06_VALIDATION_REPORT.md).

## M07 - Cache, Record, Replay & Mock

- **Status:** VALIDATED (owner decision, 2026-12-05) within the documented offline integration scope. No real provider inference was performed in M07; real-provider RECORD and CACHE are not validated.
- **Objective:** Enable deterministic offline workflows.
- **Scope:** Exact cache, opt-in recording, offline replay and mock.
- **Dependencies:** M06
- **Deliverables:** Execution mode implementations and privacy controls.
- **Acceptance criteria:** Offline modes never access network or silently go live; missing replay errors.
- **Release scope (architectural decision, 2026-12-04):** MOCK, fully offline; REPLAY, from trusted recordings only; RECORD, an authorized LIVE request with controlled persistence; LIVE, unchanged from M06 apart from the opt-in exact cache (M07.4). Deferred: semantic cache, stream replay, and recording or caching of tool calls.
- **Storage decisions for later sub-milestones (recorded, not implemented):** a dedicated SQLite database separate from quota accounting; authenticated encryption with explicit key management; no plaintext prompt persistence; no Gemini thought-signature persistence; identities bound to the gateway principal, with no cross-principal sharing; cache TTL 1 hour; recording retention 7 days; storage budget 100 MiB; persistent recording disabled by default.
- **M07.1 (Execution Modes & Deterministic Mock): VALIDATED (owner decision, 2026-12-04; owner-operated offline OpenAI SDK and LangChain smoke tests passed).** MOCK is the default and fully synthetic, with eight fixed scenario aliases. REPLAY and RECORD refuse every request with `execution_mode_unavailable`. LIVE is unchanged. Contradictory offline configurations are refused at startup. Offline tests and the Docker validation (network disabled) pass. See [M07_1_VALIDATION_REPORT](milestones/M07_1_VALIDATION_REPORT.md).
- **M07.2 (Protected Storage): VALIDATED (owner decision, 2026-12-04, within the documented local trusted-host threat model; owner-operated macOS storage smoke passed).**
  - Implemented: a dedicated encrypted, principal-bound SQLite store with typed payloads, retention, a logical budget and filesystem checks.
  - Disabled by default, and not wired into requests: recording, replay and caching are still not gateway features.
  - New runtime dependency: `cryptography`.
  - Targeted security review (2026-12-04): each database is bound to its master key by an HMAC verifier and has its own AES-256-GCM key; the encryption counter is reserved before every encryption; parent directories must be trusted. Key rotation stays deferred.
  - See [M07_2_VALIDATION_REPORT](milestones/M07_2_VALIDATION_REPORT.md).
- **M07.3 (Secure Record & Offline Replay): VALIDATED (offline integration; owner decision, 2026-12-04). Live RECORD is not validated: no real provider inference was performed.**
  - RECORD: the unchanged live pipeline plus consented persistence of eligible, validated, `COMMITTED` non-streaming text or JSON completions; storage failures never re-dispatch or change accounting.
  - REPLAY: exact principal-bound recordings, fully offline, for operator-authorized aliases; `usage: null` and `X-ZeroCost-Synthetic: replay`.
  - Offline verified only (synthetic data, mocked upstream); owner-operated offline smoke passed. No live recording was performed.
  - See [M07_3_VALIDATION_REPORT](milestones/M07_3_VALIDATION_REPORT.md).
- **M07.4 (Exact Cache & Protected Storage Administration): VALIDATED (offline integration; owner decision, 2026-12-05). Real-provider CACHE is not validated.** Accepted limitations: stochastic reuse, no per-request opt-out, hits outside provider quota accounting, fail-closed 503 on storage unavailability, concurrent misses may both dispatch, no cross-process single-flight ([M07_4_VALIDATION_REPORT §17](milestones/M07_4_VALIDATION_REPORT.md)).
  - LIVE-only opt-in exact cache (`ZEROCOST_CACHE_ENABLED` and `ZEROCOST_CACHE_CONSENT`, protected storage). Every hit is re-authorized first, and makes no reservation or provider call. Misses run the unchanged LIVE pipeline and store only eligible `COMMITTED` results.
  - Local storage CLI (`python -m zerocost_gateway.storage.admin`): stats, metadata-only listing, per-entry deletion, expired cleanup, confirmed purge.
  - Offline verified only (synthetic data, mocked upstream); owner-operated offline smoke passed. No live cache use was performed.
  - See [M07_4_VALIDATION_REPORT](milestones/M07_4_VALIDATION_REPORT.md).
- **Sub-milestone order (approved by the owner, 2026-12-04):** M07.1 Execution Modes & Deterministic Mock; M07.2 Protected Storage; M07.3 Record & Replay; M07.4 Exact Cache. All four are VALIDATED (offline integration); M07 is VALIDATED (2026-12-05).
- **Accepted M07.1 behaviours (owner review, 2026-12-04):**
  - Offline modes strictly refuse stale live environment settings at startup.
  - MOCK runs through the separate `uvicorn zerocost_gateway.main:app` launcher.
  - The public alias prefix `mock-` is reserved for synthetic scenarios.

## M08 - Observability & Reliability

- **Status:** VALIDATED (2026-12-05, owner; offline integration, fault-injection and trusted-host scope). Consolidated on `main` by fast-forward of `m08-observability` (M08.1 `e42322e`, M08.2 `ca2e507`, M08.3 `0722f1f`, M08.4 `test(m08.4): validate cross-component reliability and crash recovery`).
- **M08.1 (Observability & Metrics): VALIDATED (2026-12-05; offline only, owner-reported).** A bounded, process-local, observational metrics collector, authenticated `GET /metrics` in the Prometheus text format, and request, stream and upstream-attempt lifecycle timing. No new dependency or external telemetry; quota schema v4 unchanged. See [M08_1_VALIDATION_REPORT](milestones/M08_1_VALIDATION_REPORT.md).
- **M08.2 (Durable Quota Audit History): VALIDATED (2026-12-05; offline integration and trusted-host scope, owner-reported; committed on `m08-observability` as `ca2e507` `feat(m08.2): add durable transactional quota audit history`).** An opt-in transactional outbox in the quota ledger (additive schema v5, created only on activation), bounded at-least-once idempotent delivery to an independent audit database, claim-based backpressure that never blocks mandatory reconciliation, 30-day explicit retention, coverage boundaries and a local audit CLI. UNKNOWN history survives operational pruning. See [M08_2_VALIDATION_REPORT](milestones/M08_2_VALIDATION_REPORT.md).
- **M08.3 (Operator Diagnostics & Safe Maintenance): VALIDATED (2026-12-05; offline integration and trusted-host scope, owner-reported; committed on `m08-observability` as `feat(m08.3): add read-only operator diagnostics and safe recovery`).** A strictly read-only `doctor` command (configuration, evidence, quota with UTC renewal times, protected storage, audit) with a JSON contract and exit codes; a confirmed, transactional, audited recovery CLI for orphaned dispatches and UNKNOWN concurrent slots (`quotas.admin`); backup and maintenance documentation in [OPERATIONS](OPERATIONS.md). No schema migration and no enforcement change. See [M08_3_VALIDATION_REPORT](milestones/M08_3_VALIDATION_REPORT.md).
- **Sub-milestones (owner decision, 2026-12-05):** M08.1 Observability & Metrics (VALIDATED); M08.2 Persistent Audit History (VALIDATED); M08.3 Operator Diagnostics & Safe Maintenance (VALIDATED); M08.4 Reliability, Fault Injection & Final Hardening (VALIDATED). Each needs explicit owner authorization. M08.2 must preserve sanitized quota history, including `UNKNOWN` reservations, beyond the operational quota retention window.
- **M08.4 (Reliability, Fault Injection & Final Hardening): VALIDATED (2026-12-05; offline integration, fault-injection and trusted-host scope, owner-reported; committed on `m08-observability`).** The v0.1.0 scope is frozen; no production code changed. 31 new tests (actual SIGKILL process interruption at every gateway lifecycle point, during recovery, audit activation and deactivation; real SQLite contention; deterministic clock-order checks), an offline reliability example and Docker step 13/15. Root cause of the intermittent backward-clock failure verified: a 55.754 ms host clock step by macOS `timed`, correctly refused by the ledger; the test harness now isolates tests that are not about clocks from host steps. No production defect found. See [M08_4_VALIDATION_REPORT](milestones/M08_4_VALIDATION_REPORT.md).
- **M08.4 review items retained at the M08.2 validation (2026-12-05; addressed in M08.4 and validated by the owner):**
  1. the intermittent `tests/integration/test_virtual_client_compat.py::test_physical_agent_keeps_exact_alias_validation` failure (the ledger's backward-clock refusal under the real wall clock): find the root cause without weakening clock-rollback protection;
  2. verify that the permanently retained audit coverage markers count toward the destination capacity (`ZEROCOST_AUDIT_MAX_EVENTS`);
  3. verify the failure boundaries of audit activation and deactivation, and crash recovery across components (ledger, outbox, audit database).
- **Objective:** Make service behavior observable and robust.
- **Scope:** Sanitized structured logs, metrics, timeouts and reliability. Backlog (owner decision, 2026-12-04): a separate, privacy-conscious audit history of reservations and a configurable retention policy for the operational quota database, which today prunes finalized rows after the longest window.
- **Dependencies:** M07
- **Deliverables:** Operational instrumentation and failure tests.
- **Acceptance criteria:** Sensitive values remain redacted; failure paths and metrics are tested.

## M09 - Release Candidate & Security Audit

- **Status:** **VALIDATED** (owner, 2026-12-07). **v0.1.0 RELEASED** on 2026-12-07 as a source-only GitHub pre-release: tag `v0.1.0` on `6f7ce84` ([release](https://github.com/Arnaudtav42/LLM-gateway/releases/tag/v0.1.0); [M09.3 report](milestones/M09_3_VALIDATION_REPORT.md), section 6). Authorized 2026-12-05; baseline: the consolidated M08 commit on `main`; branch `m09-release-audit`.
- **Sub-milestones:** M09.1 Final Security & Dependency Audit (authorized 2026-12-05): **VALIDATED — CONDITIONAL GO** (owner, 2026-12-06, for release-candidate preparation, not publication; [report](milestones/M09_1_VALIDATION_REPORT.md)); no unresolved applicable CRITICAL or HIGH finding; author e-mail exposure (F10) first accepted, then resolved by the 2026-12-06 privacy history rewrite. M09.2 Release Candidate & Distribution Readiness (authorized 2026-12-06): **VALIDATED** (owner, 2026-12-06; [report](milestones/M09_2_VALIDATION_REPORT.md), section 25; consolidated by the commit `chore(m09.2): prepare v0.1.0 release candidate`). M09.3 Final Consolidation & GitHub Release (authorized 2026-12-06): **VALIDATED** (owner, 2026-12-07; [report](milestones/M09_3_VALIDATION_REPORT.md), section 6). Scope: a source-only experimental v0.1.0 at https://github.com/Arnaudtav42/LLM-gateway. Publication gates, all completed by the owner on 2026-12-07: first push of `main` only, a passing hosted CI run, the public visibility decision, Private Vulnerability Reporting enabled, the annotated `v0.1.0` tag and the GitHub release. It covers digest-pinned base images, pip removed from the runtime image, shipped licence notices, the release-image rescan, the public README, quickstart, capability matrix, CONTRIBUTING, CHANGELOG, hardened CI, the clean-checkout run and the wheel and sdist inspection. Final distribution review (2026-12-06): the release candidate is accepted in principle as a **source-only** GitHub release. Prebuilt images, registry packages, PyPI and release attachments are deferred; the Debian GPL/LGPL source obligation blocks any future prebuilt image. The sdist excludes agent instructions and milestone reports. Private Vulnerability Reporting was prepared during M09.2 and enabled during M09.3. Owner runtime validation passed (linux/arm64; 1167 passed on macOS). The repository is `Arnaudtav42/LLM-gateway`. Git history privacy remediation executed 2026-12-06 (owner-authorized): all 11 commits were rewritten with the GitHub no-reply author address and generic paths; content, messages, dates and topology are unchanged. Milestone commits are now: M06 `413d943` (baseline) and `bab07d5`; M07.1 `2f9455d`; M07.2 `b3cf949`; M07.3 `6b00852`; M07.4 `f9ff6df`; M08.1 `e42322e`; M08.2 `ca2e507`; M08.3 `0722f1f`; M08.4 `9bee912`; M09.1 `731c0da`. Commit identifiers in reports dated before 2026-12-06 refer to the pre-rewrite history and do not resolve; find those commits by their milestone subject. M09.3 progress (2026-12-07; [report](milestones/M09_3_VALIDATION_REPORT.md)): the owner pushed `main` only (`6bcc69b`); hosted CI passed on that commit (both jobs, owner-reported and observed on the public run list); the repository is public; Private Vulnerability Reporting is enabled (owner-reported); the release documentation was finalized in a local commit (`chore(release): finalize v0.1.0 documentation`). Publication (2026-12-07, owner): `main` pushed at `6f7ce84`; the annotated tag `v0.1.0` points at that commit; the GitHub release is published as a pre-release with no attached assets. All six hosted workflow runs succeeded: CI #1–#3 (the third on the tag), CodeQL #1–#2 and the dependency graph update. The owner reports no CodeQL alerts. No PyPI, container or GHCR publication. The tag and release must not be moved or recreated. Work after v0.1.0 needs explicit owner authorization.
- **Accepted M08 limitations (owner, 2026-12-05):** single machine with a local filesystem; physical disk failure and power loss NOT_VERIFIED; best-effort metrics; real-provider RECORD and CACHE validation deferred; host clock rollback can temporarily refuse work (repeated corrections may prolong refusals); permanent audit coverage markers consume capacity; manual UNKNOWN slot recovery requires operator confirmation of provider-side termination.
- **Objective:** Prepare a reviewed release candidate.
- **Scope:** Security audit, documentation, packaging and opt-in smoke procedures.
- **Outstanding audit requirements (recorded at the M07.2 review, 2026-12-04; all addressed by M09.1, validated 2026-12-06):**
  - run a Python dependency audit (for example `pip-audit` against the locked requirements), which was not available during M07.2;
  - scan the rebuilt production image (OS packages and Python wheels); the Debian findings were not re-scanned after `cryptography` was added;
  - review advisories for the OpenSSL bundled in the `cryptography` wheels (4.1.1 at M07.2) separately from the system OpenSSL used by Python's `ssl` (3.5.9 locally);
  - record the exact tool versions, databases and dates, and do not report a tool that did not run.
- **Risks accepted at M07.2 validation and retained for this audit (2026-12-04; not eliminated):**
  - unauthenticated logical `size` metadata and its possible effect on storage-budget enforcement;
  - encryption-lifetime limits under restored or concurrently used database copies;
  - filesystem races and trusted-host assumptions;
  - the bundled-OpenSSL advisory review, `pip-audit` and the container re-scan listed above.
- **Dependencies:** M08
- **Deliverables:** Audit results and release candidate.
- **Acceptance criteria:** Critical findings resolved; owner reviews release and license; live smoke only opt-in.

## Hackathon readiness cycle (after v0.1.0; not a release)

- **Status:** IN_PROGRESS on the branch `hackathon-readiness` (authorized 2026-12-07; baseline `main` at `51a9df1`). Limited preparation for the Agent Stack 48 hackathon (2026-12-11). It does not authorize v0.2.0, a merge into `main` or any change to `v0.1.0`.
- **H00 Hackathon Readiness Review:** **VALIDATED** (owner, 2026-12-07, within its documented scope; [report](hackathon/H00_READINESS_REPORT.md)). A review and plan; no code change and no live request.
- **H01 Agent Compatibility Baseline:** **VALIDATED** (owner, 2026-12-07, offline synthetic integration scope; [report](hackathon/H01_VALIDATION_REPORT.md)). An offline agent harness and framework tests (direct HTTP, OpenAI SDK, LangChain, LangGraph) against the real gateway; `langgraph` added to the `examples` group only; no production code change. Long agent loops are not live-tested.
- **H02 Targeted Agent Compatibility Improvements:** **VALIDATED** (owner, 2026-12-07, offline validation scope; [report](hackathon/H02_VALIDATION_REPORT.md)). Narrow production changes, offline verified only: JSON answers after tool history (explicit `json_after_tool_history` capability), bounded nullable `anyOf` and local `$defs` references, `parallel_tool_calls`, message `name` and text-only content blocks, Gemini token-limit stops, operator-bounded Gemini continuation settings, sanitized tool-call diagnostics. Every new provider capability is NOT VERIFIED live.
- **H03 Hackathon Configuration and Operator Guide:** **VALIDATED** (owner, 2026-12-07, offline scope; [report](hackathon/H03_VALIDATION_REPORT.md)). Agent configuration examples and H05 candidates, [agent guide](hackathon/AGENT_GUIDE.md), offline examples in `examples/agents/`, [H04 rehearsal commands](hackathon/H04_REHEARSAL.md) and [H05 canary plan](hackathon/H05_CANARY_PLAN.md); no production change.
- **H04 Secure Container Rehearsal:** **VALIDATED** (owner, 2026-12-08, offline container rehearsal scope; [report](hackathon/H04_VALIDATION_REPORT.md)). Real hardened-container rehearsal on Docker Desktop with synthetic data only: shared-namespace client, agent clients through an instrumented test-only image, quota persistence across SIGKILL and replacement, credential isolation scans, an image vulnerability scan, Gemini guard tests, and a proposed (not executed) owner ledger migration. No live inference; no owner ledger access; no production code change; committed locally as `test(h04): validate hardened container agent execution`.
- **H04.1 Pre-Live Dispatch and Accounting Corrections:** **VALIDATED** (owner, 2026-12-08, offline validation scope; [report](hackathon/H04_1_VALIDATION_REPORT.md)). F1 corrected: LiteLLM's outbound request is authorized before durable dispatch, and a refused request is RELEASED with zero transport invocations. F3 analysed: LiteLLM 1.111.1 rewrites `json_schema` for Groq models absent from its response-schema map; such requests are refused before dispatch. F2 deferred as harmless. Offline only; no live inference; no schema migration; committed locally as `fix(h04.1): release reservations on proven pre-dispatch rejection`.
- **H05.0 Live Campaign Operational Readiness:** **offline preparation APPROVED** (owner, 2026-12-08; [H05_0_READINESS_REPORT.md](hackathon/H05_0_READINESS_REPORT.md); local commit `docs(h05.0): prepare owner-operated live validation`); **owner-operated prerequisites PENDING**; live readiness not validated. Runtime identity, connected-network isolation (synthetic, PASS), exact Groq model check (offline, PASS), provider and owner-evidence checklists, owner-operated ledger inventory and migration procedures, first 4-request canary preparation. No live inference; no owner data access by the agent. Owner steps run one at a time, each after the previous output is reviewed.
- **H05.1 First Groq Live Canary:** **VALIDATED** (owner, 2026-12-10, Groq-only scope; [H05_1_VALIDATION_REPORT.md](hackathon/H05_1_VALIDATION_REPORT.md)). Two owner-run requests on `agent-groq`, both COMMITTED; provider console confirmed $0.00. Owner checkpoint between the two requests (`test(h05.1): add owner checkpoint between canary requests`).
- **H05.2 Hackathon Quota Migration and Reduced Live Plan:** **run by the owner 2026-12-11: T0–T8 and stages A–C PASS (6 requests, 2,158 tokens); stage D stopped before dispatch (client folder missing `triage_worker.py`; 0 requests), resumption prepared, not authorized; not validated.** Earlier status: offline preparation done ([H05_2_PLAN.md](hackathon/H05_2_PLAN.md), [application integration guide](hackathon/APP_INTEGRATION_GUIDE.md)). Approved future local limits: 400 requests and 150,000 tokens per rolling 24 h (migration not executed). Pin-preserving migration sequence rehearsed on synthetic ledgers; bounded 8-request live runner and ledger checkpoint tested offline with real LangChain and LangGraph; Gemini readiness checklist (not enabled).
- **H05.3 Gemini Operational Readiness and Live Canary:** **executed and owner-reported, 2026-12-10; canary usage reconciliation VALIDATED (owner, 2026-12-11: console requests and tokens match the gateway; billing not independently verified; global request counter discrepancy recorded)** ([H05_3_VALIDATION_REPORT.md](hackathon/H05_3_VALIDATION_REPORT.md), [H05_3_GEMINI_PLAN.md](hackathon/H05_3_GEMINI_PLAN.md)). Two owner-run requests on `agent-gemini` (native tool continuation with thought signature), both COMMITTED, 289 tokens; local Gemini limits 240 requests / 500,000 tokens per 24 h; Groq rows untouched. Authorization-key (`AQ.`) recognition fixed in the binding check (`fix(h05.3): recognize Gemini authorization keys in the binding check`). Preparation: Owner console evidence recorded (free tier, billing not configured, 15 RPM / 250,000 input TPM / 500 RPD). Gemini-only registry derivation tool, credential-binding check, dry run and two-request canary with a ledger checkpoint, tested offline; Gemini activity shown not to delay the Groq migration when each registry is derived from the registry last used. The owner chose 240 (continuation guard), not the proposed 300.
- **H06 Hackathon Technical Freeze:** **prepared** (2026-12-11; [H06_FREEZE.md](hackathon/H06_FREEZE.md)). Teammate quickstart (own credentials and ledger, Groq only), Darwin Forensics integration rules, capabilities and limitations, startup, shutdown and recovery. No feature or runtime change: runtime code unchanged since H04.1. Branch `hackathon-readiness` pushed to `origin` with owner authorization (2026-12-11); not merged, not a release.
- **Planned, needing explicit owner authorization:** the owner-operated H05.2 migration (T0–T8), derived from the H05.3 Gemini registry, and the H05.2 live stages A–D.

## Deferred beyond v0.1.0

- **Capabilities deferred by the scoped M06 acceptance** (owner decision, 2026-12-04): Gemini text streaming; OpenRouter tool calling (Flint and Nemotron) and streaming; Nemotron as a release target; complete streaming agent loops; live upstream 429 fallback (offline only); virtual Gemini selection with native continuation. See [M06_VALIDATION_REPORT §27.10–§28](milestones/M06_VALIDATION_REPORT.md).

- **Per-application gateway authentication and multi-tenant isolation** (owner decision, 2026-12-03). v0.1.0 has one gateway Bearer key; all clients of a gateway instance form a single trust domain. See [SECURITY.md](SECURITY.md#m06-v-shared-gateway-key-trust-boundary).
