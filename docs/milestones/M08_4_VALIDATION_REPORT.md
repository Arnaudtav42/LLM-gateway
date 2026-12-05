# M08.4 Validation Report: Reliability, Fault Injection & Final Hardening

- **Status:** VALIDATED (2026-12-05, by the owner, within the documented offline integration, fault-injection and trusted-host scope; see section 20). It was READY_FOR_REVIEW until then.
- **Parent milestone:** M08 Observability & Reliability, VALIDATED by the owner on 2026-12-05.
- **Branch:** `m08-observability`.
- **Baseline:** `005c8615158d75393aad228d03f539e259b496da`, `feat(m08.3): add read-only operator diagnostics and safe recovery` (parent `3e4d9f3`; 1067 tests).
- **Commit:** committed locally on `m08-observability` after owner validation as `test(m08.4): validate cross-component reliability and crash recovery` (parent `005c861`), then fast-forwarded into `main`. Nothing was pushed.
- **Scope:**
  - The v0.1.0 functional scope is frozen.
  - No production code changed in M08.4. No new feature, mode, schema or dependency was added.
  - The changes are a test-harness correction, new regression tests, an offline example, a Docker probe step and documentation.
- **Data and system:**
  - Synthetic settings, ledgers, stores, audit databases, keys, clocks and providers only.
  - No live inference, credential, owner data or network.
  - The system clock was never changed. One read-only query of the macOS unified log was used to find the clock event in section 2.

## 0. M08.3 closure

- **Owner results recorded** in `M08_3_VALIDATION_REPORT.md` §15:
  - 34 doctor tests passed in 1.42 s;
  - `doctor_offline` PASS, 15/15;
  - accepted limitations recorded without stronger claims.
- **Status:** M08.3 marked VALIDATED in ROADMAP and CLAUDE.md.
- **Commit:** the authorized commit was created after a `set -eu` gate passed:
  - checks: exactly 1067 tests, Ruff check and format, `git diff --check`, `git diff --cached --check`, a private-artifact and credential scan of the staged files;
  - 27 files staged by name;
  - result `005c8615158d75393aad228d03f539e259b496da` with parent `3e4d9f302cf6d1785d3d7a290a7cae5c01b065bd`; working tree clean afterwards.

## 1. Reliability coverage inventory

Before adding tests, I reviewed the 1067 existing tests (42 files). Existing coverage that is adequate, and was therefore not duplicated:

| Area | Existing tests (examples) |
|---|---|
| Quota ledger and reservations | `test_quotas.py`: atomic reserve and release, multi-connection stress, duplicate requests, missing usage, overrun and clock regression, crash with OS lock (subprocess), bounded initialization lock; `test_unknown_lifecycle.py` |
| Bound dispatch and authorization | `test_security_m05.py` (27 tests): wrong identity, reused, expired or mutated reservations, forged attempts, policy drift |
| Provider dispatch, retry, fallback | `test_routing.py`: ambiguous timeout never falls back, deadline, cancellation, reconciliation failure cannot trigger fallback; `test_quota_api.py`: reconciliation failure does not repeat dispatch, storage failure prevents the call, cooldown without retry; `test_gateway.py`: provider errors are not retried |
| Streaming | `test_stream_m06.py`: incomplete stream is UNKNOWN, cancellation is UNKNOWN, partial virtual stream never falls back, deadline; Gemini stream interruption tests |
| Evidence | `test_quota_evidence_renewal.py` (22); expired-evidence tests in `test_quotas.py` and `test_routing.py` |
| Protected storage, record and replay, cache | `test_protected_storage.py` (48), `test_record_replay_m07.py` (35), `test_exact_cache_m07.py` (43): tampering, wrong key, substitution, budget, expiry replacement, concurrent misses, duplicate recordings, write failure after COMMITTED without retry, cache never evicts recordings |
| Metrics | `test_metrics_m08.py` (38): collector failure never prevents reconciliation, in-flight drift, terminal-once, cancellation |
| Audit outbox and destination | `test_audit_m08.py` (50): atomic migration, crashes before and after the destination commit, conflicting duplicates, concurrent drains, capacity, backpressure, unsafe deactivation |
| Diagnostics and recovery | `test_doctor_m08.py` (34) |
| Offline isolation | `test_execution_modes_m07.py` (fresh interpreter with network audit), replay touches no quota, cache hit requires current authorization |

