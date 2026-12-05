# M08.2 Validation Report: Durable Quota Audit History

- **Status:** M08.2 **VALIDATED** by the owner (2026-12-05), within its documented offline integration and trusted-host scope (§19). M08 is IN_PROGRESS.
- **Date:** 2026-12-05
- **Branch:** `m08-observability`. Baseline: the M08.1 consolidation commit `34fa1762f82f51fe99515f976981ea340c3647ea` (§1). M08.2 is committed locally as `feat(m08.2): add durable transactional quota audit history` (parent `34fa176`; the hash is recorded in the M08.3 report and ROADMAP).
- **Evidence class:** implemented and offline verified with synthetic ledgers, injected clocks, in-process providers and temporary databases. Nothing was live verified.
- **Not accessed:** no live inference was run. No provider credential, private registry, owner database, owner historical backup or owner storage key was read or migrated. Nothing was transmitted externally. No M08.3 or M08.4 work was done.

## 1. M08.1 final targeted checks and consolidation

**Findings** (details in [M08_1_VALIDATION_REPORT §15](M08_1_VALIDATION_REPORT.md)):

- **Check 1 (attempt counting):** already correct. An attempt is observed only around `provider.complete`, after DISPATCHED, in both its `except BaseException` and success branches, so it is counted whether it ends in cancellation, interruption, an exception or success. Routing candidates are never attempts. Existing tests covered cancellation, gateway errors, two-candidate fallback and refusals. Three regression tests were added: an unexpected `RuntimeError`, an interrupted upstream stream, and an untried second candidate.
- **Check 2 (collector isolation): defect found and corrected.**
  - `provider_attempt` and `confirmed_usage` evaluated `provider_family(...)` and the usage attributes outside the guard. In the failure branch this observation runs before the mandatory `finish`, so a collector failure could skip reconciliation, leaving the reservation DISPATCHED, and replace the response error.
  - The in-flight gauge used the failure-prone label path, so a failed increment or decrement could leave it at −1 or +1 permanently.
  - **Correction (no redesign):** every public observation method is guarded as a whole, and in-flight is a plain integer under the lock. Counting a failure never re-enters the guarded path.
  - **Regression tests:** five new tests (3 functions, one with 3 cases). They fail against the old collector (5 failed) and pass after the correction.
- **Owner results recorded; status updated:** M08.1 is marked VALIDATED (offline only); ROADMAP and CLAUDE.md are updated.
- **Commit:** `34fa1762f82f51fe99515f976981ea340c3647ea` "feat(m08.1): add bounded authenticated gateway metrics", parent `af460d5ce20342f3db62b19534a937f16adca51f` as expected.
  - It was made by one `set -eu` script that checked the branch and parent, nothing staged, and that the changed set equals the listed 17 files.
  - Checks before staging: credential scan, exactly `981 passed in 26.72s`, Ruff check and format, `git diff --check`, plus untracked files.
  - Staging and commit: files staged by name; `git diff --cached --check`; private-file filter; staged count 17; clean tree after the commit.
  - Not amended, rebased, merged or pushed.
- **Final M08.1 baseline: 981 tests** (973 + 8 targeted).

## 2. Quota lifecycle inspection (schema v4)

Every ledger mutation is one `BEGIN IMMEDIATE` transaction in `quotas/repository.py`; none spans a provider call or another database.

| Path | Transition | Kind of change |
| --- | --- | --- |
| `reserve` (runs `_recover` first) | none → RESERVED | accounting (reserved estimate held) |
| `_recover`, in `reserve`, startup `recover()` and the M05 manual command | RESERVED → EXPIRED (lease passed, at most 256); DISPATCHED → UNKNOWN, `inflight=1` (POSIX lock free) | accounting: release; amounts stay charged |
| `dispatch` | RESERVED → DISPATCHED, `inflight=1` | operational |
| `release` | RESERVED → RELEASED (a no-op on RELEASED or EXPIRED) | accounting (release) |
| `finish` | DISPATCHED or UNKNOWN → COMMITTED (`consumed`, `inflight=0`) or DISPATCHED → UNKNOWN; cooldowns | accounting |
| M05 manual marker clear (raw SQL) | UNKNOWN `inflight` 1 → 0 | concurrent slot release only |
| `cleanup` (startup, before every reservation) | finalized rows (UNKNOWN included, except UNKNOWN holding a concurrent slot) → **deleted** after the longest window | deletes history |
| `_definitions` | pins and evidence | configuration, not reservation history |

