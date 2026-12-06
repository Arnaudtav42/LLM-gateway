# Operations: diagnostics, recovery, backup and maintenance (M08.3)

For the local operator of one gateway installation. Every command reads configuration only from the trusted environment (`ZEROCOST_*` variables, as the gateway does) and prints sanitized output. None of them contacts a provider. There is no automatic restore, no scheduled maintenance worker and no command that deletes a database file.

## 1. Diagnose: `python -m zerocost_gateway.doctor`

```sh
python -m zerocost_gateway.doctor            # human-readable
python -m zerocost_gateway.doctor --json     # stable machine-readable report
python -m zerocost_gateway.doctor --skip-integrity   # skip SQLite quick_check on the ledger
```

**Strictly read-only.** The doctor never:
- creates or migrates a database, or runs startup recovery, lease expiry, cleanup, evidence renewal or definition pinning;
- delivers or cleans up audit events, or activates or deactivates auditing;
- cleans up or decrypts protected storage;
- constructs a provider transport, resolves a credential or makes a network request.

How it opens each store:
- **Quota ledger:** `QuotaRepository(read_only=True)`, SQLite `mode=ro`.
- **Protected storage:** read-only, with no write transaction and no WAL switch.
- **Audit database and ledger outbox:** `mode=ro`.

One unavoidable SQLite behaviour: opening a WAL database read-only may create empty `-wal`/`-shm` sidecars when they are absent. The database contents never change (tested).

**Components and checks:**

| Component | Checks |
| --- | --- |
| `configuration` | Mode and switches, startup mode validation (contradictory settings), paid fallback, gateway key presence (never its value), live authorization, registry policy |
| `evidence` | Per enabled target (at most 64): the authoritative zero-cost guard's verdict, validity state (current, expiring in the last quarter of its period, expired, not yet valid, missing), dates and remaining time, official documentation host, recorded claims. Always one `evidence.provider_side` check with status NOT_VERIFIED |
| `quota` | Ledger schema, integrity and clock rollback; reservations by state, orphaned dispatches, UNKNOWN reservations holding slots, expired leases, oldest unresolved age; cooldowns; dated quota-limit evidence; per target, the authoritative availability calculation |
| `storage` | Presence, schema, key binding (verified, never re-keyed), permissions, entries by category, logical bytes against the budget, expired entries pending cleanup, encryption counter against its limit |
| `audit` | Configuration and ledger activation, outbox (pending, claimed, capacity, free room, backpressure, oldest pending age, last delivery failure), destination (availability, events against capacity, sizes), retention, coverage periods and gaps |

**Statuses:**

| Status | Meaning |
| --- | --- |
| `OK` | No action needed |
| `WARNING` | Attention needed; the gateway still works or will create what is missing |
| `ERROR` | Refused, broken or contradictory |
| `DISABLED` | Feature switched off |
| `NOT_APPLICABLE` | Not relevant in this mode |
| `NOT_VERIFIED` | Cannot be verified offline |

**Basis**, which says what kind of fact each check reports:

| Basis | Meaning |
| --- | --- |
| `local_fact` | Checked here from local files and configuration |
| `owner_attested` | The owner's attestation, as recorded |
| `recorded_evidence` | Provider-verified evidence recorded by the owner; its current truth at the provider is not checked |
| `not_verified` | Provider-side facts the doctor never checks: billing plan, prices, provider quotas, absence of charges |

**Exit codes:**

| Code | Meaning |
| --- | --- |
| 0 | Every check OK (or disabled, not applicable, not verified) |
| 1 | Warnings only |
| 2 | At least one error, including invalid settings |
| 3 | The doctor itself failed (a defect); the failing component is named and nothing is presented as verified |
| 64 | Invalid usage |

**JSON contract (`doctor_version` 1):**
- top-level keys: `doctor_version`, `generated_at`, `read_only`, `label`, `summary` (`status`, `counts`, `internal_failure`) and `checks`;
- each check has `id`, `component`, `status`, `basis`, `summary`, `details` and `action`.

**Timestamps:**
- Every time is UTC ISO 8601 with `+00:00`. A time `<name>` comes with `<name>_in_seconds` and a human `<name>_in` (for example `4h 05m`, or `2d 03h ago` when it is in the past).
- **Fixed and calendar-day windows** report `window_reset_at`.
- **Rolling windows have no single reset:**
  - `earliest_release_at` is when the oldest counted usage leaves the window, so some capacity returns then;
  - `full_release_at` is when all currently counted usage has left, and is unknown while requests are in flight.
- **Concurrent limits** free a slot when the request finishes or the slot is recovered.
- Provider-side resets are never inferred.