**Gaps found.** These are what the new tests cover:

1. The clock root cause, and backward steps at service level (before dispatch and after dispatch).
2. Real cross-process locking for recovery: the M08.3 tests used threads in one process.
3. Real process termination at each gateway lifecycle point. The existing coverage was a monkeypatched exception plus one ledger-only subprocess.
4. Real SQLite lock contention at admission and at reconciliation.
5. Unusable ledgers at service level.
6. Audit activation and deactivation interrupted by a process kill.
7. Coverage-marker capacity.
8. Combined saturation with recovery and pruning.
9. Collector failure during streams with audit.
10. Sanitization across all failure paths at once.

## 2. Backward-clock investigation (M08.2 item 1)

**Original failure.** Recovered from the session transcript: the full-suite run of 2026-12-05 at 18:15:16–18:15:51 UTC failed with `1 failed, 1032 passed in 33.10s`. The traceback was `test_physical_agent_keeps_exact_alias_validation` → `QuotaRepository.dispatch` (`repository.py:731`) → `_time(conn, write=True)` → `QuotaPersistenceError`.

**Root cause: actual system clock movement. VERIFIED.** The macOS unified log (`/usr/bin/log show`, read-only, process `timed`) shows, inside that run's window:

```
19:15:47.565 timed  settimeofday({0x6b1454d3,0x87478}) == 0
19:15:47.565 timed  Setting system time to Sat Dec  5 19:15:47 2026 from TMTimeSynthesizer
19:15:47.601 timed  cmd,apply,src,settimeofday,...,adjust,-0.055754066,success,1
```

The log shows local time (CET, UTC+1), so 19:15:47 local is 18:15:47 UTC. `timed` stepped the wall clock back by 55.754 ms after an NTP exchange. The test uses the real wall clock. Its `reserve` stored `last_time` from before the step, and its `dispatch` sampled a time after the step, within the 55.75 ms window. The ledger correctly refused.

**Causes ruled out, with evidence:**

| Candidate cause | Ruled out because |
|---|---|
| A test fixture | Every ledger in the suite uses `datetime.now(timezone.utc)` by default, and `_time` is the only writer of `metadata.last_time` |
| Concurrent sampling order | The failure was in one process with sequential operations. Write transactions sample the clock after `BEGIN IMMEDIATE`, and read transactions establish the snapshot before the clock read. Both are now proven across processes (below) |
| Timestamp precision | `datetime.now` floors to microseconds, and `timestamp()` is a correctly rounded integer division, so it is monotone non-decreasing |
| A production timing defect | None found. Mutation checks confirm that the order is load-bearing |

**What the failure means operationally.** A gateway running on a host whose clock steps backward refuses quota operations for at most the step size. Here that would have been 55.75 ms: requests fail closed with HTTP 503 `quota_persistence`.
- **Refusal before dispatch:** no provider call is made. The best-effort release meets the same refusal, so the reservation stays RESERVED until its lease expires, then becomes EXPIRED without charge.
- **Refusal at reconciliation:** the attempt stays DISPATCHED and is recovered as UNKNOWN with its estimate charged.
- **Recommendation:** OPERATIONS §5 recommends clock slewing rather than stepping on hosts that run the gateway.

**Correction (test harness only; production unchanged).** The autouse fixture `host_clock_steps_isolated` in `tests/conftest.py`:
- gives in-process tests whose ledgers use the *default* clock a real UTC wall clock that never goes below its own previous reading;
- leaves alone tests that inject clocks (every rollback test) and child processes;
- leaves the production default `utc_now` and the ledger guard untouched.

This removes a host NTP event from tests that are not about clocks. It does not hide the refusal, which is now tested directly.

**Required checks:**

