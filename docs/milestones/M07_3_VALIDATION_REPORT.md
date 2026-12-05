# M07.3 Validation Report: Secure Record & Offline Replay

- **Status:** M07.3 **VALIDATED (offline integration)** by the owner on 2026-12-04 (§17). Live RECORD is not validated. M07 IN_PROGRESS.
- **Date:** 2026-12-04
- **Branch:** `m07-offline-execution`.
- **Baseline:** the M07.2 consolidation commit `80fb74f6892bad1edc244a7c5a6f80033bec5f16` (§1). The owner authorized a local M07.3 consolidation commit on `m07-offline-execution` (not pushed, not merged).
- **Evidence class:** implemented and offline verified, with synthetic keys, a synthetic in-process provider or `httpx.MockTransport`, and temporary databases. **Nothing was live verified**: no real provider was called and nothing was recorded from one.
- **Not accessed:** no live inference was run, and no provider credential, private registry, owner database or owner storage key was read.

## 1. M07.2 closure and consolidation commit

- The owner validated M07.2 within its local trusted-host threat model. The owner-reported macOS results and the risks retained for M09 are recorded in [M07_2_VALIDATION_REPORT §14](M07_2_VALIDATION_REPORT.md); ROADMAP and CLAUDE.md were updated.
- **Commit:** `80fb74f6892bad1edc244a7c5a6f80033bec5f16` `feat(m07.2): add encrypted principal-bound protected storage`, on `m07-offline-execution`. Not pushed, not merged into `main`. No existing commit was amended and no history was rewritten.
- **How it was made:** one `set -eu` script, so that any failing check stopped it before `git commit`:
  1. confirm nothing was already staged;
  2. run a credential-pattern scan over the 26 listed files;
  3. run pytest and require exactly `796 passed`;
  4. run `ruff check` and `ruff format --check`;
  5. run `git diff --check`;
  6. stage the 26 listed files by name (no stage-all);
  7. run `git diff --cached --check`;
  8. refuse private file patterns and check that exactly 26 files were staged and nothing was left unstaged.
- **Result:** every check passed and the commit was created. The working tree was clean afterwards.
- **Process note:** an earlier interactive check during the M07.2 commit preparation did not run its credential scan, because zsh does not split words. I saw this before staging and moved every check into the POSIX `sh` script. Later, during M07.3, `git diff --check` reported a trailing blank line but my command continued, because a `;` broke the `&&` chain. No Git write was involved. I fixed the file and reran every check under `set -eu` (§12).

## 2. Execution-mode policy

| Mode | Behaviour | Startup requires | Refused at startup |
| --- | --- | --- | --- |
| `mock` | M07.1, unchanged | gateway key | live settings and files, consent, replay aliases |
| `live` | M06, unchanged; never records or opens the store | live settings | consent, replay aliases |
| `record` | unchanged live pipeline + consented persistence | live settings, `LIVE_INFERENCE_ENABLED`, `RECORDING_CONSENT`, storage (opened at startup) | missing consent, live or storage; paid fallback; replay aliases; wrong key or unsafe path |
| `replay` | exact recordings, offline | storage (opened at startup), `REPLAY_ALIASES` | live inference, registry or quota files, paid fallback, consent, `mock-` or duplicate aliases, wrong key |

The mode remains trusted configuration: a mode header is ignored, and an `execution_mode` body field is rejected (400). `require_live_dispatch` and the evidence guard now admit LIVE and RECORD. This is the only change to the live entry-point guards, and every evidence, quota and capability check is unchanged.

## 3. Recording architecture

- **`core/recording.py`** (new, framework-free, no I/O): the scope check, the canonical request identity, result eligibility and the response-marking constants.
- **`core/service.py`:**
  - `complete()` routes REPLAY to `_replay_complete`;
  - RECORD runs `_record_prepare` (pre-dispatch checks), then `_live_complete` (the former live branch, moved without logic changes), then `_record_persist`;
  - `build_service` opens the store only for `record` and `replay`.
- **`quotas/repository.finish`** now returns the state it committed (`COMMITTED` or `UNKNOWN`). `_execute_reserved` attaches it to the result as `accounting`. The quota schema (v4) is unchanged.
- **`storage/repository.py`** gains two read-only helpers: `exists()` (live entry, no decryption) and `available_bytes()`.
- **`main.py`:** derives the principal after authentication in RECORD and REPLAY, marks every REPLAY response, and copies the RECORD outcome headers.