**Quota figures** come from the ledger itself, never from audit history or metrics:
- `committed`: provider-reported usage for limits with `actual` accounting, otherwise the reserved amount;
- `conservative_unknown`: reservations whose outcome is unknown, charged conservatively and not confirmed usage;
- `in_flight_reserved`: reservations still in flight;
- `remaining`: what is left of the capacity.

All of these are local accounting, not the provider's remaining quota.

**Privacy:** the output never contains:
- the gateway key, provider credentials or credential environment names;
- the storage key or evidence references;
- account, credential or limit identifiers, or reservation ids;
- prompts, completions or stored payloads;
- file paths;
- exception texts.

The existing `python -m zerocost_gateway.cli quotas status` now also prints `as_of` (UTC), plus `earliest_release_at` and `full_release_at` for each rolling limit.

## 2. Recover unresolved reservations: `python -m zerocost_gateway.quotas.admin`

This replaces the raw SQL and Python snippets of the M05 manual procedure. It reuses the authoritative ledger operations.

1. **Stop every gateway process** that can open the ledger: local processes and Compose containers (`docker compose stop gateway`). Never operate on a shared or network filesystem.
2. **Back up the ledger** (section 3).
3. **Inspect** (read-only):

   ```sh
   python -m zerocost_gateway.quotas.admin unresolved [--limit 50]
   python -m zerocost_gateway.quotas.admin preview --reservation <id>
   ```

   - `unresolved` lists RESERVED, DISPATCHED and UNKNOWN reservations, oldest first: id, state, slot, UTC times, age, and whether a local worker still holds the reservation.
   - `preview` shows the operation that applies, whether it is permitted now and why not, the amounts that will remain charged, the expected change and whether an audit event will be recorded.
   - **A preview is not an authorization:** the mutating commands revalidate every condition in their own transaction.

4. **Recover orphaned dispatches** (M05 step 4):

   ```sh
   python -m zerocost_gateway.quotas.admin recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES
   ```

   This runs `QuotaRepository.recover()`, exactly as at every gateway start:
   - DISPATCHED reservations whose execution lock is free become UNKNOWN. Their amounts stay charged and the concurrent slot is kept.
   - Expired RESERVED leases become EXPIRED.
   - A reservation whose worker still holds the lock is never touched.

5. **Release one UNKNOWN concurrent slot** (M05 step 5), only after reliable provider evidence that this specific request is terminal:

   ```sh
   python -m zerocost_gateway.quotas.admin release-slot --reservation <id> \
       --confirm CONFIRMED_TERMINAL_PROVIDER_REQUEST
   ```

   - **What it changes:** only `inflight` 1 → 0. The state stays UNKNOWN, and request and token amounts stay conservatively charged in their windows. Nothing becomes COMMITTED, zero or provider-confirmed, and no other reservation is touched.
   - **Refusals** (`quota_recovery_refused`, nothing changed):

     | Reason | Cause |
     | --- | --- |
     | `invalid_reservation_id` | The id is not 32 lowercase hex characters |
     | `not_found` | No reservation has this id |
     | `not_unknown` | The reservation is not UNKNOWN |
     | `no_concurrent_slot` | It holds no slot, for example after a first release; repeating cannot reset anything |
     | `in_progress` | Its worker still holds the lock |
     | `gateway_active` | A DISPATCHED reservation has a running worker |
     | `not_confirmed` | The confirmation phrase is wrong |
     | `ledger_missing` | The ledger does not exist |
     | `ledger_schema_unsupported` | The schema is not v4 or v5; nothing is migrated |

   - **Concurrency:** concurrent attempts succeed exactly once.
   - **Limit of the safety checks:** the lock checks detect gateway workers on this host only. Stopping every process remains the operator's responsibility.

6. **Audit:**
   - **Coverage active:** both commands record their events in the same ledger transaction:
     - `orphan_recovered` and `reservation_expired` for `recover-orphans`;
     - `concurrent_marker_cleared` for `release-slot`, through the M08.2 trigger.

     These events were claimed at admission. Deliver them with `python -m zerocost_gateway.audit.admin drain`.
   - **Coverage inactive:** no durable audit event is captured.
7. Run the doctor again before restarting the gateway.

## 3. Consistent backups

The gateway has three independent SQLite files and one separate secret:

| Item | Setting | Contains | Back up with |
| --- | --- | --- | --- |
| Quota ledger | `ZEROCOST_QUOTA_DATABASE` | Reservations, amounts, pins, evidence dates, cooldowns; with auditing, the outbox | SQLite backup (below) |
| Audit database | `ZEROCOST_AUDIT_DATABASE` | Sanitized quota history | SQLite backup (below) |
| Protected store | `ZEROCOST_STORAGE_DATABASE` | Encrypted recordings and cache entries, key binding, encryption counter | SQLite backup (below) |
| Storage master key | `ZEROCOST_STORAGE_KEY` | The secret that opens the store | Your secret manager, **never** next to the store backup |

