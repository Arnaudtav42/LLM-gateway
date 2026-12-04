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

- **Status:** TODO
- **Objective:** Enable deterministic offline workflows.
- **Scope:** Exact cache, opt-in recording, offline replay and mock.
- **Dependencies:** M06
- **Deliverables:** Execution mode implementations and privacy controls.
- **Acceptance criteria:** Offline modes never access network or silently go live; missing replay errors.

## M08 - Observability & Reliability

- **Status:** TODO
- **Objective:** Make service behavior observable and robust.
- **Scope:** Sanitized structured logs, metrics, timeouts and reliability. Backlog (owner decision, 2026-12-04): a separate, privacy-conscious audit history of reservations and a configurable retention policy for the operational quota database, which today prunes finalized rows after the longest window.
- **Dependencies:** M07
- **Deliverables:** Operational instrumentation and failure tests.
- **Acceptance criteria:** Sensitive values remain redacted; failure paths and metrics are tested.

## M09 - Release Candidate & Security Audit

- **Status:** TODO
- **Objective:** Prepare a reviewed release candidate.
- **Scope:** Security audit, documentation, packaging and opt-in smoke procedures.
- **Dependencies:** M08
- **Deliverables:** Audit results and release candidate.
- **Acceptance criteria:** Critical findings resolved; owner reviews release and license; live smoke only opt-in.

## Deferred beyond v0.1.0

- **Capabilities deferred by the scoped M06 acceptance** (owner decision, 2026-12-04): Gemini text streaming; OpenRouter tool calling (Flint and Nemotron) and streaming; Nemotron as a release target; complete streaming agent loops; live upstream 429 fallback (offline only); virtual Gemini selection with native continuation. See [M06_VALIDATION_REPORT §27.10–§28](milestones/M06_VALIDATION_REPORT.md).

- **Per-application gateway authentication and multi-tenant isolation** (owner decision, 2026-12-03). v0.1.0 has one gateway Bearer key; all clients of a gateway instance form a single trust domain. See [SECURITY.md](SECURITY.md#m06-v-shared-gateway-key-trust-boundary).