## 4. Recording eligibility and consent

- **Consent:** `ZEROCOST_RECORDING_CONSENT=true` is required. It is off by default, refused outside `record`, and never granted by a request.
- **Refused before dispatch** (400 `recording_unsupported`, no reservation): streaming, `stream_options`, `tools`, `tool_choice`, tool calls or results in the history.
- **Recorded only if:** `finish_reason: stop`, non-empty text, no tool call, gateway validation passed (including the JSON schema), provider usage present, and the ledger state is `COMMITTED`.
- **Returned but not recorded:** truncated, `content_filter`, empty, or no usage / `UNKNOWN` results. The response carries `X-ZeroCost-Recording: not_recorded` and a reason. Failed or invalid responses keep their normal errors and are never recorded.
- **Stored payload** (StoredCompletion v1): text and finish reason only. Usage, prompts, raw HTTP data, provider metadata, tool calls and Gemini signatures are never stored.

## 5. Fingerprint design

- **Canonical document:** UTF-8 JSON with sorted keys, compact separators and `allow_nan=False`, containing:
  - `identity_version` 1 and `contract` `zerocost/chat.completions/v1`;
  - the requested alias;
  - every message in order, with its role and exact content;
  - `temperature` and `top_p` (null when omitted);
  - `max_tokens`;
  - `stop` in its exact form;
  - `response_format` with the full schema;
  - `stream: false`.
- **Fingerprint:** the document is keyed with the M07.2 HMAC (the `recording` category key, bound to the principal and the fingerprint version). Only the 32-byte digest is stored.
- **Mode-independent:** the execution mode is not part of the identity, so RECORD and REPLAY match.
- **Fail-closed field guard:** `CompletionRequest` and `ChatMessage` fields are pinned. A new field makes recording and replay fail closed instead of being silently ignored.
- **Omitted versus explicit:**
  - `temperature`, `top_p` and `response_format`: omitted is distinct from an explicit value;
  - `max_tokens`: the default equals an explicit 128, because the gateway always sends it;
  - `stop`: `"x"` and `["x"]` are distinct.
- **Not normalized:** Unicode and whitespace. Lone surrogates are already rejected by the request contract. Semantic matching is out of scope.

## 6. Principal integration

- **Derivation:** `principal = HMAC(principal subkey, bearer)`. It is computed in `main.authenticate` only after the constant-time key check, and only in RECORD and REPLAY. It is stable across restarts (tested). The raw key is never stored, and no identity comes from bodies, prompts, headers, tools or provider metadata.
- **Trust domain:** one gateway key is one principal and one trust domain.
- **Gateway key rotation:** a new key gives a new principal. In tests, the old recordings returned a 404 identical in body and headers to a missing recording. There is no identity migration.

## 7. Replay authorization

- **Offline authorization:** `ZEROCOST_REPLAY_ALIASES` (JSON list, up to 64 entries, alias pattern enforced, `mock-` and duplicates refused). It is independent of registry evidence, billing state and credentials, and never grants live authorization.
- **Discovery:** `/v1/models` lists exactly the configured aliases and never reads storage.
- **Requested alias not listed:** 404 `model_not_found`, before any storage lookup.

## 8. Physical and virtual alias contract

- The fingerprint binds the requested alias. The store's authenticated `alias` field holds the response alias (physical, or the selected physical alias for a virtual request). The payload contract did not need a new version.
- **Replay:** both aliases must be authorized, otherwise 403 `replay_alias_unauthorized`. No routing is used, and target and provider model identifiers never appear (tested with `smoke-auto` → `smoke-groq`).

## 9. Duplicate recording policy

- **Unexpired recording exists:** 409 `recording_exists` before dispatch. RECORD never serves stored content and never overwrites a recording. A second RECORD with different upstream text is also refused, and the original is preserved.
- **Same request in flight in this process:** 409 `recording_in_progress` before dispatch (two concurrent requests gave one dispatch in tests).
- **Across processes:** both may dispatch. The first commit wins; the other returns its live completion with `not_recorded` / `recording_exists`, and both executions are accounted.
- **Replacement:** an expired recording is replaced by the next RECORD. There is **no per-recording deletion tool** yet: replacing an unexpired recording means waiting for expiry or deliberately removing the store while the gateway is stopped.
  - *Correction (M07.4, 2026-12-04):* removing the whole store is no longer the recommended path. The M07.4 storage CLI deletes a single recording by entry id and category (`python -m zerocost_gateway.storage.admin delete --category recording --entry-id <id>`). The duplicate policy above is unchanged. See [M07_4_VALIDATION_REPORT](M07_4_VALIDATION_REPORT.md).

