# M07.2 Validation Report: Protected Storage Foundation

- **Status:** M07.2 **VALIDATED** by the owner on 2026-12-04, within its documented local trusted-host threat model (§14). M07 IN_PROGRESS.
- **Date:** 2026-12-04
- **Branch:** `m07-offline-execution`.
- **Baseline:** the M07.1 commit `a1d571ade07ba45280096c997d4fc64083e2ef47`. The owner authorized a local M07.2 consolidation commit on `m07-offline-execution` (not pushed, not merged).
- **Targeted security review:** done on 2026-12-04; see §13. Sections 3–11 describe the design after the review.
- **Evidence class:** implemented and offline verified with synthetic keys and data only. Nothing in M07.2 is live, and nothing is integrated into requests.
- **Not accessed:** no live inference was run, and no provider credential, private registry, owner database or owner storage key was read.

## 1. M07.1 consolidation

M07.1 was marked VALIDATED by the owner (2026-12-04). The owner-reported smoke results are recorded in [M07_1_VALIDATION_REPORT §15](M07_1_VALIDATION_REPORT.md).

The commit is `a1d571ade07ba45280096c997d4fc64083e2ef47`, `feat(m07.1): isolate offline execution and add deterministic mock`, on `m07-offline-execution`. It was not pushed and not merged into `main`.

Before the commit, I checked:

- 24 reviewed files were staged explicitly;
- a credential-pattern scan found no match;
- 672 tests passed;
- Ruff was clean.

One process note. The first commit attempt ran even though `git diff --cached --check` reported a trailing blank line, because a `;` in my shell chain did not stop on failure. I fixed the line and amended that same local, unpushed commit. `git show --check` on the final commit passes, and the hash above is the amended one.

## 2. Storage architecture