| Check | Test | Result |
|---|---|---|
| Genuine backward movement refused | `test_observed_backward_step_before_dispatch_is_refused_without_a_provider_call` (the exact 55.754 ms step at the observed point), `test_backward_step_after_dispatch_is_conservative_and_never_retried`, `test_restart_keeps_rollback_protection_and_windows` | PASS |
| No false backward reading from sampling order | `test_a_commit_between_snapshot_and_clock_read_is_not_a_false_rollback`: deterministic, another process commits a newer time at the reader's clock call | PASS. Mutation (clock sampled before the snapshot): 3/3 FAIL |
| The same, under load | `test_concurrent_processes_never_see_a_false_backward_clock`: 4 writer processes × 40 lifecycles and 3 reader processes × 400 reads on one global, strictly increasing clock | PASS. Mutation detected 2 of 5 runs only (a stress test, not proof) |
| Evidence expiry still enforced | `test_expired_evidence_stays_refused_when_the_clock_steps_behind_the_ledger` | PASS |
| Windows not reset or extended | `test_restart_keeps_rollback_protection_and_windows`: usage still counted, `earliest_release_at` unchanged, release at the window end | PASS |
| Restart keeps the protection | the same test, using a new repository after the step | PASS |
| The original test repeated | `test_virtual_client_compat.py` run 20 times | 20/20 PASS |

**Limitation (documented, not changed).** Rollback detection is relative to the last *committed* ledger time. A refused transaction commits nothing. So a step back that lands after the last commit is not detectable by the ledger, and evidence that expired since then can look valid again. This is inherent to a wall-clock guard on a trusted host.

## 3. Recovery and gateway startup concurrency (§5)

All cases use separate processes (`subprocess`), with pipes for coordination and SIGKILL for interruption.

| Scenario | Test | Result |
|---|---|---|
| Gateway active (another process holds a DISPATCHED worker lock), recovery requested | `test_another_process_holding_dispatched_work_blocks_recovery`: `release-slot` refused `gateway_active`; `recover-orphans` leaves the active dispatch DISPATCHED; after the holder is SIGKILLed it becomes UNKNOWN and the slot can then be released; charges unchanged | PASS. Mutation (check removed): FAIL |
| Recovery active, gateway startup attempted | `test_gateway_startup_during_recovery_and_interrupted_recovery`: with the recovery paused inside `BEGIN IMMEDIATE` (lock held, `UPDATE` pending), startup and admission are refused within the bounded timeout (0.2 s) and nothing is reserved | PASS |
| Recovery interrupted before commit | the same test, `[kill]`: ledger and outbox identical to before, slot still held | PASS |
| Recovery completed (commit), restart after recovery | the same test, `[commit]`: exactly one `concurrent_marker_cleared` event in the same transaction; the restarted gateway admits work; the UNKNOWN charge survives | PASS |
| Recovery interrupted *after* commit | covered by `[commit]` plus `test_recovery_committed_while_the_destination_is_down_is_delivered_once`: the CLI process exits after its commit, and the state and pending event are durable | PASS |
| Two recovery processes, same reservation | `test_two_recovery_processes_release_a_slot_exactly_once`: 5 rounds, two processes released by one stdin barrier; exactly one succeeds each round and the other is refused (`no_concurrent_slot` or `in_progress`); one audit event; charges unchanged | PASS (5/5 rounds, repeated 10 times) |
| Audit-enabled recovery with the destination unavailable | `test_recovery_committed_while_the_destination_is_down_is_delivered_once`: recovery never waits for audit; the event stays pending; it is delivered once after restore; a re-drain sends nothing | PASS |

**Lock scope (reviewed).** `release_concurrent_marker` holds the ledger write lock (`BEGIN IMMEDIATE`) from validation to commit:
- No dispatch, admission or startup can interleave, since each needs the same write lock.
- The reservation's execution lock is held across the guarded `UPDATE`.
- The gateway-activity probe runs inside the transaction.

The lock therefore covers the actual recovery operation, not only a preliminary check.

**Limitations:**
- POSIX `flock` and SQLite locking protect processes on one host, on a local filesystem.
- Several machines sharing a ledger over a network filesystem are an unsupported deployment, and no distributed lock was added.
- The operator must still establish that the provider request has terminated before `release-slot`.

## 4. Provider interruption and reconciliation (§6)

**Real process termination:** `test_gateway_process_killed_at_each_lifecycle_point`.
- **Setup:** a real `CompletionService` runs in a child process with auditing enabled, a CONCURRENT limit and a provider that records each call in a file. The child is SIGKILLed at an announced point.
- **Restart:** a new gateway instance serves one new request, whose admission runs orphan recovery.

