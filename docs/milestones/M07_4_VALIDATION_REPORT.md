# M07.4 Validation Report: Exact Cache & Protected Storage Administration

- **Status:** M07.4 **VALIDATED** and M07 **VALIDATED** by the owner on 2026-12-05, within the documented offline integration scope (§17). Real-provider RECORD and CACHE are not validated.
- **Date:** 2026-12-04
- **Branch:** `m07-offline-execution`.
- **Baseline:** the M07.3 consolidation commit `99aca0fc77be8ccf9c476409514e2751ca9a262f` (§1). The owner authorized a local M07.4 consolidation commit on `m07-offline-execution` and a fast-forward of `main` (§17); not pushed.
- **Evidence class:** implemented and offline verified, using synthetic keys, a synthetic in-process provider or `httpx.MockTransport`, and temporary databases. **Nothing was live verified:** no real provider was called and no live cache was used.
- **Not accessed:** no live inference was run. No provider credential, private registry, owner database or owner storage key was read. No semantic cache, streaming cache or tool cache was built, and no M08 work was done.

## 1. M07.3 closure and consolidation commit

- The owner validated M07.3 (offline integration) with owner-reported results: 65 tests in 5.15 s, all workflow checks PASS, `record_replay_offline: PASS`. Live RECORD is not validated. ROADMAP, CLAUDE.md and [M07_3_VALIDATION_REPORT §17](M07_3_VALIDATION_REPORT.md) record this.
- **Commit:** `99aca0fc77be8ccf9c476409514e2751ca9a262f` `feat(m07.3): add protected recording and offline replay`, on `m07-offline-execution`. It is not pushed and not merged. No commit was amended and no history was rewritten.
- **How it was made:** one `set -eu` script ran these steps in order:
  1. confirm nothing staged;
  2. confirm the changed set equals the listed set;
  3. credential scan;
  4. pytest, requiring exactly `849 passed`;
  5. Ruff check and format;
  6. `git diff --check` and untracked whitespace;
  7. stage by name;
  8. `git diff --cached --check`;
  9. private-pattern filter and staged count;
  10. commit.

  Every step passed and the working tree was clean afterwards.

## 2. Cache architecture

| Part | Location | Role |
| --- | --- | --- |
| Contracts | `core/cache.py` (new; no I/O, no framework) | scope (`cache_bypass_reason`), field classification and fail-closed check, `target_identity`, `canonical_cache_document`, headers, reasons, fingerprint |
| Orchestration | `core/service.py` (`_cached_complete`, `_cache_candidates`, `_authorize_cached_target`, `_cache_keys`, `_cache_lookup`, `_cache_writable`, `_cache_store`) | authorization, lookup, live miss, store |
| Storage | M07.2 `ProtectedStore`, category `exact_cache` | encrypted, principal-bound entries; unchanged schema (v2) and payload (v1) |
| Errors | `domain/errors.py` | `CacheUnavailableError` 503 `cache_unavailable`, `CacheIntegrityError` 500 `cache_integrity` |

The cache wraps the unchanged `_live_complete` pipeline. RECORD, REPLAY and MOCK code paths are unchanged.

## 3. Activation

- New settings `cache_enabled` and `cache_consent` (`ZEROCOST_CACHE_ENABLED`, `ZEROCOST_CACHE_CONSENT`), both default `false`.
- `validate_mode_configuration` refuses at startup:
  - either switch outside `live`;
  - one switch without the other;
  - the cache without protected storage;
  - the cache without `ZEROCOST_LIVE_INFERENCE_ENABLED`;
  - the cache with paid fallback.

  The cache never enables live inference, recording, retries or permissions.
- `build_service` opens the store at startup in LIVE **only** when the cache is enabled, so a wrong key fails at startup. `main.authenticate` derives the storage principal in RECORD, in REPLAY, or when the cache is enabled.
- **Scope:** the M07.3 recordable scope.
- **Bypass:** a request outside the scope (streaming, tools, `tool_choice`, `stream_options`, tool history, or a canonical document above the fingerprint bound) follows the normal LIVE path. Non-streaming responses then carry `X-ZeroCost-Cache: bypass` and `X-ZeroCost-Cache-Reason: request_ineligible`.
- **Stochastic reuse** is documented in `core/cache.py`, ARCHITECTURE, SECURITY and README.

## 4. Fingerprint and target identity

