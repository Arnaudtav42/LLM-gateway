# M08.3 Validation Report: Operator Diagnostics & Safe Maintenance

- **Status:** VALIDATED (2026-12-05, by the owner, within the documented offline integration and trusted-host scope; see section 15). It was READY_FOR_REVIEW until then.
- **Parent milestone:** M08 Observability & Reliability, still IN_PROGRESS.
- **Branch:** `m08-observability`.
- **Baseline:** `3e4d9f302cf6d1785d3d7a290a7cae5c01b065bd`, `feat(m08.2): add durable transactional quota audit history` (parent `34fa176`; 1033 tests).
- **Commit:** committed locally on `m08-observability` after owner validation as `feat(m08.3): add read-only operator diagnostics and safe recovery` (parent `3e4d9f3`). Nothing was pushed.
- **Scope of verification:** offline only, with synthetic settings, ledgers, stores, audit databases and keys. There was no live inference, no provider credential and no network access. No owner configuration, database, backup or storage key was read or used.

## 0. M08.2 closure

- **Owner results recorded:** 52 audit tests passed in 7.03 s under umask 0077, after the fixture correction (explicit `chmod`, then a mode assertion).
- **Status:** M08.2 marked VALIDATED in ROADMAP and CLAUDE.md, on the owner's decision.
- **Commit:** the authorized local commit was created after every `set -eu` check passed:
  - hash `3e4d9f302cf6d1785d3d7a290a7cae5c01b065bd`;
  - message `feat(m08.2): add durable transactional quota audit history`;
  - parent `34fa176`;
  - 28 files, 1033 tests.
- **Retained:** the three M08.4 review items are recorded in ROADMAP (see section 14). The M09 items are unchanged.

## 1. Doctor architecture

**Modules:**
- `src/zerocost_gateway/doctor.py`: the CLI (argument parsing, rendering, exit codes).
- `src/zerocost_gateway/diagnostics/checks.py`: the checks.

**Execution:**
- `run(settings, now=..., integrity=...)` evaluates the components in a fixed order: configuration, evidence, quota, storage, audit.
- Each component runs inside `_guarded`:
  - a `GatewayError` becomes `<component>.unavailable` (ERROR);
  - any other exception becomes `<component>.internal_error` (ERROR, `internal_failure: true`) and its message is never shown.
- A failure in one component never hides the others.

**Each check carries:**
- `id`
- `component`
- `status`: OK, WARNING, ERROR, DISABLED, NOT_APPLICABLE or NOT_VERIFIED
- `basis`: `local_fact`, `owner_attested`, `recorded_evidence` or `not_verified`
- `summary`
- `details` (enumerated fields only)
- an optional `action`

**Summary and bounds:**
- The summary status is the worst of ERROR and WARNING; otherwise it is OK.
- NOT_VERIFIED, DISABLED and NOT_APPLICABLE are counted but never raise the status.
- Output is bounded: at most 64 targets and 32 limits per target are listed, and any others are counted.

**Read-only interfaces used:**

| Interface | Read-only behaviour |
|---|---|
| `QuotaRepository(read_only=True)` | SQLite `mode=ro`, no initialization, recovery or pruning |
| `QuotaRepository.inspect()` | SELECT statements and an optional `PRAGMA quick_check` in one read transaction |
| `QuotaRepository.reservation()` | SELECT only |
| `QuotaRepository.lock_held()` | opens an existing lock file and probes it with a non-blocking `flock`; never creates the file |
| `manager_for(read_only=True)` | the repository clock is pinned to the doctor's `now` |
| `ProtectedStore(read_only=True)` | uses `files.check_open_only`, opens with `mode=ro`, verifies the binding, runs `quick_check`, refuses any write transaction; nothing is decrypted |
| open-only `AuditStore` | `check_open_only` (the tightening in section 5) |

## 2. CLI and exit codes

```sh
python -m zerocost_gateway.doctor [--json] [--skip-integrity]
```

| Exit code | Meaning |
|---|---|
| 0 | every check OK, DISABLED, NOT_APPLICABLE or NOT_VERIFIED |
| 1 | at least one WARNING and no ERROR |
| 2 | at least one ERROR |
| 3 | internal failure (an unexpected exception in a component; sanitized) |
| 64 | usage error |