| Kill point | Provider calls | State after kill | State after restart | Slot | Charges |
|---|---|---|---|---|---|
| Reserved and locked, before DISPATCHED | 0 | RESERVED | RESERVED (until lease expiry, then EXPIRED without charge) | none | estimate held, nothing consumed |
| At the provider | 1 | DISPATCHED | UNKNOWN | kept | estimate, never zero |
| Provider answered, before reconciliation | 1 | DISPATCHED | UNKNOWN | kept | estimate; the lost usage is never invented |
| After reconciliation, before the response | 1 | COMMITTED | COMMITTED | released | the provider usage |

**In every case:**
- the old provider is never called again (no duplicate call, no retry);
- the audit history delivered after restart ends in the ledger's state;
- no usage is invented for lost work.

Results: PASS (4/4; the file repeated 10 times).

**Existing coverage, reused rather than duplicated:**
- timeouts before and after dispatch (`test_ambiguous_timeout_never_falls_back`, `test_deadline_cancels_without_fallback`, `test_monotonic_deadline_rechecked_before_dispatch`);
- transport interruption and malformed responses (`test_adapter_missing_usage_and_malformed_response`, `test_real_transport_rejects_malformed_response`, `test_transport_interruption_after_text_is_unknown_and_not_retried`);
- cancellation during execution and streaming (`test_cancellation_does_not_trigger_fallback`, `test_active_stream_holds_concurrency_and_cancellation_is_unknown`);
- missing usage (`test_missing_usage_retains_estimate_and_releases_known_completed_slot`);
- no recording or cache entry from ambiguous results (`test_ineligible_live_results_are_returned_but_never_stored`, `test_failed_or_tool_call_responses_are_never_recorded`).

## 5. SQLite failure handling (§7)

| Category | Scenario | Test | Result |
|---|---|---|---|
| Lock contention (real) | another connection holds `BEGIN EXCLUSIVE` at admission | `test_ledger_lock_contention_is_bounded_and_dispatches_nothing`: 503 `quota_persistence` after the bounded timeout, no reservation, no provider call | PASS |
| Lock contention (real) | lock held while the gateway reconciles | `test_lock_contention_during_reconciliation_keeps_the_attempt_and_never_retries`: 503, one provider call, DISPATCHED, then UNKNOWN with the estimate at the next admission | PASS |
| Read-only database file | mode 0400 | `test_unusable_ledgers_fail_closed_before_any_dispatch[read_only_file]`: 503, no call, bytes unchanged | PASS |
| Corrupt database | valid header, garbage pages | `[corrupt]`: 503, no call, bytes unchanged | PASS |
| Unsupported database | `user_version` 99 | `[future_schema]`: 503, no call, schema and rows unchanged | PASS (see observation) |
| Interrupted initialization | process killed inside the v4→v5 activation transaction | `test_activation_killed_before_commit_leaves_the_v4_ledger_intact` | PASS |
| Injected failure, rollback | existing `test_failed_migration_rolls_back_completely`, `test_refused_and_rolled_back_transactions_produce_no_event` (including a failed commit) | existing | PASS |
| Restart after failed reconciliation | the contention case above, and the `finish` kill point (section 4) | above | PASS |
| Logical capacity exhaustion | outbox and destination capacity (section 7) | below | PASS |
| Physical filesystem failure | disk full, I/O errors, power loss | not simulated | NOT_VERIFIED |

**Separate stores.** The ledger is tested separately from protected storage (existing wrong-key, substitution, budget and failed-write tests) and from the audit destination (unavailable, full, busy).

**Observation (not a defect, not changed).** On a ledger in DELETE journal mode with an unsupported future `user_version`, initialization switches the journal mode to WAL before it checks the version. Header bytes 18–19 change, but no table, row or version does, and the request fails closed. A newer gateway writes WAL ledgers in any case. This is recorded for the M09 review.

**Not claimed:**
- If the ledger cannot write, accounting durability cannot be guaranteed. The gateway refuses (503) and never acts as if reconciliation succeeded.
- A simulated error does not prove recovery from every real disk failure.

## 6. Audit coverage capacity (M08.2 item 2)

`test_coverage_markers_count_toward_destination_capacity`:
- **Setup:** `max_events=4` and two activation/deactivation cycles. The four permanent markers fill the destination.
- **What happens next:**
  - the next `coverage_started` stays pending with `destination_full`;
  - cleanup, even far in the future, removes nothing, because markers are never removed;
  - further work fills the outbox until new reservations meet `audit_backpressure` before dispatch.