- **Document:** `{cache_identity_version: 1, request: <M07.3 canonical request>, requested_alias, selected_alias, target_identity}`. It is canonical JSON, keyed with the `exact_cache` HMAC subkey and bound to the principal (M07.2 `StorageKeys.fingerprint`). The M07.3 canonical request carries the request contract version and every message and parameter.
- **`target_identity`:** sha256 over:
  - `binding_for(settings, registry, target, (), "", "").target_fingerprint`, reusing the bound-dispatch fingerprint. It covers the provider, target, model, account, project, credential, secret reference, upstream model and OpenRouter upstream; for legacy, the legacy fields and `provider_model`;
  - the binding target id;
  - the provider adapter type;
  - `openrouter_reasoning`;
  - `gemini_signature_policy`;
  - the exact `groq_reasoning_controls`, computed as each adapter computes them.
- **Excluded:** evidence and pricing timestamps, references, scopes, policies and priorities. These are rechecked as authorization instead, and a test proves that renewing evidence keeps the identity.
- **Fail closed:** `FIELD_CLASSIFICATION` pins every field of `Target`, `Model`, `Provider`, `Credential` and `Account` as identity, authorization or descriptive. The M07.3 `REQUEST_FIELDS` and `MESSAGE_FIELDS` pin the request contract. Any drift returns 503 `cache_unavailable` before lookup or dispatch (tested for both).
- **Separate namespaces:** recording and cache use separate HMAC subkeys and categories, and a recording never serves a cache hit (tested).

## 5. Authorization and routing

- **Before every lookup:** for each candidate, `_authorize_cached_target` runs:
  - `require_live_dispatch` (requested and target alias);
  - `enforce_registry`, or `enforce` for legacy. This covers authorization, zero-cost and billing policy, pricing and evidence validity and expiry, owner attestation and request limits;
  - `enforce_capabilities`;
  - `manager.policies` (verified scopes, enabled limits).

  No credential is resolved. If authorization fails there is no lookup, and the normal LIVE path returns its usual error. This is tested for eight revocations, tightened limits, unknown aliases and `mock-` aliases.
- **Reuse versus dispatch eligibility:** quota availability and cooldowns are not part of hit authorization.
- **Physical and legacy aliases:** the alias is the only candidate.
- **Virtual aliases:** the read-only `RoutingPlanner.evaluate` result is used. Candidates are tried in this order:
  1. the eligible targets, in normal ranked order;
  2. targets excluded **only** for `quota_exhausted` (which includes cooldown), in configured order.

  Security-policy, capability and quota-configuration exclusions are never candidates. Native Gemini targets are never cacheable. The first live entry wins. **No routing redesign was needed.**

## 6. Hit and miss accounting

- **Hit:**
  - the response: 200, the stored text, `finish_reason: stop`, the physical alias as `model`, `usage: null`, `system_fingerprint: zerocost-cache-v1`, a fresh `chatcmpl-cache-…` id and `X-ZeroCost-Cache: hit`;
  - the checks: the stored alias must equal the candidate it was keyed for, a stored `usage` is refused, and the request's response contract (JSON and schema) is re-validated;
  - no side effects: zero reservations, credential lookups, provider calls, retries, cooldown changes and statistics updates. Tests make every one of them raise after the miss. The TTL is not extended, and no internal identifier appears in the output.
- **Miss:**
  - before dispatch, the store must answer and the budget is checked;
  - the unchanged LIVE pipeline then runs;
  - the result is stored only if `ineligibility(result)` is `None` (non-empty text, `stop`, no tool call, usage present, `COMMITTED`) and the selected target is cacheable;
  - the response carries `X-ZeroCost-Cache: miss` plus `X-ZeroCost-Cache-Write: stored`, or `not_stored` with `X-ZeroCost-Cache-Reason` (`response_ineligible`, `accounting_unconfirmed`, `target_ineligible`, `cache_entry_exists`, `payload_too_large`, `storage_budget_exhausted` or `storage_unavailable`).
- **Stored payload:** text and `finish_reason` only (StoredCompletion v1). No usage, ids or provider metadata.

## 7. Quota exhaustion

- A hit is served while local quota is exhausted (test, and example step 14) and during an active cooldown, which it leaves unchanged (test). Every miss is still subject to the normal reservation: the same tests show a 429 for a new prompt.
- **Accepted semantics, documented in SECURITY:** hits are not counted in the local ledger, and they do not consume provider quota.

## 8. Storage failures