**Output modes:**
- The human output is a sorted table with the summary first.
- `--json` returns this contract:
  - `doctor_version` (1);
  - `generated_at` (UTC ISO 8601);
  - `read_only: true`;
  - `label`;
  - `summary` (`status`, `counts`, `internal_failure`);
  - `checks`.

**Invalid settings:**
- They produce a single `configuration.settings` ERROR that names the settings only.
- The value is never echoed. A test uses a canary value to check this.

## 3. Read-only guarantees

The doctor never:
- creates or migrates a database, directory or lock file;
- recovers orphans, expires leases, prunes or renews evidence;
- drains, cleans up, activates or deactivates audit coverage;
- decrypts or cleans up protected storage;
- builds a provider adapter, resolves a credential or opens a socket.

**Verified by tests:**
- database bytes, schema version and file listings are compared before and after;
- no lock file appears;
- the audit outbox, audit database and storage files are unchanged;
- a subprocess check shows that the doctor and `quotas.admin` load no `litellm`, `httpx`, `openai`, provider or credential module;
- the test suite blocks sockets and DNS.

**Documented limitation:** opening a WAL-mode ledger read-only can create the `-wal` and `-shm` sidecar files SQLite needs. Database contents are never written.

## 4. Configuration and evidence

**Configuration checks:**
- `configuration.mode`
- `configuration.paid_fallback`
- `configuration.authentication`
- `configuration.live_authorization`
- `configuration.registry` (the registry is loaded only in LIVE modes, and its policies are checked)

**Evidence handling:**
- Outside LIVE modes, evidence is NOT_APPLICABLE.
- Registry targets are evaluated by the authoritative `security.guard.enforce_registry`; a legacy single target by `guard.enforce`.
- The doctor reports the guard's decision with:
  - the validity state (valid, expiring within 25 % of the window, expired);
  - the time to expiry;
  - the claims;
  - what was verified locally and what was not.
- Owner-attested sources are labelled `owner_attested`, and recorded evidence `recorded_evidence`.
- `evidence.provider_side` is always NOT_VERIFIED.
- Renewal is guidance text only: the doctor never renews evidence.

## 5. Quota and timestamps

**Checks:**
- `quota.ledger`: schema, integrity, and the ledger clock ahead of the wall clock.
- `quota.reservations`:
  - orphaned dispatches;
  - UNKNOWN reservations with and without a concurrent slot;
  - expired leases;
  - held dispatch locks;
  - the matching `quotas.admin` actions.
- `quota.cooldowns`
- `quota.policy`
- `quota.limit_evidence`
- `quota.<alias>`, one check per target. For each limit it reports:
  - committed;
  - conservative UNKNOWN;
  - in-flight reserved;
  - remaining;
  - the window type and the renewal times.

**Times (all UTC ISO 8601, with a relative form):**
- Fixed and calendar windows: `reset_at`.
- Rolling windows:
  - `earliest_release_at`: the oldest counted event plus the window;
  - `full_release_at`: the newest counted event plus the window, or `null` while work is in flight.
- `quotas status` gained `as_of`.

**How the times are computed:** `QuotaRepository._availability` adds `window`, `earliest_release_at` and `full_release_at`. They are presentation-only, derived from the same counted rows, and enforcement does not read them. There is no change to quota enforcement and no schema migration.

## 6. Storage and audit

**Storage:**
- DISABLED when not configured.
- Configuration errors are reported without values.
- A missing store is a WARNING when caching or recording is enabled, and OK otherwise.
- Wrong keys and unsafe permissions are ERROR.
- Statistics reported: entries per category, budget use (WARNING at 90 % or more), expired entries, and the nonce counter (WARNING at 90 % or more).
- Nothing is decrypted or cleaned up.

**Audit checks:**