The ledger directory also holds `.quota-locks/` and `*.init.lock` files. They are runtime locks, not data: do not back them up or restore them.

**Procedure:**

1. Stop every gateway process (section 2, step 1). Each file is then consistent with the others.
2. Identify the active files from the trusted environment. Each database may have `-wal` and `-shm` sidecars beside it. **Never copy only the main file of a live or WAL database:** recent transactions may still be in the WAL.
3. Copy each database with SQLite's backup API, which includes committed WAL content, into a new owner-only file that is never overwritten:

   ```sh
   python - "/absolute/path/to/database.sqlite3" "/absolute/backup/dir/name.backup" <<'PY'
   import os, sqlite3, sys
   from pathlib import Path
   source, target = Path(sys.argv[1]).resolve(), Path(sys.argv[2])
   if not source.is_file():
       raise SystemExit("Database not found; no backup created.")
   fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)  # refuses to overwrite
   os.close(fd)
   with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as src:
       with sqlite3.connect(target) as dst:
           src.backup(dst)
           if dst.execute("PRAGMA quick_check").fetchone()[0] != "ok":
               raise SystemExit("Backup failed its integrity check.")
   print("SQLite-consistent backup created; store it privately.")
   PY
   ```

   The `sqlite3` command-line tool's `.backup` command is an equivalent.
4. Keep backups in an owner-only directory. They contain sensitive metadata: activity volume and timing, limit names, amounts, reservation ids and outcomes, and encrypted payloads. None of the databases contains provider credentials, and a backup must never add them. Back up the storage master key separately, under the same custody as the key itself.

**Restoring is a manual, reviewed decision, never an accounting rollback:**

- **Quota ledger:** restoring an older ledger **forgets every reservation made since the backup**, so usage in still-open windows is under-counted and the gateway may exceed local quotas. Prefer keeping the current ledger. If you must restore, wait until every window containing post-backup usage has passed, or review the accounting first. A restored ledger also cannot be opened by a gateway older than its schema; v5 is never downgraded.
- **Protected store:** restoring rewinds its encryption counter, so encryptions already counted may be counted again. This weakens the counter's lifetime guarantee (M07.2 accepted risk). Prefer a new store under a new key if the counter matters. Entries are bound to the key: a backup opens only with the same key.
- **Audit database:** restoring it, or the ledger, can create coverage or delivery inconsistencies:
  - old outbox events are re-delivered (as harmless duplicates);
  - history may describe reservations the ledger no longer has;
  - events delivered after the backup are lost.

  Check `audit.coverage` with the doctor and record the restore in your own operational log.

## 4. Routine maintenance (explicit commands, no scheduler)

| Task | Command | Notes |
| --- | --- | --- |
| Check health | `python -m zerocost_gateway.doctor` | Read-only |
| Deliver pending audit events | `python -m zerocost_gateway.audit.admin drain [--max-events N]` | Bounded; the gateway also drains at startup and before reservations |
| Inspect audit coverage | `python -m zerocost_gateway.audit.admin status` | Or the `export` coverage record |
| Clean expired audit history | `python -m zerocost_gateway.audit.admin cleanup`, then `cleanup --confirm` | Dry run first; coverage boundary events are kept |
| Clean expired protected entries | `python -m zerocost_gateway.storage.admin cleanup` | Expired entries only; unexpired data is untouched |
| Reclaim file space | Stop the gateway, back up, then `sqlite3 <db> 'VACUUM'` | Optional; logical capacity is unaffected |
| End audit coverage | `python -m zerocost_gateway.audit.admin deactivate --confirm END_AUDIT_COVERAGE` | Refused while events are pending or work is open (M08.2) |

Never delete a database, sidecar or lock directory to solve a capacity problem. Use the cleanup commands, raise the configured capacity, or deliver pending events.

**Database migration:**

- **Quota ledger:**
  - v0–v3 → v4: additive, at the first start of a newer gateway.
  - v4 → v5: only when auditing is enabled; additive and never downgraded. Older gateways refuse v5.
  - Back up before either migration.
- **Audit database:** schema 1.
- **Protected store:** schema 2.

The doctor reports each schema version. A newer schema is refused, never converted.

## 5. Reliability notes (M08.4)

- **Clock steps:**
  - The quota ledger refuses any operation while the wall clock is behind its last committed time. This is clock-rollback protection.
  - A host that *steps* its clock backward (macOS `timed` stepped 55.754 ms on 2026-12-05) causes HTTP 503 `quota_persistence` for at most the size of the step. No provider call is made before dispatch, and an affected reconciliation becomes UNKNOWN (conservative).
  - Prefer clock slewing over stepping on gateway hosts (for example, chrony without `makestep` after startup).
  - Never set the clock back to "fix" a refusal: wait until the wall clock passes the ledger time (the doctor reports `clock_behind_ledger`).