## 10. Storage failure behaviour

- **Before dispatch** (nothing reserved):
  - store error → 503 `recording_unavailable`;
  - budget cannot hold a maximum-size entry → 507 `storage_budget_exhausted`.
- **After a successful completion:** the validated live response is returned with `X-ZeroCost-Recording: not_recorded` and one of these reasons: `storage_unavailable`, `storage_budget_exhausted`, `payload_too_large` or `recording_exists`. A sanitized diagnostic line records only the reason.
- **Never:** a repeated provider call, a changed accounting state or a fabricated recording.
- **Not atomic:** the quota database and the protected store are not committed together. A crash between the provider completion and the storage commit leaves correct accounting and no recording.
- **No fallback:** no plaintext fallback and no fallback to another mode.

## 11. Accounting guarantees

- RECORD makes exactly the attempts the live pipeline authorizes, with normal reservation and reconciliation (one call and `COMMITTED` in every recorded test).
- Recording requires the ledger's own `COMMITTED` state. A provider HTTP 200 alone is not enough.
- **Pre-dispatch refusals spend nothing:** unsupported request, duplicate, in-flight duplicate, storage unavailable, budget exhausted. The tests check `upstream.calls == 0` and an empty ledger.
- **REPLAY hits, misses and errors:** no quota manager, no quota database (the file is never created), no cooldown, no routing statistic and no credential lookup. The live boundary still refuses REPLAY.

## 12. Test results