| Situation | Result | Tested |
| --- | --- | --- |
| Not found or expired | miss → live | yes |
| Ciphertext tampered, alias swapped, stored usage | 500 `cache_integrity`, no dispatch | yes |
| `StorageKeyError`, `database_substituted` at lookup | 500 `cache_integrity`, no dispatch | yes |
| Store unavailable at lookup | 503 `cache_unavailable`, no dispatch, no reservation | yes |
| Entry moved to another principal | invisible: ordinary miss | yes |
| Budget too small for a maximal entry | served live, `not_stored` / `storage_budget_exhausted` | yes |
| Payload over the entry limit | served live, `not_stored` / `payload_too_large` | yes |
| Write failure after completion | live response returned, `not_stored` / `storage_unavailable`, no retry, `COMMITTED` kept | yes |

No atomicity across the quota database and the store is claimed.

## 9. Retention and concurrency

- **Limits:** TTL 3600 s (`ZEROCOST_STORAGE_CACHE_TTL_SECONDS`), a 256 KiB entry limit and a 100 MiB shared budget (the M07.2 settings).
- **TTL behaviour:** hits never extend the TTL (tested). An expired entry is a miss and is replaced atomically by the same `put` transaction that prunes expired rows (tested: new id, new expiry, one row).
- **Eviction:** cache writes never evict. A full budget gives `not_stored`, and recordings are untouched (tested).
- **No single-flight and no distributed lock:** concurrent identical misses each dispatch and are each accounted. One entry is kept; the other response says `not_stored` / `cache_entry_exists` (tested with two concurrent requests: 2 calls, 2 `COMMITTED`, 1 entry).

## 10. Protected storage CLI

`python -m zerocost_gateway.storage.admin` (`storage/admin.py`, new):

| Command | Behaviour |
| --- | --- |
| `stats` | store-wide aggregates: counts per category, logical bytes, budget, entry limit, expired pending cleanup, encryptions used and limit, schema version |
| `list [--category] [--limit 1..500, default 50]` | the configured principal's entries, metadata only: random entry id, category, response alias, created and expires (ISO), an expired flag and size |
| `delete --category C --entry-id ID` | one own entry. Wrong category, another principal's entry and a missing entry all give `storage_entry_not_found`; a malformed id gives `storage_format` |
| `cleanup` | store-wide; expired entries only |
| `purge --category C [--confirm C]` | dry run by default (reports `matching`); `--confirm` must repeat the category and reports `deleted`; own principal and that category only |

- **Configuration:** only the trusted environment: storage settings, the master key, and `ZEROCOST_GATEWAY_API_KEY` for principal commands. No secret is accepted in argv; argparse rejects unknown flags.
- **Safety:** a missing database is an error, and nothing is created (`ProtectedStore(create=False)` plus a pre-check). It deletes rows only, never files. Errors are a single `storage admin: <code>` line with exit 2.
- **Isolation:** a subprocess test proves it loads no provider, quota, routing, registry, credential, core, HTTP, OpenAI or FastAPI module.
- **Repository additions:**
  - `ProtectedStore.list_entries`, `delete_entry` and `purge` (principal-scoped; no ciphertext or fingerprint read);
  - the `create` option;
  - `StorageKeys.check_principal`;
  - `open_protected_store(..., create=)`.
- **§13 documentation correction:**
  - the advice to delete the whole database to replace a recording is removed from ARCHITECTURE (duplicate policy and error table) and SECURITY;
  - the M07.3 report carries dated correction notes in §9 and §14;
  - per-entry CLI deletion is documented;
  - the RECORD duplicate behaviour is unchanged: 409 `recording_exists`, never overwritten.