- **After a crash:**
  - A gateway killed mid-request leaves DISPATCHED work. The next admission, or `quotas.admin recover-orphans`, makes it UNKNOWN with its estimate charged and its slot kept.
  - Release the slot only after confirming on the provider side that the request ended (section 2).
  - Work killed before dispatch stays RESERVED until its lease expires (5 minutes by default), then EXPIRED without charge.
- **Audit capacity:**
  - Every activation and deactivation permanently stores one coverage marker in the audit database, and these count toward `ZEROCOST_AUDIT_MAX_EVENTS`.
  - If markers and unexpired history fill the destination, delivery stops (`destination_full`) and new reservations meet `audit_backpressure`. Raise the capacity or archive the database; nothing is deleted automatically.
- **Storage failure:**
  - If the ledger's filesystem cannot be written (disk full, I/O error), the gateway refuses requests. Reconciliation of in-flight work cannot be guaranteed.
  - After repair, restart, run the doctor, then recover orphans.
  - This was not tested against real disk failures.
- **Single host:** do not share a ledger between machines or over a network filesystem. Locks are local.

## 6. Updating container base images

The `Dockerfile` pins both base images by multi-platform index digest, with the readable tag in a comment:

| Stage | Tag | Index digest (resolved 2026-12-06) |
| --- | --- | --- |
| uv binary | `ghcr.io/astral-sh/uv:0.9.26` | `sha256:9a23023be68b2ed09750ae636228e903a54a05ea56ed03a934d00fe9fbeded4b` |
| builder and runtime | `python:3.12-slim` | `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` |

An index digest covers every platform the publisher builds (for example `linux/amd64` and `linux/arm64`); Docker selects the matching image. Only the build host's platform has been built and tested (see the latest milestone report).

To update:

1. Resolve the current index digest from the registry. This is read-only and needs no login:

   ```sh
   docker buildx imagetools inspect python:3.12-slim | sed -n '1,3p'
   docker buildx imagetools inspect ghcr.io/astral-sh/uv:0.9.26 | sed -n '1,3p'
   ```

   The `Digest:` line must belong to the index (media type `application/vnd.oci.image.index.v1+json` or a Docker manifest list), not to one platform's manifest.
2. Replace the digest after `@` in each `FROM` line and update the date in the comment. Keep the tag.
3. Re-check the `apt-get install` pins in the runtime stage. Each pinned package (OpenSSL, libzstd, `login.defs`, `passwd`) must still be at or above its pinned version. A newer base may already contain the fix, so remove a pin only after checking that the base version is at least as new; never pin a lower version.
4. Rebuild and validate: `sh scripts/validate_docker.sh`. This also checks that pip is absent, the licence notices are shipped and `/app/data` is mode 0700.
5. Scan the new image with a current vulnerability database (for example Trivy), with no severity or ignore filters, and compare the result with the previous milestone report.
6. Record the old and new digests, the scan results and any new pins in a report or `CHANGELOG.md`.

## 7. Distribution notices in the container image

`/app/licenses/` in the runtime image contains:

- `THIRD_PARTY_NOTICES.txt`: generated at build time by `scripts/third_party_notices.py` from the exact installed Python environment. It holds each distribution's name, version, licence expression and bundled licence, notice and authors files, and the CPython licence. It also carries an attribution for the OpenSSL statically linked into `cryptography`. The script fails the build if a distribution ships no licence file and is not in its reviewed exception list (currently only `tokenizers`, Apache-2.0, whose wheel ships no licence file).
- `DEBIAN_PACKAGES.tsv`: every installed Debian package with its version and source package. Each package's copyright file stays in `/usr/share/doc/<package>/copyright`.
- `SOURCES.txt`: where the corresponding source code can be obtained.

The project's own `LICENSE` and `NOTICE` are in `/app`. Before **distributing** a built image (pushing it to a registry, for example), read `SOURCES.txt`. Some Debian packages are GPL or LGPL licensed, and the source-availability obligations rest with whoever distributes the image.

**v0.1.0 distribution scope.** v0.1.0 is distributed as **source code only**:

- No prebuilt image, container-registry package or PyPI package is published.
- No wheel or sdist is attached to the release.
- Users build the image locally.

The project has not decided how it would meet the GPL and LGPL source-availability obligation for the Debian packages in a prebuilt image. That decision **blocks any future prebuilt image distribution**. Deferring image publication avoids distributing those Debian binaries; it does not settle every licensing question. The repository's own `LICENSE` and `NOTICE`, and the licences of the dependencies named in `uv.lock`, still apply to the source distribution.