Final run (2026-12-04), every check under `set -eu` (a temporary local script, `checks.sh`, outside the repository):

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | PASS: **849 passed** |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS |
| `git diff --check` and `git diff --no-index --check /dev/null <file>` for untracked files | PASS |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 10/10 (output below) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/record_replay_offline.py` | PASS, 10/10 steps |

**Test count:** 796 before M07.3, minus 12 superseded REPLAY/RECORD expectations, plus 65 new tests in `test_record_replay_m07.py`, gives 849.

**The 12 removed cases** expected 501 `execution_mode_unavailable` for modes that now exist:
- `test_unavailable_modes_start_without_live_dependencies` (2);
- `test_replay_and_record_refuse_every_request` (2);
- `test_unavailable_modes_do_not_fall_back_even_when_live_is_configured` (2);
- the RECORD cases of two parametrized offline-only tests (5), because RECORD is a live mode;
- `test_unavailable_modes_never_call_provider` (2 → 1, replaced by `test_record_and_replay_without_their_requirements_never_call_provider`).

The M07.2 storage test was narrowed to MOCK and renamed. No assertion about MOCK or LIVE was weakened. During editing, two unrelated M07.1 tests and four imports were removed by mistake; I found this by comparing test lists against HEAD and restored them verbatim.

Docker output (steps 5–10):

```text
runtime: uid=10001 health=200 version=200 auth-deny=401 egress=blocked license=shipped
mock: catalog, deterministic text, two-turn tools, json, 429/503/504/502/404, stream=400, auth=401, synthetic header, no quota database, network none
storage: cryptography=51.0.1 openssl='OpenSSL 4.1.1 1 Dec 2026' sqlite=3.46.1 round-trip, principal isolation, no plaintext, owner-only files, tamper rejected, wrong key refused
record_replay: one recorded live execution; replay served it offline with usage=null, zero provider calls and no quota database; modified request missed
reserve: one bound COMMITTED reservation …
verify: reservation persisted across replacement; persisted usage enforced the synthetic limit with zero provider calls on denial
```

## 13. Files changed

- **New:**
  - `src/zerocost_gateway/core/recording.py`
  - `examples/record_replay_offline.py`
  - `tests/integration/test_record_replay_m07.py`
  - this report
- **Modified source:**
  - `core/service.py`
  - `main.py`
  - `security/modes.py`
  - `security/guard.py` (one condition)
  - `settings.py` (`recording_consent`, `replay_aliases`)
  - `domain/errors.py` (the M07.1 `ExecutionModeUnavailableError` was removed; RECORD/REPLAY errors added)
  - `domain/contracts.py` (`CompletionResult.accounting`)
  - `quotas/repository.py` (`finish` returns its state)
  - `storage/repository.py` (`exists`, `available_bytes`)
- **Scripts:** `scripts/docker_probe.py` (`record_replay`) and `scripts/validate_docker.sh` (now 10 steps).
- **Tests:** `test_execution_modes_m07.py`, `test_protected_storage.py`, `tests/unit/test_gateway.py`.
- **Docs:** `.env.example`, `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md`, `docs/SECURITY.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/TESTING.md`.

## 14. Known limitations

1. **Offline verification only:** RECORD has not run against a real provider. Live recording behaviour, including real provider usage and truncation patterns, is not verified.
2. **Sensitive content:** recorded completion text is sensitive. Encryption protects only against theft of the database alone. No redaction is applied or claimed.
3. **No cross-database atomicity:** there is a failure window between the accounted completion and the storage commit.
4. **Cross-process duplicates:** two processes can both dispatch the same RECORD request; one recording is kept and both executions are accounted. The in-process guard does not cover this.
5. **No per-recording deletion tool:** replacement needs expiry or a deliberate removal of the store. *(Superseded in M07.4: per-entry deletion through the storage CLI; whole-store removal is no longer recommended.)*
6. **Identity does not cover the registry:** the identity binds the requested alias, not the target or registry revision.
7. **One trust domain:** one gateway key is one principal, and gateway key rotation orphans recordings until they expire.
8. **Replay ids and timestamps are fresh:** the original completion id and time are not preserved.
9. **Pre-dispatch budget check is conservative:** it refuses whenever a maximum-size entry would not fit.
10. **M07.2 risks retained for M09 still apply:** unauthenticated `size`, the counter under restored copies, filesystem races and trusted-host assumptions, the bundled-OpenSSL review, `pip-audit` and the image re-scan.
11. **SDK retries:** OpenAI SDKs retry 409 and 5xx by default. Clients should set `max_retries=0`; any retry is refused again before dispatch.

## 15. Owner-operated offline commands (synthetic only)

None of these commands uses a provider key, the owner's storage key or the owner's databases. The example refuses to run if any `ZEROCOST_*` variable is set.

```zsh
cd /path/to/zero-cost-llm-gateway   # repository root
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_record_replay_m07.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/record_replay_offline.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider
sh scripts/validate_docker.sh
```

Expected:
- `65 passed`;
- ten `ok` lines followed by `record_replay_offline: PASS`;
- `849 passed`;
- `[validate_docker] PASS`, with step 8/10 printing the `record_replay:` line above.

A live RECORD smoke would be live inference. It is not authorized for this milestone and needs a separate owner decision.

## 16. Dependencies for M07.4 (Exact Cache)

- **Separate category and policy:** use the `exact_cache` category, its TTL and its own consent and policy. It must stay separate from recordings: a cache may refresh entries, recordings may not.
- **Cache identity:** decide whether the cache reuses the M07.3 canonical document (a new version and the cache category key) and whether entries should also bind the registry target or revision.
- **Cache-hit semantics in LIVE:** marking, `usage`, accounting (no reservation on a hit), and interaction with virtual routing.
- **Concurrency:** cross-process duplicate suppression, if needed (for example a short reservation row in the store).
- **Operator tooling:** per-entry deletion and listing for recordings and cache entries, without revealing other principals.
- **Unchanged constraints:** no semantic cache, no tools, no streaming.

## 17. Owner validation (2026-12-04)

The owner validated M07.3 within its documented **offline integration** scope. No real provider inference was performed, and live RECORD is **not** validated.

**Owner-reported results (macOS, owner-operated, synthetic data; reported by the owner, not observed by the implementer):**

| Check | Owner-reported result |
| --- | --- |
| Dedicated integration tests (`test_record_replay_m07.py`) | 65 passed in 5.15 s |
| RECORD request served | PASS |
| Exactly one simulated upstream invocation | PASS |
| COMMITTED accounting | PASS |
| One protected recording | PASS |
| RECORD output not marked synthetic | PASS |
| Restart in REPLAY without provider or registry | PASS |
| Identical request replayed | PASS |
| Replay response identification | PASS |
| No historical usage reported as new usage | PASS |
| No provider credential configured | PASS |
| Zero upstream calls during replay | PASS |
| Zero live quota reservations during replay | PASS |
| Modified request returns `replay_not_found` | PASS |
| `record_replay_offline` | PASS |