- **Location:** `src/zerocost_gateway/storage/` (`crypto`, `payload`, `files`, `repository`, `config`, `errors`, `keygen`). Full design in [ARCHITECTURE](../ARCHITECTURE.md#m072-protected-storage-foundation).
- **Database:** a dedicated SQLite file (`ZEROCOST_STORAGE_DATABASE`), separate from the quota database (collisions are refused), from M08 audit storage and from credentials. Quota schema v4 is unchanged.
- **Default:** disabled (`ZEROCOST_STORAGE_ENABLED=false`). When disabled there is no key, no file and no behaviour change.
- **When enabled:** `build_service` validates the key and the path at startup (fail closed) but creates nothing. The database is created only by `open_protected_store` or `ProtectedStore`.
- **Interface:** `put`, `get`, `delete`, `cleanup` and `stats`, with explicit categories `recording` and `exact_cache`. Neither category is used by the completion path.

## 3. Cryptographic design

- **Primitives:** all come from `cryptography` 51.0.1; there are no custom primitives.
  - AES-256-GCM with a fresh 96-bit `os.urandom` nonce for every encryption. Each database has its own key, `HKDF(AEAD root, database_id)`, with a persistent encryption counter capped at 2³¹.
  - HKDF-SHA256 for domain-separated subkeys: AEAD root, key verification, principal, one fingerprint key per category, and the key ID.
  - An HMAC-SHA256 key verifier binds each database to its master key.
  - HMAC-SHA256 for principals and fingerprints, over an unambiguous length-prefixed encoding.
- **Envelope format 1:** the associated data binds:
  - format and `key_id`;
  - entry ID, category and principal;
  - fingerprint version and fingerprint;
  - alias, `created` and `expires`;
  - payload version.
- **Failures:** decryption is all-or-nothing (`StorageIntegrityError`). Unsupported versions raise `StorageFormatError`, and nothing falls back to plaintext.
- **No substitutions:** the preferred design was used unchanged, and no design choice needed replacing.

## 4. Key management

- **Format:** `ZEROCOST_STORAGE_KEY` is `zgk1_` followed by canonical, unpadded base64url of 32–64 random bytes. Parsing is strict and refuses missing, malformed, padded, prefixed, whitespace, wrong-length, non-canonical and obviously repetitive values.
- **What the gateway never does:** use a default key, generate a key, derive one from a password or the gateway key, persist it in SQLite, or expose it in repr, errors or logs.
- **Generation:** `python -m zerocost_gateway.storage.keygen`, using the OS CSPRNG (256 bits). It was not run against the owner's environment; tests call it only into captured output.
- **Key identifier:** a non-secret 64-bit `key_id` (HKDF-derived) is stored with each entry, in the binding row and with the encryption counter.
- **Key change:** the database refuses another master key (`StorageKeyError("key_mismatch")`) before any entry is read, written or cleaned up. Nothing is erased, overwritten or re-keyed, and restoring the original key restores access. Rotation and re-encryption are deferred. (Before the review, another key opened the database; see §13.1.)

## 5. Principal isolation

- **Derivation:** a principal is `HMAC(principal subkey, bearer)`, created only through `principal_for_authenticated_bearer`, to be called after `main.authenticate` succeeds. The raw key is never stored, and no principal comes from bodies, prompts, headers, tool arguments or provider metadata.
- **Enforcement:** every read, write and delete filters on the principal digest. Another principal's entry raises `StorageEntryNotFound` with the same code, message and status as a missing entry.
- **Tests:** several synthetic principals.
- **Limitation:** with one shared gateway key, all clients are one principal and one trust domain. No isolation between applications sharing a key is claimed, and no new authentication system was added.

## 6. Storage schema and retention

- **Schema:** SQLite schema v2, with `application_id` 0x5A435053 and STRICT tables `entries`, `store_meta` (key binding) and `key_usage` (columns in ARCHITECTURE). The unreleased v1 development schema is refused.
- **Initialization:** atomic. Foreign databases, unsupported schemas, a missing binding and failed `quick_check` are refused, never reset.
- **Defaults** (bounded and operator-configurable):
  - cache TTL 3600 s;
  - recording retention 604800 s;
  - entry limit 256 KiB (plaintext payload);
  - logical budget 100 MiB.
- **Write transactions:** every transaction re-checks the key binding. A first `BEGIN IMMEDIATE` (3 s bounded wait) reserves one encryption in the counter and enforces the cap; after sealing, a second one prunes expired rows, checks for duplicates and the budget, and inserts the row.
- **Budget:** when exhausted, writes are refused, and unexpired entries are never evicted.
- **Logical versus physical:** logical usage is nonce, ciphertext and tag only. Physical file, WAL and filesystem size are not bounded by it.
- **Filesystem:** an absolute canonical `.sqlite3` path with no symlinks; trusted ancestors (owned by root or the gateway user, not group- or world-writable unless sticky); an owner-only directory (0700, created only if missing) and files (0600, `O_EXCL | O_NOFOLLOW`); sidecars checked before every connection. Unsafe paths are refused and never repaired. POSIX only.

## 7. Dependency changes

- **Packages:** `cryptography>=51.0.1,<52` was added to the runtime dependencies. The lock gained `cryptography` 51.0.1, `cffi` 2.1.1 and `pycparser` 3.12, and nothing else changed (`uv lock --check` passes).
- **Licences:** Apache-2.0 OR BSD-3-Clause, MIT-0 and BSD-3-Clause, all compatible.
- **Bundled OpenSSL:** the wheels bundle **OpenSSL 4.1.1**, separate from the reviewed system OpenSSL 3.5.9.
- **Vulnerability check:** OSV batch API, zero matches; the control `cryptography` 3.3.1 returned 22.
- **Not completed:** no native-code or bundled-OpenSSL audit, no `pip-audit` (not installed) and no container image re-scan. See [DEPENDENCY_SECURITY_REVIEW](../DEPENDENCY_SECURITY_REVIEW.md).
- **Approval:** installation was approved by the owner during this session, using the pinned uv 0.9.26 container to lock and hash-pinned wheels into `.venv-local`.

## 8. Tests and verification

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 780 passed before the review (672 baseline + 45 + 63 new); 796 after it (672 + 48 + 76; see §13.8). No baseline test changed |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 9/9; the new step 7/9 output is shown below |
| `git diff --check` | PASS |

Docker step 7/9 output (after the review):

```text
storage: cryptography=51.0.1 openssl='OpenSSL 4.1.1 1 Dec 2026' sqlite=3.46.1 round-trip, principal isolation, no plaintext, owner-only files, tamper rejected, wrong key refused
```

Coverage of the required tests (§13 of the request):

- **Cryptographic protection:** round trip; distinct ciphertext for identical plaintext; wrong key; modified ciphertext, tag, nonce and every bound metadata field; swapped ciphertext; unsupported envelope; no plaintext in the database, WAL or SHM.
- **Isolation:** cross-principal read and delete; distinct fingerprints per principal and per category; no raw secret persisted.
- **Key handling:** missing, encoding and length failures; no key and no file when disabled; no key in repr, errors or logs.
- **Retention and bounds:** valid retrieval; expired refusal; cleanup; entry limit; budget; concurrent writers; no partial writes; restart.
- **Filesystem and database:** unsafe paths, symlinks, permissions, sidecars, quota collision, foreign quota database, unsupported schema, atomic initialization, no plaintext fallback.
- **Existing invariants:** MOCK, REPLAY, RECORD and LIVE unchanged with storage enabled; no provider, credential or quota access.

## 9. Files changed

**New files:**

- `src/zerocost_gateway/storage/__init__.py`, `crypto.py`, `payload.py`, `files.py`, `repository.py`, `config.py`, `errors.py`, `keygen.py`
- `tests/unit/test_storage_crypto.py`
- `tests/integration/test_protected_storage.py`
- `docs/milestones/M07_2_VALIDATION_REPORT.md`

**Modified files:**

- `pyproject.toml` and `uv.lock`: the dependency.
- `src/zerocost_gateway/settings.py`: seven `storage_*` settings, disabled by default.
- `src/zerocost_gateway/core/service.py`: the `build_service` startup validation.
- `scripts/docker_probe.py` and `scripts/validate_docker.sh`: the storage step; steps 1–9.
- Documentation: `.env.example`, `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/TESTING.md`, `docs/DEPENDENCY_SECURITY_REVIEW.md`.

M07.1 closure (§1) also changed `docs/milestones/M07_1_VALIDATION_REPORT.md`, `docs/ROADMAP.md` and `CLAUDE.md`; those changes are already in the M07.1 commit.

## 10. Known limitations

1. **Compromise of the process or key:** a compromised running gateway can read keys and plaintext, and Python cannot erase keys from memory. A stolen master key, together with the database, exposes every entry under it.
2. **Encryption is not authorization:** one shared gateway key is one principal and one trust domain.
3. **No secure deletion:** deletion, cleanup and `VACUUM` do not securely erase data from SSDs, snapshots, backups or freed pages.
4. **Visible metadata:** aliases, categories, timestamps, sizes, counts, key identifiers and access patterns are visible to anyone holding the database file.
5. **No rollback protection:** AEAD does not stop rollback or deletion by someone with write access to the file.
6. **Logical budget only:** the 100 MiB budget is logical, and physical size can exceed it. Maintenance (`VACUUM`, `PRAGMA wal_checkpoint(TRUNCATE)`) should run with the gateway stopped.
7. **Platform:** POSIX only. Permission checks assume a trusted OS account and trusted parent directories, are not race-free, and do not stop root or other same-user processes. Canonical paths are required, so on macOS use the `/private/...` form for `/tmp` or `/var` paths.
8. **Bundled OpenSSL:** it adds a second OpenSSL to monitor, and the dependency audit is limited to OSV.
9. **Not integrated:** no automatic redaction is claimed, and M07.3 must decide which content may be stored. The payload contract cannot carry tool calls or provider metadata.
10. **Startup validation** checks the key and path but does not open the database, so database-level problems surface on first use.

## 11. Owner-operated offline smoke commands (synthetic only)

These commands use temporary paths and a throw-away key generated in the shell. They do not use or create the owner's real storage key or database, and they make no network call.

```zsh
cd /path/to/zero-cost-llm-gateway   # repository root
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/unit/test_storage_crypto.py tests/integration/test_protected_storage.py
mkdir -m 700 /private/tmp/zcgw-storage-smoke          # fails if it already exists
env -i PATH=/usr/bin:/bin .venv-local/bin/python - <<'PY'
from zerocost_gateway.storage.crypto import StorageKeys, generate_master_key, parse_master_key
from zerocost_gateway.storage.payload import StoredCompletion
from zerocost_gateway.storage.repository import ProtectedStore
keys = StorageKeys(parse_master_key(generate_master_key()))   # throw-away synthetic key, never printed
store = ProtectedStore("/private/tmp/zcgw-storage-smoke/store/protected.sqlite3", keys)
alice = keys.principal_for_authenticated_bearer("synthetic-alice")
fp = keys.fingerprint(alice, "exact_cache", b"synthetic canonical bytes")
store.put(alice, "exact_cache", fp, "synthetic-alias", StoredCompletion(content="SYNTHETIC", finish_reason="stop"))
print(store.get(alice, "exact_cache", fp)[1].content, store.stats())
from zerocost_gateway.storage.errors import StorageKeyError
try:
    ProtectedStore(store.path, StorageKeys(parse_master_key(generate_master_key())))  # a second throw-away key
    print("UNEXPECTED: wrong key opened the store")
except StorageKeyError as error:
    print("wrong key refused:", error.code, error.reason)
print(store.get(alice, "exact_cache", fp)[1].content)  # still readable with the right key
PY
ls -la /private/tmp/zcgw-storage-smoke/store
grep -c -a SYNTHETIC /private/tmp/zcgw-storage-smoke/store/protected.sqlite3
rm -r /private/tmp/zcgw-storage-smoke                  # literal path only
sh scripts/validate_docker.sh
```

Expected results:

- the tests pass;
- the script prints `SYNTHETIC` and sanitized stats (`schema_version` 2, `encryptions_used` 1, `encryption_limit` 2147483648), then `wrong key refused: storage_key_invalid key_mismatch`, then `SYNTHETIC` again;
- `ls` shows a `drwx------` directory and a `-rw-------` database;
- `grep -c -a SYNTHETIC` prints `0`, because the payload is encrypted. The alias `synthetic-alias` is plaintext metadata by design;
- Docker ends with `[validate_docker] PASS`.

These steps were checked before writing them here (the wrong-key lines were rehearsed again after the review, with the same output): the same script against a literal scratchpad path printed `SYNTHETIC` and the stats, showed mode 0700/0600, and `grep -c -a SYNTHETIC` returned `0`. A variable-based temporary-directory version was rejected, because an empty variable could make `rm` target the working directory.

## 12. Dependencies for M07.3 (Record & Replay)

- **Principal wiring:** connect `main.authenticate` to `principal_for_authenticated_bearer`. The per-process `client_identity` is not stable across restarts and cannot be the storage principal.
- **Recording policy:** define which completions may be recorded (non-streaming text only; no tool calls; no Gemini continuation state) and keep it as an explicit opt-in that is off by default. Decide how the fingerprint's canonical bytes are built from a validated request without false matches.
- **Mode wiring:** RECORD dispatches LIVE exactly as M06 and then calls `put`. Storage failures must not hide the live result's accounting, and the store must never be written on ambiguous or failed outcomes.
- **REPLAY:** only `get`, with no dispatch, credentials or fallback. Missing, expired, foreign or corrupt entries become explicit errors, keeping the M07.1 no-fallback guarantee.
- **HTTP mapping:** map storage errors to HTTP responses, and add marking for replayed responses.
- **Operations:** cleanup scheduling, and the decision whether to open the store at startup or on first use.
- **Owner decisions:** key custody, backup policy, and whether rollback detection (for example a signed high-water mark) is needed.

## 13. Targeted security review (2026-12-04)

Scope: the owner's seven review points. M07.2 remains READY_FOR_REVIEW. M07.3 was not started. Synthetic keys and temporary databases only; no live inference, credential, private registry, owner database or owner storage key was accessed. Nothing was committed or pushed.

### 13.1 Wrong master key

- **Finding (before):** a database opened under another master key without error. Old entries became silently unreachable, new entries were written under a second `key_id` in the same file (a new logical key namespace), and `cleanup()` deleted the old key's expired entries. Nothing was overwritten, but the behaviour did not fail closed.
- **Fix:** a `store_meta` row, written in the schema transaction, holds a random 128-bit `database_id`, the `key_id` and `HMAC-SHA256(key-check subkey, "zerocost-storage-key-check" ‖ 1 ‖ database_id)`. On open, the verifier is compared in constant time. Another key raises `StorageKeyError("key_mismatch")` before any entry is read, written or cleaned up; no store object is created. A forged `key_id` or verifier, and a missing binding row, are refused and never recreated. The master key is never persisted. Rotation stays deferred.
- **Demonstrated by:** `test_wrong_master_key_fails_closed_before_any_read_write_or_cleanup` (entries, binding and counter byte-identical after repeated refusals, even far past expiry; the right key still reads), `test_key_binding_is_authenticated_not_just_an_identifier`, Docker step 7/9.

### 13.2 Nonce and encryption lifetime

- **Library and standard:** `cryptography` requires that an AES-GCM nonce never be reused under one key. NIST SP 800-38D §8.3 caps random 96-bit nonces at 2³² invocations per key. The store caps at 2³¹.
- **Probabilistic, not deterministic:** nonces are random. Uniqueness is not guaranteed; the probability of any collision after n encryptions is at most about n²/2⁹⁷ (about 2⁻³⁵ at the cap).
- **Findings (before):** (a) all databases sharing one master key shared one AES key, but each kept its own counter, so the combined count was unbounded; (b) sealing happened before the counting transaction, so a write that failed after sealing was not counted.
- **Fixes:** each database has its own AES-256-GCM key, `HKDF(AEAD root, "aead/aes-256-gcm/v1", database_id)`, and its own counter. The counter is incremented in its own committed `BEGIN IMMEDIATE` transaction before sealing, so it can over-count but never under-count.
- **Enforcement by case:**

  | Case | Behaviour |
  | --- | --- |
  | Restarts | Counter persisted in the database file |
  | Multiple processes, concurrent writers | `BEGIN IMMEDIATE` serializes increments; exact under 6 concurrent writers |
  | Deleted or expired entries | Never decrease the counter |
  | Failed transactions | The reservation committed first: counted |
  | Several databases, one master key | Independent keys and counters; a copied row fails authentication |
  | Restored backup or two copies of one file | **Not covered:** same `database_id` and key, counter reset or forked (documented) |

- **Tests:** `test_each_database_has_its_own_encryption_key`, `test_databases_sharing_a_master_key_have_independent_keys_and_counters`, `test_encryption_counter_persists_across_restarts_and_store_instances`, `test_every_encryption_attempt_is_counted_even_when_the_write_fails`, `test_concurrent_writers_never_under_count_encryptions`, `test_failed_write_leaves_no_partial_record` (now expects 2 counted encryptions), `test_nonce_budget_per_key_is_enforced`.

### 13.3 Principal identity and key changes

- **Finding:** principals depend only on the storage master key and the authenticated bearer, not on the per-process `client_identity`, so they are stable across restarts. No fix was needed; tests were added.
- **Gateway key change:** clients get a new principal. It cannot read, delete or overwrite the old entries, even holding an old fingerprint; old entries expire normally. No principal migration exists.
- **Storage key change:** the database refuses to open (§13.1) until the original key is restored.
- **Not claimed:** isolation between applications that share one gateway key.
- **Tests:** `test_changed_gateway_key_cannot_reach_an_old_principals_entries`, `test_principal_of_another_master_key_is_refused`.

### 13.4 Filesystem and database integrity

- **Findings and fixes:**
  - **Parent directories (fixed):** ancestors were not checked, so a group- or world-writable parent let another user rename or replace the storage directory. Every ancestor must now be owned by root or the gateway user and not group- or world-writable unless sticky (`test_group_or_world_writable_ancestor_is_refused`, `test_sticky_world_writable_ancestor_is_accepted`).
  - **Database substitution (fixed):** a file replaced while the store was open was used silently. Every transaction now re-verifies the binding: another key's database raises `key_mismatch`, a same-key twin raises `database_substituted` (`test_key_change_while_open_is_detected_per_transaction`, `test_same_key_database_substitution_is_detected`).
  - **Unchanged and verified:** symlinks never followed; owner-only database and sidecars checked before every connection; SQLite creates `-wal`/`-shm` with the database file's 0600 mode; `BEGIN IMMEDIATE` concurrency; atomic initialization; foreign and unsupported schemas refused without reset (now including the unbound v1 schema).
  - **Authenticated metadata:** every row field used to find or decrypt an entry is associated data. `size` is not: it is accounting data for the logical budget (documented).
  - **Expiry and cleanup:** cleanup needs no decryption but now runs only after the key binding is verified. Expiry trusts the system clock (documented).
- **Trust assumptions (documented, not overclaimed):** a trusted OS account, root and parent directories. The checks are not race-free (`lstat`, then SQLite `open`); only root or the gateway user can exploit that in an accepted layout, and both can read the files and key anyway. No protection for backups, snapshots or copies.

### 13.5 Dependencies

- Locked versions unchanged: `cryptography` 51.0.1, `cffi` 2.1.1, `pycparser` 3.12.
- Bundled OpenSSL 4.1.1 (in `cryptography`, used by storage) is recorded separately from system OpenSSL 3.5.9 (Python `ssl`, provider TLS) in DEPENDENCY_SECURITY_REVIEW, for both the local environment and the image.
- The outstanding `pip-audit`, image re-scan and bundled-OpenSSL advisory review are now M09 requirements in ROADMAP. None of these tools ran in M07.2.

### 13.6 Process safeguards

- CLAUDE.md now requires that a failing mandatory check (`git diff --cached --check`, credential scan, tests, Ruff) stops staging and committing (`&&` or `set -e`, never `;`), and forbids amending or rewriting existing commits, including `a1d571a`, without explicit owner authorization.
- The M07.1 commit was not amended again; no history was rewritten. No Git write operation was run during the review.

### 13.7 Code changes

- `storage/crypto.py`: HKDF `info` now carries a framed context; `key_verifier(database_id)`; `for_database(database_id)` returning a `DatabaseCipher` (per-database AES-256-GCM `seal`/`open`, moved from `StorageKeys`).
- `storage/repository.py`: schema v2 with `store_meta`; binding verified at open and in every transaction; the counter reserved before sealing; `stats()` reports `encryptions_used` and `encryption_limit` instead of `storage_keys_in_use`.
- `storage/files.py`: `check_ancestors` and the documented trust assumptions.
- `storage/errors.py`: the `database_substituted` reason.
- `scripts/docker_probe.py`: step 7/9 also checks that a wrong key is refused with entries unchanged.
- Docs: ARCHITECTURE, SECURITY, REQUIREMENTS, ROADMAP (M07.2 note, M09 audit items), TESTING, DEPENDENCY_SECURITY_REVIEW, CLAUDE.md, this report.

### 13.8 Verification (2026-12-04, after the review)

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | PASS: 796 passed (storage: 48 unit + 76 integration) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS |
| `git diff --check` (tracked) and `git diff --no-index --check /dev/null <file>` (untracked) | PASS |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 9/9 (step 7/9 output in §8) |

### 13.9 Remaining limitations

- Random-nonce uniqueness is probabilistic; the counter does not cover restored backups or concurrent copies of one database file.
- No rollback protection: an older copy of the database, including its counter, can be restored by anyone with write access.
- Filesystem checks are not race-free and trust root, the gateway user and the parent directories.
- `size` is not authenticated; expiry trusts the system clock.
- No key rotation or re-encryption; a changed storage key needs the original key or a deliberate operator move of the old database.
- One shared gateway key is one principal; no isolation between applications sharing it.
- Dependency and image audits beyond OSV are deferred to M09.

## 14. Owner validation (2026-12-04)

The owner validated M07.2 within its documented local trusted-host threat model and accepted the documented limitations (§10, §13.9).

**Owner-reported results (macOS, owner-operated, synthetic data; reported by the owner, not observed by the implementer):**

| Check | Owner-reported result |
| --- | --- |
| Dedicated storage tests | 124 passed in 0.92 s |
| Encryption and decryption round trip | PASS |
| Schema version | 2 |
| Entries | recording 0, exact cache 1 |
| Logical storage bytes | 99 |
| Storage budget | 104857600 bytes |
| Maximum entry bytes | 262144 |
| Encryptions used / limit | 1 / 2147483648 |
| Wrong key | refused: `storage_key_invalid` / `key_mismatch` |
| Original data preserved after the refusal | PASS |
| Permissions 0600 (files) / 0700 (directory) | PASS |
| Synthetic plaintext marker in the inspected database files | absent |
| Protected storage overall | PASS |
| Temporary directory cleanup | PASS |

**Risks retained for M09 (accepted, not eliminated):**

- the `size` column is logical metadata that is not authenticated, and altering it can distort storage-budget enforcement;
- encryption-lifetime limits when a database copy is restored or used concurrently with the original;
- filesystem races and the trusted-host assumptions (trusted OS account, root and parent directories);
- the advisory review of the OpenSSL bundled in `cryptography`;
- `pip-audit` and a container vulnerability re-scan.