There is no other state and no automated slot release.

## 3. Audit architecture

- **Outbox:** a transactional outbox in the quota ledger (`quotas/outbox.py`). Each mutation above appends its sanitized event in the same transaction while the ledger's `audit_state.active = 1`.
- **Who decides:** capture is decided by the ledger, not by the process configuration, so the M05 `recover()` command is captured too. One v5 trigger captures the raw-SQL manual marker clear.
- **Delivery:** bounded drains copy events to an independent audit SQLite database (`audit/store.py`), commit there, then acknowledge (delete) them in the outbox (`audit/delivery.py`).
- **When drains run:** at gateway startup, opportunistically before a new reservation (throttled, default 30 s, in a worker thread), and through the CLI. There is no background worker.
- **Observational only:** audit history never participates in enforcement or accounting.

## 4. Migration design and verification

- **What v5 adds:** `audit_state`, `audit_outbox` and the trigger. Nothing else changes.
- **When:** only on activation (`ZEROCOST_AUDIT_ENABLED=true`, LIVE or RECORD), inside the existing initialization transaction and cross-process initialization lock.
- **When auditing is disabled:** no migration happens. A disabled ledger stays at v4, and M08.1 code can still open it. A v5 ledger is refused by older code (fail closed).
- **Tests on synthetic v4 fixtures** (produced by the real v4 code path):
  - a populated v4 ledger migrates with identical rows, amounts, pins, scope and target fingerprints, evidence, cooldowns and availability;
  - repeated and 8-way concurrent activation produce exactly one `coverage_started`;
  - an injected failure leaves an unchanged, usable v4 ledger;
  - schemas 6 and 99 are refused with nothing changed;
  - evidence renewal and regression refusal are identical with and without auditing;
  - a disabled configuration refuses an active ledger (`active_on_ledger`).

## 5. Event inventory (contract version 1)

| Kind | Reason(s) | Transition |
| --- | --- | --- |
| `coverage_started` / `coverage_ended` | `audit_activated` / `audit_deactivated` | coverage boundary; start carries a labelled snapshot of counts by state |
| `reservation_created` | `admitted` | → RESERVED, per-limit `reserved` estimates and metrics |
| `reservation_dispatched` | `dispatched` | RESERVED → DISPATCHED |
| `reservation_released` | `released_before_dispatch` | RESERVED → RELEASED |
| `reservation_expired` | `lease_expired` | RESERVED → EXPIRED |
| `reservation_committed` | `usage_reconciled`, `late_reconciliation` | → COMMITTED, per-limit `consumed` and `basis`, `provider_usage` tokens |
| `reservation_unknown` | `outcome_uncertain`, `usage_missing`, `orphan_recovered` | → UNKNOWN, reserved amounts (conservatively charged, not confirmed) |
| `concurrent_marker_cleared` | `manual_marker_clear` | UNKNOWN slot released (trigger) |
| `reservation_pruned` | `retention_window_elapsed` | final state and amounts before the operational deletion |

Fields: `event_id` (random 128-bit), `version`, `epoch`, `occurred` (UTC), `kind`, `reason`, `reservation_id`, `from_state`, `to_state`, `inflight`, `quantities`, `detail`. In the audit database: plus `ledger_id`, `source_seq`, `delivered`, `late`, `retain_until`.

## 6. Transaction and delivery semantics

- **Atomicity:** an event commits if and only if its ledger mutation commits (a refused or failed commit leaves no event; tested).
- **No nested waits:** delivery never holds a ledger transaction while writing the audit database.
- **Acknowledgment:** only after the destination commits, and only for the persisted ids.
- **Delivery model:** at-least-once with idempotent insertion, not distributed exactly-once.
- **Failures:** recorded with sanitized reasons and counted, one attempt per drain call.
- **Isolation from the request path:** no provider call, retry, fallback, quota reset or fabricated accounting is ever triggered.

## 7. Crash recovery and deduplication