- **Result:** markers count toward `ZEROCOST_AUDIT_MAX_EVENTS`, and repeated cycles cannot bypass the limit. Raising the capacity delivers everything, with nothing lost. PASS.
- **Documented consequence** (OPERATIONS §5): every activation and deactivation permanently uses one destination slot. With the default capacity of 1,000,000 this is negligible. With a very small capacity, the operator must raise it or archive. No automatic removal exists.

## 7. Audit activation and deactivation (M08.2 item 3)

**Activation:**

| Interruption | Test | Result |
|---|---|---|
| Before the migration commit (SIGKILL inside the transaction) | `test_activation_killed_before_commit_leaves_the_v4_ledger_intact`: still v4, no audit tables, rows unchanged; a later activation creates one coverage event | PASS |
| After the migration, before delivery, with the destination unusable | `test_activation_committed_before_delivery_with_the_destination_down`: the process exits after the commit; the coverage event is pending; an unsafe destination is refused and nothing is created there; after correction it is delivered once | PASS |
| During coverage-event creation (injected) | existing `test_failed_migration_rolls_back_completely` (an injected statement failure in the same transaction) | PASS |

**Deactivation:**

| Interruption or state | Test | Result |
|---|---|---|
| Before the termination commit (SIGKILL) | `test_deactivation_interrupted_by_a_process_kill[before-commit]`: still active, nothing fabricated | PASS |
| After the commit, before delivery (SIGKILL) | `[after-commit]`: `coverage_ended` pending; restart with auditing disabled is allowed and accounting works without uncovered capture; delivered later; reactivation is a new epoch (periods `[1, 2]`) | PASS |
| After the destination commit, before acknowledgment | `test_coverage_end_delivered_but_not_acknowledged_is_never_duplicated` | PASS |
| Destination at capacity, pending events, RESERVED, DISPATCHED, UNKNOWN with an accepted gap | existing `test_unsafe_deactivation_is_refused_and_an_accepted_end_is_recorded_accurately` and related final-review tests | PASS (existing) |

**Delivery:** the existing tests cover the crash before the destination commit, the crash after it, conflicting duplicates and concurrent drains. They were reviewed, and no duplicate was added. The at-least-once contract is unchanged.

## 8. Backpressure and mandatory reconciliation (§9)

`test_saturated_audit_never_blocks_mandatory_work_or_loses_history`, in this order:
- A full destination (`max_events=2`).
- An outbox sized to refuse new admissions: 20 refused admissions add no event.
- Capacity reduced below what is owed: the DISPATCHED reservation still reconciles, and the UNKNOWN slot is still released, both using events claimed at admission.
- Pruning is deferred with no room, so the UNKNOWN history is kept.
- Exactly two events were added (the commit and the marker clear).
- After the capacity is raised, everything is delivered, and the destination history ends in the ledger states.

Result: PASS. Existing tests cover the remaining combinations (reduced capacity, delayed delivery, repeated UNKNOWN). Ledger write failure is reported separately in section 5.

## 9. Protected storage (§10)

**Already covered by M07 tests (reviewed; no duplication):**
- write failure after COMMITTED, without retry, for both cache and recording;
- unavailable storage before dispatch;
- integrity failure during lookup and replay;
- wrong key and database substitution;
- logical exhaustion;
- expired replacement and concurrent misses;
- duplicate recordings;
- cache writes that never evict recordings.

**Added:** the offline example demonstrates a storage write failure after COMMITTED with auditing and restart (steps 8–9). The v0.1.0 concurrency policy (no single-flight) is unchanged.

## 10. Metrics failure isolation (§11)

**Existing coverage:** the M08.1 tests cover reconciliation, in-flight drift, terminal-once and cancellation under collector failure.

**Added:** `test_metrics_failure_during_streams_never_blocks_accounting_or_audit`:
- every labelled metric update fails during a complete stream and an interrupted stream;
- the ledger reconciles (COMMITTED, then UNKNOWN);
- audit events are captured and match the ledger;
- the complete stream ends with `[DONE]` and the interrupted one does not;
- no failure text appears in the exposition.

Metrics remain best-effort. No claim is made after arbitrary collector corruption.

## 11. Offline isolation and security on failure (§12–13)