## 11. Tests

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | PASS, `939 passed in 26.07s` (final run) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_exact_cache_m07.py tests/integration/test_storage_admin_m07.py` | PASS, `90 passed in 5.00s` |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (133 files, Markdown included) |
| `git diff --check`, plus untracked files via `git diff --no-index --check /dev/null <file>` | PASS (after one fix; see below) |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 11/11 |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/exact_cache_offline.py` | PASS, 14/14 steps |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/record_replay_offline.py` | PASS (regression) |
| Credential-pattern scan over the 25 changed and new files | PASS |

- **Counts:** 939 = 849 earlier tests (none modified, none removed) + 78 in `test_exact_cache_m07.py` + 12 in `test_storage_admin_m07.py`. Coverage per area is listed in [TESTING](../TESTING.md#m074-exact-cache-and-storage-administration-tests).
- **Process note:** the first full `set -eu` check run stopped at `git diff --check`, which reported a trailing blank line at the end of `docs/ARCHITECTURE.md`. I fixed the file and reran every check.

Docker step output (abridged):

```text
[validate_docker] 8/11 RECORD then offline REPLAY (M07.3; tmpfs, fake provider, synthetic key)
record_replay: one recorded live execution; replay served it offline with usage=null, zero provider calls and no quota database; modified request missed
[validate_docker] 9/11 LIVE exact cache and storage CLI (M07.4; tmpfs, fake provider, synthetic key)
exact_cache: miss stored, identical request hit with usage=null and no new provider call or reservation; CLI listed metadata only and deleted the entry; lookup missed
[validate_docker] 10/11 bound reservation through the completion service (synthetic, fake provider)
[validate_docker] 11/11 replace container and verify persistence
[validate_docker] PASS
```

## 12. Files

- **New:**
  - `src/zerocost_gateway/core/cache.py`
  - `src/zerocost_gateway/storage/admin.py`
  - `examples/exact_cache_offline.py`
  - `tests/integration/test_exact_cache_m07.py`
  - `tests/integration/test_storage_admin_m07.py`
  - `docs/milestones/M07_4_VALIDATION_REPORT.md`
- **Modified (code):**
  - `src/zerocost_gateway/core/service.py`
  - `src/zerocost_gateway/domain/errors.py`
  - `src/zerocost_gateway/main.py`
  - `src/zerocost_gateway/security/modes.py`
  - `src/zerocost_gateway/settings.py`
  - `src/zerocost_gateway/storage/config.py`
  - `src/zerocost_gateway/storage/crypto.py`
  - `src/zerocost_gateway/storage/repository.py`
  - `scripts/docker_probe.py`
  - `scripts/validate_docker.sh`
- **Modified (docs):**
  - `docs/ARCHITECTURE.md`
  - `docs/SECURITY.md`
  - `docs/REQUIREMENTS.md`
  - `docs/TESTING.md`
  - `docs/ROADMAP.md`
  - `docs/milestones/M07_3_VALIDATION_REPORT.md` (dated correction notes only)
  - `README.md`
  - `CLAUDE.md`
  - `.env.example`
- **Not changed:** quota schema and repository, providers, routing, the registry schema, protected-storage schema and payload versions, and the existing tests.

## 13. Limitations

1. **Offline verification only:** the cache has not served a real provider's completion.
2. **Stochastic reuse:** a hit replays one earlier sample, and there is no per-request opt-out.
3. **Hits bypass local quota counting:** a hit is served while quota is exhausted or in cooldown, and hits are not counted in the ledger (intended and documented).
4. **No single-flight or distributed lock:** concurrent identical misses each dispatch and are accounted.
5. **No cross-database atomicity:** there is a failure window between the accounted completion and the cache write.
6. **Configuration changes orphan entries:** entries under the old identity are unreachable until their TTL, with no automatic invalidation or cleanup of these orphans beyond expiry.
7. **The virtual-alias hit may come from a non-top-ranked candidate:** the order prefers the normal selection, but the first candidate holding a live entry wins.
8. **Store-unavailable fails closed:** if the store is unavailable at lookup, the request is refused (503) rather than served live. This is a deliberate fail-closed choice that reduces availability.
9. **Streaming responses carry no cache header:** headers are sent before completion.
10. **CLI scope:**
    - `stats` and `cleanup` are store-wide;
    - whoever holds the master key and gateway key can administer that principal;
    - row deletion is not secure erasure.
11. **The cache shares the 100 MiB budget with recordings:** a full budget stops cache writes, not recordings, and never evicts.

## 14. Smoke commands (owner-operated)

Offline only, from the repository root, with no `ZEROCOST_*` variable set:

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_exact_cache_m07.py tests/integration/test_storage_admin_m07.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/exact_cache_offline.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet
sh scripts/validate_docker.sh
```

Expected results: `90 passed`, `exact_cache_offline: PASS` (14 numbered steps), `939 passed`, Ruff clean, and `[validate_docker] PASS` with step 9/11 printing the `exact_cache:` line.

**Storage CLI against the owner's own store:** optional and owner-operated only. I did not run it. The owner exports the usual storage variables and the gateway key from their private environment file in a shell, never on the command line, then runs:

```sh
.venv-local/bin/python -m zerocost_gateway.storage.admin stats
.venv-local/bin/python -m zerocost_gateway.storage.admin list --limit 10
.venv-local/bin/python -m zerocost_gateway.storage.admin purge --category exact_cache
```

The final command above is a dry run and deletes nothing.