- **Crash before the destination commit:** nothing is delivered and everything stays pending (tested).
- **Crash between the destination commit and the acknowledgment:** events stay pending and are re-delivered as identical duplicates, which are ignored; there are no duplicate rows (tested in a test and in the demo).
- **Conflicting duplicate id:** an integrity failure. The batch rolls back, nothing is overwritten or acknowledged (tested).
- **Concurrency:** 4 concurrent writers and 2 concurrent drains deliver exactly 481 distinct events.
- **Limits:**
  - a restored ledger backup re-delivers old pending events harmlessly, but history may then describe reservations the ledger no longer has;
  - concurrently used ledger copies share a `ledger_id` and interleave;
  - there is no cryptographic tamper evidence.

## 8. Capacity and backpressure policy

- **Outbox:** `ZEROCOST_AUDIT_OUTBOX_MAX_EVENTS` (default 10,000; 100–1,000,000).
- **Claims:** each unfinished reservation claims the mandatory events it may still produce (RESERVED 4, DISPATCHED 3, UNKNOWN 2, or 1 without a slot).
- **Admission:** `reserve` admits only while `pending + claims + 5 <= capacity`. Otherwise it raises `audit_backpressure` (503), before any insert or dispatch.
- **Effect on routing:** virtual routing does not fall back on it, and nothing retries it (tested: no provider call).
- **Pruning:** deferred when there is no free room (tested).
- **Emergency headroom:** only coverage events, one per explicit activation or deactivation. Lowering the capacity applies to admissions only.
- **Destination:** `ZEROCOST_AUDIT_MAX_EVENTS` (default 1,000,000). A full destination stops delivery without loss or deletion, and backpressure follows (tested).

## 9. Mandatory reconciliation behaviour

Reconciliation is never refused for audit reasons. Strict boundedness, no event loss and mandatory reconciliation hold together, because the events of accepted work are reserved at admission. In the test, three in-flight dispatches (outbox exactly full) reconcile to COMMITTED, UNKNOWN and COMMITTED, and pending + claims stays within the capacity.

## 10. Retention and historical coverage

- **Retention:** `ZEROCOST_AUDIT_RETENTION_DAYS` (default 30; 1–3650). An event expires at `max(occurred, delivered) + retention`.
- **Cleanup:** only the explicit `cleanup` command removes events (dry run unless `--confirm`). Pending outbox events are never removed, and unexpired history is never removed for space.
- **Late delivery:** an event delivered after its own retention period is flagged `late` and kept one full period (tested).
- **Size:** logical and physical sizes are reported separately; a `VACUUM` is needed to shrink the file.
- **Coverage:** recorded as epochs with `coverage_started` (a labelled snapshot, no imported history) and `coverage_ended`.
  - A pre-coverage UNKNOWN row pruned under coverage gets an observed `reservation_pruned` event.
  - Rows deleted before activation cannot be recovered.
  - The coverage boundary and the UNKNOWN survival are tested and shown in demo steps 11–12.

## 11. CLI capabilities

`python -m zerocost_gateway.audit.admin` (trusted environment; never creates a database; loads no provider or credential module, tested):

- **Read-only (`mode=ro`; both databases unchanged, tested):**
  - `status`: coverage, pending, claimed, oldest pending and its age, last success and failure, aggregates by latest state;
  - `history`: at most 500 events, with filters;
  - `export`: JSON Lines, at most 1,000,000.
- **Mutating:**
  - `drain`: at most 100,000 events;
  - `cleanup`: expired events only, with `--confirm`;
  - `deactivate`: requires `--confirm END_AUDIT_COVERAGE`.

Timestamps are UTC ISO 8601 with `+00:00`.

## 12. Privacy guarantees and limitations

- **What is stored:** only states, enumerated reasons, random ids, limit ids, integer amounts and provider token counts.
- **Tested absent** from the outbox, the audit database files and the export: prompts, answers, exception text, keys, credentials, accounts, aliases, model ids and paths. Exported fields are an allowlist.
- **Files:** owner-only (directory 0700, database 0600).
- **Limitations:**
  - **Visible metadata:** limit ids, reservation ids, amounts and timing remain visible and are still sensitive.
  - **No encryption:** a second cryptographic subsystem was not judged necessary for this metadata, so the audit database is unencrypted.
  - **No tamper evidence.**
  - **Coverage gaps:** transitions before activation, during deactivation, or by a still-running pre-M08.2 process are missing. Stop all processes before activating.
  - **Trigger clock:** the manual marker clear uses SQLite's wall clock.

