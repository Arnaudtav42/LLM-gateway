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

- **Status:** READY_FOR_REVIEW (owner decision, 2026-12-03: kept until owner-operated live validation against Groq, Gemini and OpenRouter is complete).
- **Review:** External report-based technical review: acceptable within the offline implementation scope. Not owner VALIDATED; not live validated. Live procedure: [LIVE_VALIDATION.md](LIVE_VALIDATION.md).
- **Objective:** Support common agent interactions.
- **Scope:** Tool calling, streaming and external client examples.
- **Dependencies:** M05
- **Deliverables:** Compatibility contracts and examples.
- **Acceptance criteria:** Tool and stream tests pass without live access; interrupted streams do not retry.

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
- **Scope:** Sanitized structured logs, metrics, timeouts and reliability.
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

- **Per-application gateway authentication and multi-tenant isolation** (owner decision, 2026-12-03). v0.1.0 has one gateway Bearer key; all clients of a gateway instance form a single trust domain. See [SECURITY.md](SECURITY.md#m06-v-shared-gateway-key-trust-boundary).