**Offline isolation (reconfirmed, existing tests):**
- `test_default_app_serves_mock_in_a_fresh_interpreter_with_network_audited`, `test_mock_ignores_a_live_capable_service_and_never_touches_it`;
- `test_replay_touches_no_quota_cooldown_routing_or_credential`, `test_replay_never_falls_back_on_miss_or_error`;
- `test_a_hit_requires_the_current_authorization`, `test_a_hit_is_served_while_quota_is_exhausted`;
- the doctor and admin read-only tests;
- `test_cli_loads_no_provider_code`.

All child processes in the new tests deny sockets and DNS.

**Security on failure.** `test_failure_paths_disclose_no_secret_payload_or_identifier` injects a synthetic sentinel into:
- a provider exception;
- a ledger SQLite error inside the outbox capture;
- an audit destination failure.

It then checks the following outputs:
- HTTP responses;
- logs (DEBUG);
- stdout and stderr;
- the metrics exposition;
- the ledger audit status, the outbox rows and the audit store statistics;
- `quotas.admin unresolved`;
- the doctor report.

None of them contains the sentinel, a key, the prompt, the credential, the account, a path, the request fingerprint or a traceback. PASS.

## 12. Defects

- **Production defects found: none.** Two suspected defects were investigated and disproved; neither was a production defect:
  1. **The backward-clock failure:** the cause was a genuine host clock step (section 2).
  2. **The first run of the cross-process recovery test:** the test's own setup let admission recover the "active" dispatch before the holder process took its lock. The test was corrected, and a direct reproduction confirmed that cross-process detection works.
- **Corrected:** the test-harness sensitivity to host clock steps (section 2). The regression for the refusal itself is the reproduction test.
- **Observation for M09:** the journal-mode switch before the schema check (section 5).

## 13. Reliability acceptance matrix

Coverage types: **P** = actual process interruption (SIGKILL) or a separate process; **I** = injected failure in process; **R** = real resource condition (SQLite lock, file mode, corrupt bytes).

| # | Scenario | Expected invariant | Test or demonstration | Type | Result | Known limitation |
|---|---|---|---|---|---|---|
| 1 | Clock steps back 55.75 ms before dispatch | refused, no provider call, no charge | `test_observed_backward_step_before_dispatch_...` | I | PASS | refusal lasts at most the step size |
| 2 | Clock steps back after dispatch | DISPATCHED, then UNKNOWN; no retry | `test_backward_step_after_dispatch_...` | I | PASS | |
| 3 | Restart with the clock behind | every operation refused; windows intact | `test_restart_keeps_rollback_protection_and_windows` | I | PASS | detection relative to the last commit |
| 4 | Concurrent sampling order | no false refusal | deterministic plus stress tests | P | PASS | stress detects mutations probabilistically |
| 5 | Expired evidence and a clock step | stays refused | `test_expired_evidence_stays_refused_...` | I | PASS | a step after the last commit is undetectable |
| 6 | Recovery while the gateway is active | refused `gateway_active`; active work untouched | `test_another_process_holding_...` | P | PASS | one host only |
| 7 | Startup during recovery | bounded refusal; no reservation | `test_gateway_startup_during_recovery_...` | P | PASS | |
| 8 | Recovery killed before commit | nothing changed | `...[kill]` | P | PASS | |
| 9 | Recovery committed, restart | slot freed once; charge kept; audit agrees | `...[commit]` | P | PASS | |
| 10 | Two concurrent recoveries | exactly one succeeds | `test_two_recovery_processes_...` (5 rounds × 10 runs) | P | PASS | |
| 11 | Recovery with the destination down | committed; delivered once later | `test_recovery_committed_while_...` | P+R | PASS | |
| 12 | Gateway killed before DISPATCHED | 0 calls; RESERVED, then EXPIRED | `test_gateway_process_killed_...[dispatch]` | P | PASS | estimate held until lease expiry |
| 13 | Gateway killed at the provider | 1 call; UNKNOWN; slot kept; no retry | `...[provider]` | P | PASS | the operator must confirm termination |
| 14 | Killed before reconciliation | UNKNOWN; no invented usage | `...[finish]` | P | PASS | actual usage is lost (conservative) |
| 15 | Killed after reconciliation | COMMITTED preserved | `...[after-finish]` | P | PASS | the client got no response |
| 16 | Ledger lock contention at admission | 503; no call | `test_ledger_lock_contention_...` | R | PASS | |
| 17 | Contention at reconciliation | DISPATCHED, then UNKNOWN; no retry | `test_lock_contention_during_reconciliation_...` | R | PASS | |
| 18 | Read-only, corrupt or future ledger | 503; no call; content unchanged | `test_unusable_ledgers_...` | R | PASS | journal-mode observation |
| 19 | Activation killed before commit | v4 intact | `test_activation_killed_...` | P | PASS | |
| 20 | Activation committed, destination unusable | pending, delivered once later | `test_activation_committed_...` | P+R | PASS | |
| 21 | Deactivation killed before or after commit | no fabrication; end pending; new epoch | `test_deactivation_interrupted_...` | P | PASS | |
| 22 | Coverage markers at capacity | count toward the limit; backpressure; no loss | `test_coverage_markers_count_...` | I | PASS | operator must raise the capacity |
| 23 | End delivered, not acknowledged | no duplicate | `test_coverage_end_delivered_...` | I | PASS | |
| 24 | Saturated outbox and destination | refusal before dispatch; mandatory work proceeds; nothing lost | `test_saturated_audit_...` | I | PASS | |
| 25 | Metrics failure during streams | accounting and audit intact | `test_metrics_failure_during_streams_...` | I | PASS | metrics are best-effort |
| 26 | Failure-path sanitization | no secret, payload, identifier or path | `test_failure_paths_disclose_...` | I | PASS | |
| 27 | Storage failures (M07 set) | COMMITTED kept; no retry; no plaintext | existing M07 tests plus example steps 8–9 | I | PASS (existing) | no single-flight (v0.1.0 policy) |
| 28 | Offline isolation | no transport, credential or ledger | existing M07, M08.2 and M08.3 tests | P (fresh interpreter) | PASS (existing) | |
| 29 | Physical disk full, I/O error, power loss | durability | none | none | NOT_VERIFIED | simulated errors do not prove this |
| 30 | Multi-host ledger sharing | | none | none | DEFERRED (unsupported deployment) | needs distributed coordination (out of scope) |