## 13. Test results

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | PASS, `1033 passed in 33.03s` (after the final targeted review, §17) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_audit_m08.py` | PASS, `52 passed in 6.59s` |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` / `ruff format --check .` | PASS / PASS |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 13/13 (new step 11/13: audit) |
| `examples/audit_offline.py` | PASS, 15/15 steps |
| `examples/metrics_offline.py`, `exact_cache_offline.py`, `record_replay_offline.py` | PASS (regression) |
| `git diff --check`, plus untracked files | PASS |
| Credential-pattern scan over the 27 changed and new files | PASS |

1033 = the 981 M08.1 baseline (none modified or removed) + 52 new (44 initial + 8 from §17). Docker step 11 output:

```text
[validate_docker] 11/13 audited quota reservation and audit CLI (M08.2; tmpfs, fake provider)
audit: ledger v5, 4 sanitized events delivered once to a separate audit database and exported by the CLI; no prompt or completion text
[validate_docker] PASS
```

## 14. Changed files

- **New:**
  - `src/zerocost_gateway/quotas/outbox.py`
  - `src/zerocost_gateway/audit/__init__.py`
  - `src/zerocost_gateway/audit/store.py`
  - `src/zerocost_gateway/audit/delivery.py`
  - `src/zerocost_gateway/audit/config.py`
  - `src/zerocost_gateway/audit/admin.py`
  - `tests/integration/test_audit_m08.py`
  - `examples/audit_offline.py`
  - `docs/milestones/M08_2_VALIDATION_REPORT.md`
- **Modified:**
  - `src/zerocost_gateway/quotas/repository.py`
  - `src/zerocost_gateway/quotas/manager.py`
  - `src/zerocost_gateway/core/service.py`
  - `src/zerocost_gateway/domain/errors.py`
  - `src/zerocost_gateway/observability/metrics.py` (4 audit metrics)
  - `src/zerocost_gateway/security/modes.py`
  - `src/zerocost_gateway/settings.py`
  - `scripts/docker_probe.py`
  - `scripts/validate_docker.sh`
  - `docs/ARCHITECTURE.md`
  - `docs/SECURITY.md`
  - `docs/REQUIREMENTS.md`
  - `docs/TESTING.md`
  - `docs/ROADMAP.md`
  - `docs/M03_QUOTAS.md`
  - `docs/M05_SECURITY.md`
  - `README.md`
  - `CLAUDE.md`
  - `.env.example`
- **Unchanged:** the protected-storage schema, the quota enforcement rules, the M08.1 tests, and every earlier assertion.