| Check | Reported |
|---|---|
| `audit.configuration` | configuration; a disabled configuration on an active ledger is ERROR |
| `audit.ledger` | ledger schema and audit state |
| `audit.outbox` | pending events and their age; backpressure is ERROR; stale pending events are WARNING; a full destination with pending events is ERROR |
| `audit.destination` | missing is WARNING; 90 % full or more is WARNING; full is ERROR; refused (unsafe or foreign) is ERROR |
| `audit.retention` | retention state |
| `audit.coverage` | epochs, incomplete ends, gaps |

**Defect found and fixed (a tightening):**
- *Problem:* the M08.2 open-only `AuditStore` (read-only CLI commands) accepted a group-accessible (0750) directory that the gateway itself refuses.
- *Fix:* it now uses `files.check_open_only`, which applies the same rules as `prepare` but creates nothing.
- *Test:* `test_open_only_audit_store_refuses_a_shared_directory`.
- *Impact:* no production check was weakened, and the 52 M08.2 audit tests still pass.

## 7. Recovery

```sh
python -m zerocost_gateway.quotas.admin unresolved [--limit N]      # read-only, N <= 500
python -m zerocost_gateway.quotas.admin preview --reservation ID    # read-only dry run
python -m zerocost_gateway.quotas.admin recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES
python -m zerocost_gateway.quotas.admin release-slot --reservation ID --confirm CONFIRMED_TERMINAL_PROVIDER_REQUEST
```

**`preview`:**
- Reports the operation, whether it is permitted, the refusal reason and the expected change.
- It creates nothing, not even a lock file.

**`recover-orphans`:** reuses the existing M05 recovery path. Expired-lease DISPATCHED reservations become UNKNOWN with conservative charges.

**`release-slot`:** calls `QuotaRepository.release_concurrent_marker`, which runs one `BEGIN IMMEDIATE` transaction:
- it refuses a ledger clock ahead of the wall clock;
- it revalidates that the reservation exists, is UNKNOWN and holds a slot;
- it refuses with `gateway_active` when any DISPATCHED reservation's lock is held;
- it takes the reservation's execution lock without blocking (`in_progress` if held);
- it applies `UPDATE ... SET inflight=0 WHERE id=? AND state='UNKNOWN' AND inflight=1`, and requires a row count of 1.

**What stays unchanged:** the state, `ended`, charges and window membership. The conservative UNKNOWN accounting therefore stays until the window releases it.

**Audit integration:** on a v5 ledger with coverage active, the M08.2 trigger records `concurrent_marker_cleared` in the same transaction, using the event claim reserved at admission.

**Refusals:**
- Refusals raise `QuotaRecoveryRefused`, which has the enumerated reasons:
  - `invalid_reservation_id`, `not_found`, `not_unknown`, `no_concurrent_slot`;
  - `in_progress`, `gateway_active`, `not_confirmed`;
  - `ledger_missing`, `ledger_schema_unsupported`.
- A refusal changes nothing.
- The CLI prints `quota admin: quota_recovery_refused (<reason>)` and exits 2.

**Ledger requirements:** writing commands refuse a missing ledger and any schema other than 4 or 5. They never migrate.

**Documentation:** `docs/M05_SECURITY.md` steps 3–5 now use these commands instead of raw SQL.

## 8. Backup and maintenance documentation

`docs/OPERATIONS.md` (new) has four sections:

1. **Doctor:**
   - guarantees;
   - the component table;
   - statuses and bases;
   - exit codes;
   - the JSON contract;
   - timestamp semantics;
   - what the quota figures mean;
   - privacy.
2. **Recovery workflow:**
   - stop the gateway;
   - back up;
   - inspect and preview;
   - `recover-orphans`;
   - `release-slot`, only with provider-side evidence that the request ended;
   - refusals and audit.
3. **Consistent backups:**
   - the files to include;
   - a Python snippet using the SQLite online backup API into an `O_EXCL` 0600 file, then `quick_check`;
   - restore warnings: quota under-count, protected-storage counter rewind, audit inconsistency, and backups as sensitive metadata (backups hold no credentials).
4. **Routine maintenance and migrations:** explicit commands only, with no scheduler or background worker.

## 9. Tests

`tests/integration/test_doctor_m08.py`: 34 tests. They use synthetic data in temporary directories and an injected `now`. Coverage by area:

| Area | Tests cover |
|---|---|
| Read-only behaviour | MOCK; a missing ledger; a v4 ledger with an expired lease and an orphan (bytes, schema and states unchanged; no lock file); no audit delivery, cleanup or activation on v5; no storage cleanup or decryption; no provider, credential or HTTP modules loaded (subprocess) |
| Configuration and evidence | valid LIVE configuration with recorded evidence; owner-attested labelling; expired and expiring evidence; a missing target and a missing storage key; registry targets through the guard; contradictory and invalid settings (canary value never shown); disabled features |
| Quota | rolling and fixed renewal; exhaustion; UNKNOWN charges compared with concurrent slots; cooldowns; clock rollback |
| Storage and audit | valid, wrong-key, unsafe and missing stores; backpressure; destination unavailable, full and saturated; incomplete coverage; disabled configuration on an active ledger |
| Output | no secret, identifier or path; the JSON contract, human output and exit codes 0/1/2/3/64; bounded output |
| Recovery | read-only `unresolved` and `preview`; unconfirmed, invalid and ineligible requests refused; active work never recovered; a valid release frees only the slot and a repeat is refused; concurrent releases succeed exactly once; the audit event is recorded and claims are respected; a failed recovery changes nothing; missing and unsupported ledgers refused; sanitized CLI errors |
| Tightening and example | the open-only audit store refuses a shared directory; the 15-step example runs in a clean subprocess and refuses `ZEROCOST_*` variables |

The 1033 baseline tests are unchanged, and no assertion was weakened.

**Offline example:** `examples/doctor_offline.py` runs 15 steps with:
- synthetic LIVE settings (rolling REQUESTS, calendar_day TOKENS, CONCURRENT limits);
- audit and protected storage enabled;
- a busy ledger with UNKNOWN slots and backpressure;
- previews and a release;
- network blocked;
- a check that no provider module is loaded.

### Commands and results (2026-12-05, this machine)

| Check | Command | Result |
|---|---|---|
| Full suite | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: 1067 passed in 33.65 s (1033 + 34) |
| Doctor and audit tests | `... pytest -q -p no:cacheprovider tests/integration/test_doctor_m08.py tests/integration/test_audit_m08.py` | **PASS**: 86 passed in 7.64 s |
| Ruff lint | `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | **PASS**: all checks passed |
| Ruff format | `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | **PASS**: 154 files already formatted |
| Compose | `docker compose config --quiet` | **PASS** |
| Examples | `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/<name>.py` | **PASS**: `doctor_offline`, `audit_offline`, `metrics_offline`, `exact_cache_offline`, `record_replay_offline` |
| Docker | `sh scripts/validate_docker.sh` | **PASS**: 14/14; step 12/14 runs the doctor and recovery CLI on tmpfs in the `--network none` image |
| Whitespace | `git diff --check`, plus `git diff --no-index --check /dev/null <file>` for each untracked file | **PASS** |
| Credential scan | pattern scan of the 26 changed and new files | **PASS**: clean |
| Diff review | manual review of the source diff | **PASS**: no weakened check, no enforcement or schema change |

The checks ran from a `set -eu` script. Owner-run verification and live verification: **NOT VERIFIED**.

## 10. Changed files

**Modified (19):**
- Configuration and project docs: `.env.example`, `CLAUDE.md`, `README.md`.
- `docs/`: `ARCHITECTURE.md`, `M05_SECURITY.md`, `REQUIREMENTS.md`, `ROADMAP.md`, `SECURITY.md`, `TESTING.md`.
- `scripts/`: `docker_probe.py`, `validate_docker.sh`.
- `src/zerocost_gateway/`:
  - `audit/store.py`
  - `cli.py`
  - `domain/errors.py`
  - `quotas/repository.py`
  - `storage/config.py`, `storage/errors.py`, `storage/files.py`, `storage/repository.py`

**New:**
- `docs/OPERATIONS.md`
- `docs/milestones/M08_3_VALIDATION_REPORT.md`
- `examples/doctor_offline.py`
- `src/zerocost_gateway/diagnostics/__init__.py`
- `src/zerocost_gateway/diagnostics/checks.py`
- `src/zerocost_gateway/doctor.py`
- `src/zerocost_gateway/quotas/admin.py`
- `tests/integration/test_doctor_m08.py`