**Live cache use:** this is live inference and is outside M07.4's offline scope. If the owner chooses to run it, the procedure is: add `ZEROCOST_CACHE_ENABLED=true` and `ZEROCOST_CACHE_CONSENT=true` to an otherwise validated LIVE configuration with protected storage, send the same non-streaming request twice with `max_retries=0`, and expect `X-ZeroCost-Cache: miss` with `stored`, then `hit` with `usage: null` and no new reservation.

## 15. Remaining M07 closure requirements

- Owner review and validation of M07.4. If accepted, the owner authorizes an M07.4 consolidation commit, made with the same `set -eu` checks and an exact count of `939 passed`.
- An owner decision on the accepted semantics in §13: hits during quota exhaustion and cooldown, fail-closed on store unavailability, and stochastic reuse.
- An owner decision on whether live RECORD and live cache validation are required before M07 closes, or are accepted as offline-only for v0.1.0.
- Owner acceptance of M07 as a whole (M07.1–M07.4). Until then, M07 stays IN_PROGRESS. No push or merge has been done.

## 16. Read-only review of M08 dependencies

This is a review only; nothing was implemented.

- **Diagnostics:** M08 (sanitized logs, metrics, reliability) can build on the sanitized diagnostics events already emitted:
  - `recording_not_persisted` and `cache_not_stored` (reason codes only);
  - `provider_response_rejected` and `provider_stream_failed`;
  - the per-request JSON line (request id, outcome code, duration).
- **Metric candidates** that need no new sensitive data:
  - cache outcomes (hit, miss, bypass, and `not_stored` reasons);
  - recording outcomes;
  - storage budget and encryption-counter levels from `ProtectedStore.stats()`;
  - reservation states (`COMMITTED`, `UNKNOWN`).

  Metrics must not label by principal, fingerprint, entry id or prompt.
- **Hit accounting:** cache hits are not in the quota ledger. If M08 wants hit counts or "saved" usage, they need a separate counter, not ledger rows: the ledger must stay a record of dispatches.
- **Audit backlog:** the M08 backlog item (a separate, privacy-conscious reservation audit history and quota-database retention) is independent of protected storage. It must stay a separate database, as decided in M07.2.
- **Reliability gaps** relevant to M08:
  - no single-flight for concurrent cache misses;
  - no cross-database atomicity;
  - no background expiry worker (expiry happens on write or `cleanup`);
  - SQLite busy timeouts are the only contention control.
- **M09 audit backlog:** recorded in ROADMAP and kept unchanged (dependency audit, bundled OpenSSL review, the risks accepted at M07.2).

## 17. Owner validation (2026-12-05)

The owner validated M07.4 and the complete M07 (M07.1–M07.4) within the documented **offline integration** scope. No real provider inference was performed in M07: real-provider RECORD and CACHE are **not** validated.

**Owner-reported results (macOS, owner-operated, synthetic data; reported by the owner, not observed by the implementer):**

| Check | Owner-reported result |
| --- | --- |
| Full offline suite | 939 passed in 26.81 s |
| `exact_cache_offline` | PASS |
| Initial cache miss | PASS |
| Exactly one simulated upstream invocation | PASS |
| COMMITTED accounting | PASS |
| Protected cache entry created | PASS |
| Identical request returns cached text | PASS |
| No additional upstream call on hit | PASS |
| No additional reservation on hit | PASS |
| Cache hit usage is null | PASS |
| Cache response fingerprint | PASS |
| Modified request misses | PASS |
| Storage CLI lists metadata only | PASS |
| Individual deletion by ID and category | PASS |
| Deleted entry no longer hits | PASS |
| New request denied when quota exhausted | PASS |
| Authorized cached response available when quota exhausted | PASS |
| No reservation created for cache hits | PASS |

Docker offline validation had passed 11/11 (§11).

**Example display correction:** the owner noted that the example printed "ok 11" twice, once per deleted entry. This was a display issue, not a failed assertion. Step 11 now prints a single line ("2 entries deleted individually by id and category") after checking every deletion. The assertions are unchanged, and the example test still requires steps 1–14.

**Limitations accepted by the owner:**
- stochastic output reuse by the exact cache;
- no per-request cache opt-out in v0.1.0;
- cache hits excluded from provider quota accounting;
- fail-closed HTTP 503 when storage is unavailable;
- concurrent identical misses may both dispatch;
- no cross-process single-flight;
- the existing protected-storage threat-model limitations;
- offline-only RECORD and CACHE validation.

The outstanding M09 audit requirements are preserved (ROADMAP).