## 15. Owner-operated smoke commands (offline, synthetic only)

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_audit_m08.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/audit_offline.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet
sh scripts/validate_docker.sh
```

Expected results:
- `52 passed`;
- `audit_offline: PASS` with steps 1–15;
- `1033 passed`;
- Ruff clean;
- `[validate_docker] PASS`, with step 11/13 printing the `audit:` line.

Do not enable auditing or run the audit CLI against the real ledger until M08.2 is reviewed: activation migrates it to schema v5.

## 16. Remaining dependencies for M08.3 (Operator Diagnostics)

- **Combined diagnostics:** one read-only view across ledger state (`quota status`), outbox pressure (pending, claims, free room), audit database health and process metrics. The audit CLI `status` is the minimal building block.
- **Backpressure guidance:** operator-actionable diagnostics (why admission is refused, how much to drain, whether the destination is full or busy).
- **Scheduled operations:** retention cleanup is explicit; M08.3 may provide a documented schedule or a check for an overdue cleanup.
- **Reconciliation aids:** correlating UNKNOWN history with provider evidence for the M05 manual procedure, and a reviewed, audited replacement for its raw SQL.
- **Rollback tooling:** M08.1 and older code refuse a v5 ledger (§17.2); a documented, tested backup-before-activation procedure belongs with M08.3 operator diagnostics.
- **M09 audit backlog:** unchanged (dependency audit, image re-scan, bundled OpenSSL review, risks accepted at M07.2).

## 17. Final targeted review (owner request, 2026-12-05)

Status unchanged: READY_FOR_REVIEW. Two defects were found and corrected; eight regression tests were added (`test_audit_m08.py`, section "final targeted review"); existing tests were adapted only where the corrected policy changed their expected result (deactivation now needs a drained outbox and, with UNKNOWN reservations, explicit acceptance; the export now starts with a coverage record; coverage events survive retention cleanup).

### 17.1 Audit deactivation and coverage

- **Defect (corrected):** `deactivate` ended coverage unconditionally, with pending events, open reservations or UNKNOWN reservations, and recorded nothing about what it left uncovered. The pending events were kept (never deleted), but the end of coverage could look complete when it was not, and a disabled gateway never delivers them.
- **Policy now (`quotas/outbox.py: deactivate`, one `BEGIN IMMEDIATE` transaction):**
  - pending outbox events → refused, `deactivation_pending_events` (this also covers an unavailable or full destination and an outbox at capacity: deactivation cannot bypass backpressure);
  - RESERVED or DISPATCHED reservations → refused, `deactivation_open_reservations`;
  - UNKNOWN reservations → refused, `deactivation_unknown_reservations`, unless `--accept-uncovered-unknown`; `coverage_ended` then records `coverage_complete: false` and the uncovered UNKNOWN and concurrent-marker counts;
  - otherwise `coverage_ended` with `coverage_complete: true`; the CLI delivers it immediately.
- A refusal changes nothing (rows, outbox and coverage state compared before and after). Reconciliation remains possible after deactivation (tested: UNKNOWN → COMMITTED after the end, not recorded). Reactivation is epoch 2 with `follows_uncovered_gap: true`.
- **Coverage presentation (corrected gap):** retention cleanup could remove the `coverage_started` event of a current period, so retained history could no longer show where coverage began. Coverage boundary events are now never removed, the latest removed `occurred` time is recorded (`history_removed_through`), and `status` (`audit_database.coverage`) and the first line of `export` (`{"record": "coverage", ...}`) list each period (ledger, epoch, start, end, `ended_complete`, `follows_uncovered_gap`) with `before_first_period` and `between_periods` both `not_recorded`.
- Tests: `test_unsafe_deactivation_is_refused_and_an_accepted_end_is_recorded_accurately`, `test_a_complete_end_needs_no_acknowledgment_and_is_recorded_complete`, `test_coverage_boundary_is_recorded_without_fabricated_history`, `test_retention_cleanup_removes_only_expired_history`, `test_cli_drain_is_bounded_and_cleanup_and_deactivate_are_explicit`.

### 17.2 Schema compatibility

- Audit-disabled v4 ledgers stay v4 and usable (`test_disabled_audit_never_migrates_and_refuses_an_active_ledger`); activation is atomic (`test_v4_ledger_migrates_atomically_preserving_every_row`, `test_failed_migration_rolls_back_completely`, `test_concurrent_activation_is_safe`).
- `test_deactivated_v5_ledger_keeps_every_row_and_charge_without_downgrade`: a populated synthetic v4 ledger is activated, drained, deactivated and restarted with auditing disabled. It stays v5; every row of `reservations`, `entries`, pins, scope, target and evidence revisions and cooldowns is identical; availability is identical; the UNKNOWN reservation is still UNKNOWN with its slot and reserved amounts charged.
- **Older versions:** checked by extracting commit `34fa176` (M08.1) into the session scratch directory and opening a synthetic deactivated v5 ledger with it: `REFUSED QuotaPersistenceError`, `user_version` still 5. M08.1 accepts schema versions 0–4 only.
- **Rollback and backup:** v5 is never downgraded. Rolling back to older code needs a ledger backup taken before activation with every process stopped; restoring it loses all later quota transitions and can under-count usage in still-open windows. The safe alternative is to keep the v5 ledger with auditing deactivated. Documented in ARCHITECTURE and README.

### 17.3 Destination capacity and failure

| Limit | Default | Bounds | On saturation |
| --- | --- | --- | --- |
| Source outbox `ZEROCOST_AUDIT_OUTBOX_MAX_EVENTS` | 10,000 events | 100–1,000,000 | new reservations refused (`audit_backpressure`, 503) before insert or dispatch; claimed events still recorded |
| Destination `ZEROCOST_AUDIT_MAX_EVENTS` | 1,000,000 events | 1,000–100,000,000 | delivery stops (`destination_full`), nothing acknowledged, nothing deleted; the outbox fills, then backpressure |

`test_destination_saturation_leads_to_controlled_backpressure_without_loss` (destination of 4, outbox of 20): delivery stops at 4, cleanup removes nothing, new work is refused, `pending + claims <= 20`, a previously dispatched reservation still reconciles, and every pending event is still present. No provider retry: `test_audit_backpressure_never_causes_fallback_or_provider_retry`. Both limits count events, not bytes; physical size is pages plus WAL and freelist (`status` reports both). A failing audit filesystem stops delivery without loss; if the quota ledger itself cannot write, nothing is guaranteed: quota operations, reconciliation and capture fail closed together.

### 17.4 Reserved audit capacity

Claims: RESERVED 4, DISPATCHED 3, UNKNOWN with slot 2, UNKNOWN without slot 1; admission takes 5 (1 + 4). `test_every_terminal_path_fits_the_events_claimed_at_admission` checks, for normal completion, cancellation and timeout (UNKNOWN), manual slot recovery, late reconciliation, release, lease expiry and startup recovery of an orphan, that `pending + claims` never grows on a mandatory step, that each reservation produces at most 5 events, and that idempotent repeats (`finish`, `release`, `recover`, manual clear) record nothing.

- **Defect (corrected):** a repeated `finish` with usage still missing on an UNKNOWN reservation (UNKNOWN → UNKNOWN) recorded an unclaimed event each time, so repeated calls could exceed the outbox capacity. It reconciles nothing, so it is now refused with `audit_backpressure` (rolled back, ledger unchanged) when it does not fit (`outbox.bound_unclaimed`). `test_repeated_unknown_reconciliation_cannot_consume_unclaimed_capacity` fails without the bound and passes with it. The gateway itself never makes this call.
- **Capacity reduced with outstanding reservations** (`test_reducing_capacity_with_outstanding_reservations_stays_safe`): new admissions are refused, in-flight work still reconciles and is recorded, pruning is deferred, and admission resumes after delivery.

### 17.5 CLI read-only guarantees

`status`, `history` and `export` construct no `QuotaRepository` (so no migration, recovery, cleanup or evidence renewal) and open both databases with SQLite `mode=ro`. `test_cli_read_only_commands_never_create_migrate_recover_or_renew` runs them on a v4 ledger holding an expired lease and an orphaned dispatch: the database bytes are unchanged, the ledger stays v4, the states stay RESERVED and DISPATCHED, and a missing audit database is refused without creating anything. Providers are never loaded (`test_cli_loads_no_provider_code`). The export starts with the coverage record (§17.1).

### 17.6 Verification

| Command | Result |
| --- | --- |
| Full suite | PASS, `1033 passed in 33.03s` |
| Audit tests | PASS, `52 passed in 6.59s` |
| Ruff check and format | PASS (147 files) |
| `docker compose config --quiet` | PASS |
| Examples (audit, metrics, exact cache, record and replay) | PASS (audit step 13 now keeps the coverage event; step 14 checks the coverage record) |
| `git diff --check` plus untracked files; credential scan (28 files) | PASS |
| `sh scripts/validate_docker.sh` | PASS 13/13 (the probe checks the export coverage record) |

One full-suite run, before the final one, failed in `tests/integration/test_virtual_client_compat.py::test_physical_agent_keeps_exact_alias_validation` with `QuotaPersistenceError` from the ledger's monotonic-time guard. That test runs with auditing disabled and uses the real wall clock, so the guard refused a backwards step of the system clock. The test passed 5 of 5 times in isolation, and the next two full runs passed. This is a pre-existing wall-clock sensitivity, unrelated to M08.2; it was not modified.

## 18. Owner validation failure and resolution (2026-12-05)

**Owner result (macOS, owner shell umask 0077):** audit suite 51 passed and 1 failed; `audit_offline.py` PASS (15/15). No real inference and no owner database migration. The failing test was `test_unsafe_paths_and_foreign_databases_are_refused`: `os.mkdir(base / "shared", 0o750)` followed by the expectation `unsafe_permissions` gave `DID NOT RAISE AuditError`.

**Root cause (confirmed by the owner and reproduced here): an environment-dependent test fixture, not a security defect.** The mode passed to `mkdir` is filtered by the process umask. Under 0077 the requested 0750 directory is created 0700, which is genuinely private, so the production code correctly accepted it. The production check (`storage/files.py: _check_owned_private`) refuses any database directory, database or sidecar whose mode has a bit in `0o077`, or that another user owns; it never repairs them.

Actual permissions measured with a synthetic probe (temporary directory, isolated subshells; the session umask was left at 022 and no persistent configuration was touched):

| umask | `mkdir(0o750)` gives | explicit `chmod 0750` directory | created audit directory / database / `-wal` / `-shm` |
| --- | --- | --- | --- |
| 0022 | 0750 | refused `unsafe_permissions`, still 0750, nothing created | 0700 / 0600 / 0600 / 0600 |
| 0027 | 0750 | refused `unsafe_permissions`, still 0750, nothing created | 0700 / 0600 / 0600 / 0600 |
| 0077 | **0700** | refused `unsafe_permissions`, still 0750, nothing created | 0700 / 0600 / 0600 / 0600 |

**Correction (test only; no production change):** the fixture now creates the directory, then applies `chmod 0750` explicitly, and asserts the actual mode is 0750 before expecting the refusal. It then asserts the mode is still 0750 (never repaired) and that nothing was created, and finally that the same directory at 0700 is accepted with a 0600 database. No assertion was weakened.

**Review of other permission fixtures:** `test_protected_storage.py` sets every permissive mode with an explicit `os.chmod` (`test_permissive_permissions_are_refused_not_repaired` for the directory, database and sidecar, `test_group_or_world_writable_ancestor_is_refused`, `test_sticky_world_writable_ancestor_is_accepted`) and checks the resulting mode. The remaining `mkdir(mode=0o700)` and `0o600` creations request private modes that a umask can only keep or narrow; none of them expects a permissive result. No other fixture depended on the umask.

**Verification:**

| Command | Result |
| --- | --- |
| `(umask 0022; env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_audit_m08.py tests/integration/test_protected_storage.py tests/integration/test_exact_cache_m07.py tests/integration/test_record_replay_m07.py)` | PASS, `271 passed` |
| same with `umask 0027` / `umask 0077` | PASS, `271 passed` / `271 passed` |
| full suite under `umask 0077` and `umask 0027` | PASS, `1033 passed` each |
| full suite (umask 0022), audit suite, Ruff check and format, compose, 4 examples, diff checks, credential scan | PASS (`1033 passed`, `52 passed`, 147 files) |
| Docker validation | not rerun: no runtime code changed (last run PASS 13/13, §17.6) |

Status at that point: M08.2 READY_FOR_REVIEW; M08 IN_PROGRESS (superseded by §19).

## 19. Owner validation (2026-12-05)

**Owner decision:** M08.2 is **VALIDATED** within its documented offline integration and trusted-host scope. M08 remains IN_PROGRESS.

Final owner-operated macOS verification (owner-reported):

- `tests/integration/test_audit_m08.py`: 52 passed in 7.03 s;
- `examples/audit_offline.py`: PASS, all 15 steps (earlier run);
- owner umask still 0077; the permission-sensitive fixture was corrected (§18); no production security check was weakened.

Previously verified (§17.6, §18): 1033 offline tests; Docker validation 13/13; permission-sensitive tests under umasks 0022, 0027 and 0077; Ruff, compose and whitespace checks.

Not validated: no real provider, no owner ledger, audit database or backup; no live inference.

**Outstanding review items for M08.4 (retained, not implemented):**

1. the intermittent `tests/integration/test_virtual_client_compat.py::test_physical_agent_keeps_exact_alias_validation` failure (the ledger's backward-clock refusal under the real wall clock): find the root cause without weakening clock-rollback protection;
2. verify that the permanently retained audit coverage markers count toward the destination capacity (`ZEROCOST_AUDIT_MAX_EVENTS`);
3. verify the failure boundaries of audit activation and deactivation, and crash recovery across components (ledger, outbox, audit database).

The M09 audit requirements (dependency audit, image re-scan, bundled-OpenSSL review, risks accepted at M07.2) are unchanged.