## 14. Verification (2026-12-05, this machine)

All checks ran from `set -eu` scripts.

| Check | Command | Result |
|---|---|---|
| Full suite | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: 1098 passed in 40.43 s (1067 + 31) |
| Full suite under umask 0077 | `sh -c 'umask 077 && env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider'` | **PASS**: 1098 passed in 40.41 s |
| Reliability suite | `... pytest -q -p no:cacheprovider tests/integration/test_reliability_m08.py` | **PASS**: 31 passed |
| Reliability suite repeated | 10 runs | **PASS**: 10/10 |
| Existing concurrency tests repeated | 5 tests, 10 runs | **PASS**: 10/10 |
| Previously intermittent test repeated | `tests/integration/test_virtual_client_compat.py`, 20 runs | **PASS**: 20/20 |
| Mutation checks | clock sampled before the snapshot; `gateway_active` check removed | **detected**: 3/3; 1/1 (production code restored, `git diff` empty) |
| Ruff | `ruff check .` and `ruff format --check .` | **PASS** |
| Compose | `docker compose config --quiet` | **PASS** |
| Docker | `sh scripts/validate_docker.sh` | **PASS**: 15/15; step 13/15 is the M08.4 reliability probe (SIGKILL inside the `--network none` image) |
| Examples | `reliability_offline` (15/15), `doctor_offline`, `audit_offline`, `metrics_offline`, `exact_cache_offline`, `record_replay_offline` | **PASS** |
| Whitespace and credential scan | `git diff --check`, untracked-file checks and a pattern scan of 13 changed and new files | **PASS**: clean, no private artifact |
| Production code | `git status --porcelain -- src/` | **PASS**: unchanged since `005c861` |


## 15. Changed files

**Modified:**
- `tests/conftest.py` (the clock-harness fixture);
- `scripts/docker_probe.py` (the `reliability` probe);
- `scripts/validate_docker.sh` (15 steps; step 13 is reliability);
- `CLAUDE.md`, `README.md`;
- `docs/`: `ROADMAP.md`, `ARCHITECTURE.md`, `SECURITY.md`, `OPERATIONS.md`, `TESTING.md`.

The M08.3 report's owner-validation section was written before, and committed in, `005c861`.

**New:**
- `tests/integration/test_reliability_m08.py`
- `examples/reliability_offline.py`
- `docs/milestones/M08_4_VALIDATION_REPORT.md`

**Unchanged:** all of `src/`.

## 16. Known limitations