**Not changed:** the quota schema and its enforcement, the protected-storage schema, providers, routing and the HTTP API. No new dependency was added.

## 11. Implemented, verified, planned

| Item | Implemented | Offline verified | Live verified |
|---|---|---|---|
| Doctor (all components, JSON, exit codes) | yes | yes | NOT VERIFIED (owner-operated) |
| Quota renewal times (UTC) | yes | yes | NOT VERIFIED |
| Recovery CLI | yes | yes (including Docker) | NOT VERIFIED |
| Backup procedure | documented | snippet not executed against real data | NOT VERIFIED |
| Provider-side quota and evidence truth | no (by design) | n/a | NOT VERIFIED |

## 12. Limitations

**Locks and files:**
- Execution-lock checks see only processes on the same host and filesystem. A gateway on another host sharing the ledger is not detected.
- A read-only open of a WAL ledger can create SQLite's `-wal` and `-shm` sidecars.

**Clock:**
- The evidence guard uses the real wall clock.
- An injected `now` (tests and examples only) changes quota times, not evidence decisions.
- The CLI has no clock option.

**Operator responsibility:** before `release-slot`, the operator attests that the provider request reached a terminal state. The gateway cannot verify this.

**Quota figures:** they are local accounting, not provider-side remaining quota.

**Audit:**
- The doctor reports audit coverage gaps but cannot reconstruct history.
- No tamper evidence (unchanged from M08.2).

**Backups:** restores can under-count quota usage, rewind the storage counter or diverge from audit history. This is documented; no automatic restore exists.

## 13. Owner commands

Run these with the owner's own environment. Claude did not run any of them against owner data.

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_doctor_m08.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/doctor_offline.py
sh scripts/validate_docker.sh
# Optional, owner-operated, read-only on the owner's real configuration:
python -m zerocost_gateway.doctor
python -m zerocost_gateway.doctor --json
python -m zerocost_gateway.quotas.admin unresolved
```

Recovery commands that write (`recover-orphans`, `release-slot`) should be run only after the gateway is stopped and a backup has been taken ([OPERATIONS](../OPERATIONS.md), section 2).

## 14. Retained items

**M08.4 (not started):**
1. The intermittent `test_virtual_client_compat.py::test_physical_agent_keeps_exact_alias_validation` backward-clock failure: find the root cause without weakening rollback protection. It did not recur in the runs above.
2. Verify that the permanently retained audit coverage markers count toward `ZEROCOST_AUDIT_MAX_EVENTS`.
3. Verify the activation and deactivation failure boundaries and crash recovery across the ledger, outbox and audit database.

**M09:** the items are unchanged in ROADMAP.

## 15. Owner validation (2026-12-05)

Owner-operated on macOS:

- `tests/integration/test_doctor_m08.py`: **34 passed in 1.42 s**.
- `examples/doctor_offline.py`: **PASS**, all 15 demonstration checks.

Scenarios the owner verified:
- a healthy MOCK diagnostic, with no quota database created;
- LIVE configuration inspected without claiming provider-side billing verification;
- expired evidence identified and never renewed;
- local quota exhaustion identified;
- UNKNOWN charges distinguished from committed usage;
- audit pending events and backpressure reported;
- protected storage inspected without decryption;
- a read-only recovery preview;
- an explicit recovery that releases only the concurrent slot, with UNKNOWN consumption still conservatively charged and the recovery audit event committed in the same ledger transaction;
- stable machine-readable output, no sensitive information, no provider module or network activity.

Previously verified (section 9): 1067 offline tests, Docker 14/14, Ruff and compose.

**Accepted limitations (no stronger guarantee is claimed):**
- process locking is local-machine only;
- read-only SQLite access may create sidecar files;
- provider-side billing remains NOT_VERIFIED;
- operator confirmation is required to establish that an UNKNOWN provider request has terminated;
- quota figures represent local accounting;
- backup procedures have not been tested on real owner data.

**Decision:** M08.3 VALIDATED. M08 remains IN_PROGRESS.