- **Locking:** local-host process locking only; multi-host sharing is unsupported.
- **Clock:**
  - rollback detection is relative to the last committed ledger time;
  - clock steps cause brief fail-closed refusals.
- **Physical storage:** disk-full, I/O-error and power-loss durability are not verified. The ledger fails closed, but nothing guarantees reconciliation when the ledger cannot write.
- **Audit:**
  - coverage markers occupy destination capacity permanently;
  - no tamper evidence.
- **Operator confirmation:** still required for `release-slot`.
- **Metrics:** best-effort.
- **Backups:** not tested on real owner data.
- **Provider side:** billing and quota remain NOT_VERIFIED.

## 17. Owner-operated offline commands

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_reliability_m08.py
sh -c 'umask 077 && env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_reliability_m08.py'
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/reliability_offline.py
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check . && env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet && sh scripts/validate_docker.sh
```

## 18. Final verification results

The final run (`set -eu` script, HEAD `005c861`, working tree with the M08.4 changes):

| Check | Result |
|---|---|
| Full suite | 1098 passed in 40.43 s |
| Full suite, umask 0077 | 1098 passed in 40.41 s |
| Reliability suite | 31 passed in 6.24 s |
| Ruff check and format | all checks passed; 158 files already formatted |
| Compose | `docker compose config --quiet`: ok |
| Examples | six PASS (`reliability_offline` 15/15) |
| `src/` | unchanged |
| Whitespace | `git diff --check` and untracked files: ok |
| Credential and private-artifact scan | clean |
| Docker | 15/15 PASS (run on the final code; only documentation changed afterwards) |

**Not run here:** owner-operated validation (NOT VERIFIED until the owner runs it) and physical disk-failure testing (NOT_VERIFIED).

## 19. Remaining M09 release requirements and audit items

**Unchanged from earlier milestones:**
- dependency audit;
- re-scan of the container image;
- review of the bundled OpenSSL;
- review of the risks accepted at M07.2.

**Added by M08.4:**
1. **Clock:** decide whether to document or require clock slewing on gateway hosts, and whether to keep the current fail-closed behaviour for small steps (it is kept now).
2. **Journal mode:** review the journal-mode switch before the schema check on unsupported ledgers (observation, section 5).
3. **Physical storage:** decide whether physical storage-failure testing (for example a size-limited filesystem in Docker) belongs in the release audit.
4. **Coverage-marker capacity:** review the policy for coverage markers at capacity (archive or export guidance).
5. **Unchanged scope:** the v0.1.0 deployment scope stays single host, local filesystem.

## 20. Owner validation (2026-12-05)

Owner-operated on macOS:

- full offline suite: **1098 passed in 41.36 s**;
- `tests/integration/test_reliability_m08.py`: **31 passed in 7.76 s**;
- `examples/reliability_offline.py`: **PASS**, all 15 demonstration checks.

Scenarios the owner confirmed:
- a simulated provider timeout with one attempt and no retry;
- conservative UNKNOWN accounting;
- restart preserving the UNKNOWN charge and the held slot;
- audit destination unavailable, with pending events retained in the ledger outbox;
- idempotent audit delivery without duplication;
- a protected-storage write failure after COMMITTED, with no repeated provider call;
- a metrics failure that prevents neither accounting nor audit capture;
- recovery releasing only the permitted slot, with UNKNOWN charges unchanged;
- a 55.754 ms backward clock step refused;
- no network attempt and no provider SDK loaded;
- no sensitive payload or secret exposed.

The `cache_not_stored` diagnostic printed by step 8 is expected.

Previously verified: Docker offline validation 15/15, six offline examples, Ruff and compose, repeated concurrency tests, production source unchanged during M08.4.

**Accepted limitations (no stronger guarantee is claimed):**
- single-machine deployment with a local filesystem;
- physical disk failure and power-loss durability remain NOT_VERIFIED;
- metrics are best-effort observational data;
- real-provider RECORD and CACHE validation remains deferred;
- host clock rollback can temporarily refuse work, and repeated clock corrections may prolong refusals;
- permanent audit coverage markers consume capacity;
- manual UNKNOWN slot recovery requires operator confirmation of provider-side termination.

All outstanding security audit items (section 19 and the ROADMAP M09 list) are preserved.

**Decision:** M08.4 VALIDATED. M08 VALIDATED.
