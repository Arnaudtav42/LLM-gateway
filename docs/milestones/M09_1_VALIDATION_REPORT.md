# M09.1 — Final Security & Dependency Audit: validation report

- **Status:** **VALIDATED — CONDITIONAL GO** (owner, 2026-12-06), for release-candidate preparation only. This is not an authorization to publish. The first audit pass ran 2026-12-05 and the targeted review 2026-12-06 (§26). M09 remains IN_PROGRESS. Owner results: §27.
- **Branch:** `m09-release-audit`, based on `4a0ad9c` (= `main`, the consolidated M08 commit). The M09.1 changes are committed locally on `m09-release-audit` (owner-authorized, §27). No tag, remote, push or publication.
- **Recommendation:** **CONDITIONAL GO** (§22). No unresolved applicable CRITICAL or HIGH finding. The conditions are owner decisions before any publication.
- **Scope limits:**
  - Offline review of this repository, plus public advisory and registry lookups.
  - No live inference, provider API call, credential, owner database or backup, storage key, or ignored private file.
  - Not a native-code audit, a malware review, a penetration test, an external security certification or a legal opinion. The tests and scans below are this project's own evidence; they certify nothing.

## 0. Closure of M08 (completed before the audit)

- **Owner M08.4 results recorded:**
  - full suite 1098 passed in 41.36 s;
  - reliability suite 31 passed in 7.76 s;
  - `reliability_offline` PASS 15/15.
- **Status changes:** M08.4 and M08 were marked VALIDATED in ROADMAP and CLAUDE.md. The accepted M08 limitations are recorded in ROADMAP §M09.
- **Commit `4a0ad9cfe9eb9125867b5538f0b0fed22da2601f`** "test(m08.4): validate cross-component reliability and crash recovery":
  - parent `005c861`;
  - 13 files;
  - exactly 1098 tests;
  - checks chained with `set -eu`.
- **Branches:**
  - The tree was clean.
  - `main` was fast-forwarded to `4a0ad9c`, and `m09-release-audit` was created from it.
  - Old branches are kept.
  - No force, rebase, amend, reset or push.

## 1. Method

- **Manual source review** of the security-relevant code:
  - API and authentication: `main.py`, `local_server.py`.
  - Guard and dispatch: `security/` (guard, dispatch binding, credential resolution, modes).
  - Credentials and service: `credentials/manager.py`; the `core/service.py` dispatch, fallback and finish paths, and request logging.
  - Adapters: the three provider adapters, the streaming adapter, `providers/bounded.py`, and the Gemini continuation store and native provider.
  - Storage, ledger and audit: storage repository, crypto and files; quota repository initialization; audit store initialization.
  - Cache and recording: their contracts.
  - Deployment and docs: Dockerfile, compose, `.dockerignore`, settings bounds, and the security documentation.
- **What I did not inspect line by line** is marked NOT_VERIFIED in §2:
  - every branch of `core/service.py`;
  - routing scoring;
  - the full audit export and drain code;
  - LiteLLM's internals.
- **Corrections** follow §21: reproduce, add a regression test, apply a minimal fix, run a mutation check, run the full verification.

## 2. Attack-surface inventory

Verification column:
- **R** = manual review;
- **T** = existing tests;
- **N** = new M09.1 test;
- **S** = scanner;
- **NV** = NOT_VERIFIED.

| Surface | Threat | Trust boundary | Mitigation (source) | Coverage | Residual risk | Verification |
|---|---|---|---|---|---|---|
| `POST /v1/chat/completions` | unauthenticated use; oversized body; schema abuse | network client → gateway | bearer `hmac.compare_digest`, fail closed on empty key (`main.py:194`); `RequestSizeLimit` (exact path); schema, tool and depth bounds (`security/dispatch.py`); pydantic contracts | R, T | shared key = one principal (documented M06-V) | R/T |
| `GET /v1/models`, `/metrics` | enumeration, metrics leakage | client → gateway | same bearer; metrics read memory only | R, T | none new | R/T |
| `GET /health`, `/version` | version disclosure | unauthenticated | returns status and package version only | R | INFO (F12) | R |
| `local_server` (owner-attested) | remote use through proxy or tunnel | loopback only | binds `127.0.0.1`, rejects forwarded headers (`main.py:149`) | R, T | same-host tunnel looks local (documented) | R/T |
| CLIs (storage, audit, doctor, quotas.admin, keygen) | misuse against wrong files | local operator | open-only and read-only modes, filesystem checks, owner confirmation | T (M07.4–M08.4) | operator trust | T |
| Configuration (env, registry YAML, quota policy) | paid or unknown targets enabled | operator | `security/guard.py` free-only, zero price, evidence window, OpenRouter BYOK and upstream pin | R, T | evidence is an operator assertion (F14) | R/T |
| Credentials | leakage, wrong key used | env var reference | `resolve_secret` reference regex and placeholder refusal; `CredentialManager` binds credential→account→project→target; `SecretStr` | R, T | process memory, environment | R/T |
| Provider adapters | SSRF, redirects, proxies, retries, unbounded or compressed body | gateway → fixed HTTPS hosts | fixed endpoints, `trust_env=False`, no redirects, `verify=True`, `retries=0`, single-attempt LiteLLM handler; **bounded identity-only body (F03, F18)** | R, T, N | live provider encoding behaviour NOT_VERIFIED | R/T/N |
| Gemini native URL | path injection via model id | registry | `gemini-[A-Za-z0-9._-]+` (`gemini_native.py:38`) | R, N | none | R/N |
| Gemini continuation | signature leak, replay across principals | in-memory | HMAC-indexed by principal, target, prefix and message; 128 entries, 64 KiB, 600 s | R, T | single process only (documented) | R/T |
| Quota ledger (SQLite) | rollback, corruption, foreign schema, substitution | local filesystem | WAL, BEGIN IMMEDIATE, clock monotonicity, version refusal **before any change (F01)** | R, T, N | no file identity (F15); trusted host | R/T/N |
| Protected storage | confidentiality, budget bypass, nonce reuse | local filesystem + master key | AES-256-GCM per-database HKDF key, HMAC key binding, 2³¹ counter, owner-only files; **budget from blob lengths (F02)** | R, T, N | counter in an unauthenticated file (documented) | R/T/N |
| Audit database | tampering, leakage | local filesystem | sanitized events, application_id and version checks before WAL | R, T | not encrypted, not tamper-evident (documented) | R/T |
| Logging and metrics | prompt or secret leakage | stdout, `/metrics` | sanitized JSON fields and enumerated codes | R, T, N | none new | R/T/N |
| Python dependencies | known CVEs, supply chain | PyPI | lock with hashes; pip-audit and OSV | S | point-in-time | S |
| Container | OS CVEs, privilege | Docker host | non-root UID 10001, allowlist `.dockerignore`, **OpenSSL pin (F04), compose hardening (F05)** | S, R, T | 47 unfixed HIGH (§16) | S/R |
| Git history | committed secrets | publication | gitleaks plus manual patterns | S, R | refs/codex trees (F09), author email (F10) | S/R |
| `core/service.py` (all branches), routing scorer, audit export | logic errors | — | — | T only | — | **NV** (not fully inspected line by line) |

## 3. Findings and dispositions

Severity: CRITICAL / HIGH / MEDIUM / LOW / INFORMATIONAL. Every finding has an explicit disposition. None is CRITICAL or HIGH.

| ID | Severity | Type | Disposition |
|---|---|---|---|
| M09.1-F01 | LOW | functional defect | **FIXED** (uncommitted), regression-tested |
| M09.1-F02 | LOW | confirmed vulnerability (write-access precondition) | **FIXED**, regression-tested |
| M09.1-F03 | LOW | potential weakness | **FIXED**, regression-tested; completed by F18 |
| M09.1-F04 | MEDIUM | confirmed vulnerability (dependency) | **FIXED in image**; local interpreter: pending owner (F13) |
| M09.1-F05 | LOW | potential weakness | **FIXED** (compose), runtime-verified |
| M09.1-F06 | LOW | potential weakness | **DEFERRED to M09.2** (owner-approved: digest pinning) |
| M09.1-F07 | LOW | confirmed vulnerability (unused component) | **DEFERRED to M09.2** (owner-approved: remove pip, rescan) |
| M09.1-F08 | 47 HIGH advisories (scanner rating) | unfixed upstream | **per-advisory disposition in §16**: none reachable in the gateway runtime; monitored |
| M09.1-F09 | LOW | potential weakness (publication) | **OWNER DECISION RECORDED**: refs kept; never `--mirror` or `--all` |
| M09.1-F10 | INFORMATIONAL | publication privacy | **RESOLVED** (2026-12-06): the earlier ACCEPTED_BY_OWNER was superseded by the owner's privacy decision; the author e-mail was replaced in all commits (M09.2 report section 24) |
| M09.1-F11 | INFORMATIONAL | scanner false positive | **CLOSED** (synthetic key) |
| M09.1-F12 | INFORMATIONAL | accepted limitation | **ACCEPTED** (documented) |
| M09.1-F13 | LOW | owner environment | **PENDING OWNER ACTION** before future live use |
| M09.1-F14 | INFORMATIONAL | accepted limitation | **ACCEPTED** (documented) |
| M09.1-F15 | LOW | potential weakness | **DEFERRED** (needs a format change); risk documented |
| M09.1-F16 | INFORMATIONAL | test hygiene | **OPEN** (later milestone) |
| M09.1-F17 | INFORMATIONAL | documentation gap | **FIXED** |
| M09.1-F18 | MEDIUM | potential weakness in the F03 fix | **FIXED** (§26), regression-tested |
| M09.1-F19 | INFORMATIONAL | report error | **CORRECTED** (§14, §26) |

### M09.1-F01: a future-schema ledger was refused only after its header was rewritten (§10)

- **Location:** `src/zerocost_gateway/quotas/repository.py` `QuotaRepository.__init__`. At `4a0ad9c`, `PRAGMA journal_mode=WAL` (line 128) ran before the `user_version` check (line 131).
- **Precondition:** the gateway, the CLI or the doctor (non-read-only) opens a ledger with an unsupported (newer) `user_version`, for example after a downgrade.
- **Impact:**
  - The request is correctly refused, and no row changes.
  - But a rollback-journal file was switched to WAL. That rewrites header bytes 18–19 and leaves `-wal` and `-shm` files.
  - So an unsupported file was persistently modified. There is no data loss or authorization impact.
- **Synthetic reproduction:**
  - A DELETE-mode SQLite file with `user_version=99`.
  - Run `QuotaRepository(path)`: it raises `QuotaPersistenceError`.
  - Before the fix: SHA-256 changed and `journal_mode` became `wal`.
  - After the fix: bytes are identical, `journal_mode` stays `delete`, and there are no sidecars.
- **Correction:**
  - Read `user_version` and refuse versions outside `0..5` before the WAL switch (`repository.py:127`).
  - The in-transaction check is kept, which covers a race with a concurrent writer.
  - No migration and no format change.
- **Other init paths:** `ProtectedStore._initialize` and `AuditStore._initialize` already check `application_id` and `user_version` before any WAL change. Their read-only modes use `mode=ro`.
- **Regression tests:**
  - `test_future_schema_ledger_is_refused_without_rewriting_its_header` (versions 6, 99 and 2³¹−1; `audit=None` and `audit=True`);
  - `test_supported_rollback_journal_ledger_still_opens_and_moves_to_wal`.
  - Mutation check: the fix reverted fails 3 tests.
- **Residual:** the `.init.lock` file next to the ledger is still created.

### M09.1-F02: unauthenticated `size` metadata could bypass the storage budget (§11)

- **Location:** `src/zerocost_gateway/storage/repository.py`. At `4a0ad9c`, `sum(size)` was used in `put` (line 345), `available_bytes` (line 433) and `stats` (line 558).
- **Precondition:** write access to the owner-only store file, which is a trusted-host violation.
- **Impact:** `size=1` on rows lets later writes exceed `ZEROCOST_STORAGE_BUDGET_BYTES`, and makes stats under-report usage.
- **Synthetic reproduction:** budget 600; one entry of 344 real bytes; then `UPDATE entries SET size=1`. A second similar entry was accepted before the fix and is refused after it.
- **Correction:**
  - Derive the logical size in SQL from `length(nonce) + length(ciphertext)` (constant `STORED_BYTES`, line 82).
  - This covers the budget, `available_bytes`, `stats` and `list_entries`.
  - The column is still written, so there is no schema or crypto-format change.
- **Regression test:** `test_understated_size_metadata_cannot_bypass_the_storage_budget`. Mutation check: fails when reverted.
- **Residual:** a file writer can still delete or add rows, lower the encryption counter, or fill the disk (documented trusted-host limits).

### M09.1-F03 and F18: bounded non-streaming upstream bodies (§6, §8, §26.2)

- **Original weakness (F03):** `http_adapter.py`, `gemini_native.py` (which checked 128 KiB only *after* buffering) and the LiteLLM Groq path buffered whole response bodies.
- **Gap found in the F03 fix by the targeted review (F18, MEDIUM before correction):**
  - The first fix counted raw transport bytes. But `client.post` buffers through httpx's decoder, which handles gzip, deflate and zstd (`zstandard` is installed).
  - An upstream ignoring `Accept-Encoding: identity` could therefore send ≤ 1 MiB compressed that expands without bound while buffered (for example 8 KiB of gzip → 8 MiB).
  - This was **demonstrated in the mutation check**: with the encoding refusal removed, 19 tests fail.
- **Correction:** `providers/bounded.py` `BoundedTransport`, used by all three non-streaming adapters, now acts in two phases.
  - Before reading any body byte, it:
    - sends `Accept-Encoding: identity`;
    - refuses any `Content-Encoding` other than absent or `identity`, including lists such as `gzip, identity` (reason `unsupported_content_encoding`);
    - refuses a declared `Content-Length` above 1 MiB (`response_too_large`).
  - While reading, it counts the raw chunk bytes and raises once the total exceeds 1 MiB.
- **Mapping:** adapters map `ResponseRefused(reason)` to `ProviderResponseError(reason)`. The public error stays generic (`provider_response`, 502), and nothing from the body is kept.
- **Verification matrix** (tests in `tests/integration/test_security_audit_m09.py`):

| Property | Evidence | Result |
|---|---|---|
| Enforced during incremental reading, before full allocation | `_LimitedStream` counts per chunk and raises before yielding the chunk that crosses the limit; httpcore reads ≤ 64 KiB per chunk, so at most one chunk beyond the limit is allocated | **PASS** (review + chunked tests) |
| Missing Content-Length | `oversized_chunked` responder (no length) | **PASS** |
| Incorrect Content-Length (understated `10`, non-numeric `1e9`) | `test_length_headers_chunking_and_error_statuses_cannot_bypass_the_bound` | **PASS** |
| Declared oversize length | refused before reading (`oversized_declared`) | **PASS** |
| Oversized single chunk | `single_huge_chunk` (2 MiB in one chunk from a mock transport) | **PASS** (refused; a mock can hand over a chunk already allocated by itself, the real transport cannot exceed its read size) |
| Compressed bodies (gzip, deflate, zstd, br, `gzip, identity`, unknown) | `test_encoded_bodies_are_refused_before_any_decompression` (3 adapters × 6 encodings, body never read) + native Gemini test | **PASS** |
| Explicit `Content-Encoding: identity` | `test_explicit_identity_encoding_is_accepted` | **PASS** |
| HTTP error bodies (429, 500) bounded | same matrix test: oversize error bodies are refused as `response_too_large` (not misreported as a rate limit) | **PASS** |
| Streaming limits intact | streaming adapter unchanged: reads `aiter_raw()` (never decompresses; an encoded stream fails SSE/UTF-8 parsing), 64 KiB line, chunk and content limits, error statuses not read | **PASS** (review + existing M06 tests) |
| Conservative accounting | `test_oversized_response_is_unknown_and_never_falls_back`: ledger `UNKNOWN`, slot released, consumed `NULL` (estimate stays charged) | **PASS** |
| No extra attempt or fallback | same test: one upstream request, the configured fallback target is called 0 times; existing `test_non_rate_provider_errors_never_fallback` | **PASS** |
| No sensitive content logged | `test_refused_oversized_bodies_never_disclose_content_or_credentials` (sentinel body, caplog, exception strings, `from None`) | **PASS** |
| Largest legitimate body still passes | `test_largest_legitimate_upstream_bodies_still_pass` (65,536 `é` escapes ≈ 393 KiB) | **PASS** |

- **Compatibility of 1 MiB with output budgets:**
  - Every live request is capped at `max_tokens` ≤ `Settings.max_output_tokens` ≤ 4096 (`guard.py:62`), whatever a registry model advertises: `maximum_output_tokens` has no upper bound, but the guard applies to every dispatch. 1 MiB / 4096 = 256 response bytes per output token.
  - The gateway also refuses any normalized response with more than 65,536 content characters or 16 tool calls, and post-checks tool arguments (≤ 16 KiB each).
  - Groq GPT-OSS reasoning is suppressed (`include_reasoning: false`), and OpenRouter reasoning is excluded.
  - A legitimate response can only reach the bound through pathological escaping (every character an `\uXXXX` escape or surrogate pair) at token densities far above real tokenizers. That case would fail closed (UNKNOWN, no fallback), not leak.
- **NOT_VERIFIED:** real-provider behaviour with `Accept-Encoding: identity` and the new refusal of encoded non-streaming responses.
  - If a provider compressed despite `identity`, non-streaming calls to it would fail closed with `unsupported_content_encoding`, accounted UNKNOWN.
  - Streaming already sends `identity` and was owner-validated live in M06.
  - No live inference was run.

### M09.1-F04: system OpenSSL 3.5.9 in the image (§15)

- **Finding:** Debian `openssl`/`libssl3t64` `3.5.9-1~deb13u1` were affected by the OpenSSL advisories of 2026-11-10, 2026-11-17 and 2026-11-24.
  - The OpenSSL project rates all of them Low; Trivy, from vendor/NVD data, rated two HIGH and seven MEDIUM.
  - **CVE-2026-35190** (TLS 1.3 key-share out-of-bounds read) is reachable from a network peer before certificate verification, with DoS impact.
- **Correction:** the Dockerfile pins `libssl3t64`, `openssl` and `openssl-provider-legacy` `3.5.10-1~deb13u1`. The image reports `OpenSSL 3.5.10 1 Dec 2026`, and the re-scan shows no OpenSSL finding.

### M09.1-F05: compose hardening (§16)

- **Change:** `compose.yaml` now sets `read_only: true`, a `/tmp` tmpfs, `cap_drop: [ALL]` and `no-new-privileges:true`.
- **Verified** under an isolated compose project (`zc-m091-audit`, its own volume, removed afterwards):
  - health 200;
  - read-only root;
  - `CapEff 0`, `NoNewPrivs 1`;
  - `su` fails;
  - port bound to `127.0.0.1` only.
- **Owner volumes:** no pre-existing quota volume existed, and none was touched.

### M09.1-F06 and F07: base images by tag; unused base-image `pip` 25.0.1

- **F06:**
  - `ghcr.io/astral-sh/uv:0.9.26` and `python:3.12-slim` are pinned by tag only.
  - **Owner decision (2026-12-06): approved for M09.2**, together with digest pinning, the release rescan and the licence notices.
- **F07:**
  - Advisories: CVE-2025-8869, CVE-2026-13346, -3219, -6357, -8643 (MEDIUM) and CVE-2026-1703 (LOW).
  - Location: pip lives in `/usr/local/lib/python3.12/site-packages`, outside the application venv. The gateway never invokes it, and the gateway user cannot write site-packages.
  - **Owner decision (2026-12-06): approved for M09.2**, to remove pip and rescan.

### M09.1-F09: non-branch refs `refs/codex/turn-diffs/checkpoints/*`

- **Finding:** three refs point directly at **tree** objects (`aeeecbf`, `4014bae`). Their 101 paths all exist in history, none is ignored or private-named, and gitleaks found nothing in them.
- **Owner decision (2026-12-06):**
  - keep all existing local refs; no ref deletion;
  - **never use `git push --mirror` or `git push --all` for the initial public release**;
  - only explicitly authorized public refs may eventually be pushed.

### M09.1-F10: author e-mail in commit metadata

- **Finding:** all 10 commits carry the owner's personal author address (redacted here).
- **Disposition:** **ACCEPTED_BY_OWNER** (2026-12-06, decision received during M09.2). The owner explicitly accepts public exposure of the existing author address. All commit identities and hashes are preserved; no history rewrite is required. No longer a publication blocker.
- **Superseded (2026-12-06, owner decision during M09.2):** the owner chose to remove the personal address. An owner-authorized history rewrite replaced it with the GitHub no-reply address in all 11 commits, so every commit identifier cited in this report changed. See the [M09.2 report, section 24](M09_2_VALIDATION_REPORT.md#24-history-privacy-remediation-executed-owner-authorized-2026-12-06). **F10 is resolved.**

### M09.1-F11 to F14, F16, F17

- **F11:** the gitleaks `curl-auth-header` hit in `docs/milestones/M07_1_VALIDATION_REPORT.md:183` (`a1d571a`) is verified equal to the documented synthetic `local-mock-key`. Closed.
- **F12:** `/health` and `/version` are unauthenticated and expose liveness and the package version only. Accepted.
- **F13:** the local `.venv-local` interpreter links OpenSSL 3.5.9, which is affected (§15). **Owner action before future live use:** an interpreter linking OpenSSL 3.5.10 or later. The `local_server` floor (3.5.x, patch ≥ 9) is unchanged, per the owner. Validation stays offline-only.
- **F14:** "provider_verified" evidence is an operator assertion. The documentation never claims an unconditional zero-cost guarantee. Accepted.
- **F16:** a broad `except Exception: pytest.skip(...)` in `tests/integration/test_exact_cache_m07.py:772`. It did not skip here (0 skips). Open for a later milestone.
- **F17:** "not a prompt-injection defence" is now documented in SECURITY.md. Fixed.

### M09.1-F15: ledger identity, substitution and trusted-filesystem risk

The quota ledger carries no `application_id` and runs with the default `trusted_schema`. Risks, stated explicitly:
- **Substitution:**
  - A process able to replace the ledger file (or the path's directory) can swap in another ledger: an older copy (rollback of consumption), another installation's ledger, or an empty file.
  - The gateway accepts any well-formed v0–v5 file. Rollback restores quota headroom; an empty file starts from zero.
- **Foreign database:** pointing `ZEROCOST_QUOTA_DATABASE` at an unrelated version-0 SQLite file adds ledger tables to it (`CREATE … IF NOT EXISTS`).
- **Crafted file:** a ledger crafted with triggers or views runs them with default `trusted_schema`. This includes SQLite's FTS5/R-Tree code paths in the image's SQLite 3.46.1 (§16).
- **Current mitigations:**
  - owner-only file permissions and the trusted single-host model;
  - monotonic clock and version checks;
  - integrity check in the doctor.
  - None authenticates the file's identity or content.

**Disposition (owner, 2026-12-06):** a new identity mechanism needs a header or format change on existing ledgers. It is **deferred**, and no schema migration was introduced.

### M09.1-F19: report error corrected

- **Error:** the first pass described `h2`, `hpack` and `hyperframe` as an "unused, lock-only `httpx[http2]` extra".
- **Correction:** `litellm` requests `httpx[http2]`, so the three packages are runtime dependencies and are installed (locally and in the image). They were audited in both passes. Corrected in §14 and in DEPENDENCY_SECURITY_REVIEW.

## 4. Authentication and authorization

- **Bearer check:** constant-time `hmac.compare_digest`. An empty configured key refuses everything. Failures return a uniform 401.
- **Principal derivation:** derived only after verification (`main.py:211`).
- **`/metrics`** uses the same key.
- **Owner-attested path:** reachable only through `local_server`.
- **Result:** PASS (review plus existing tests).

## 5. Zero-cost enforcement

- **Guard checks:**
  - LIVE or RECORD mode, `live_inference_enabled`, no paid fallback;
  - bounded `max_tokens`;
  - owner-attested evidence at most 24 h and local only, provider-verified at most 30 days;
  - an official HTTPS evidence host;
  - registry free-only with exact zero prices.
- **Provider specifics:**
  - OpenRouter: BYOK disabled, upstream pinned, no provider fallback, zero `max_price`.
  - Groq: fixed endpoint and a single attempt.
  - Gemini: fixed hosts and a constrained model id.
- **Fallback:** only after a dispatched rate limit.
- **Docs:** no overstated zero-cost claim (F14).
- **Result:** PASS. Real billing state: NOT_VERIFIED (by design).

## 6. Network

| Control | State |
|---|---|
| Destinations | fixed official hosts; no user-controlled URL (no SSRF) |
| Proxy environment | ignored |
| Redirects | disabled |
| TLS verification | enforced |
| Transport retries | 0 |
| OpenRouter provider-side fallback | disabled |
| Non-streaming bodies | identity-only, ≤ 1 MiB (F03, F18) |
| Streaming | raw-byte, line, chunk and content bounds |

**Result:** PASS after F03 and F18.

## 7. Untrusted LLM and agent data

- **Prompt injection:** not a prompt-injection defence (documented, F17).
- **Gemini signatures:** never public, logged or persisted outside the bounded HMAC-bound in-memory store; at most 16,384 characters in streams.
- **Tools:** the gateway never executes them.
- **Result:** PASS.

## 8. Input validation and resource limits

- **Settings upper bounds:** request ≤ 1 MiB; at most 16 tools, each ≤ 16 KiB; schema ≤ 16 KiB, depth ≤ 16; output tokens ≤ 4096; timeout ≤ 120 s.
- **Upstream bodies:** bounded (F03, F18).
- **Result:** PASS.

## 9. Quota and accounting

- **Reservations:** bound reservation before every attempt, BEGIN IMMEDIATE, monotonic ledger clock.
- **Usage above the estimate:** committed as reported, so one in-flight request can overrun a limit. Later reservations see the higher consumption. The estimator is documented as approximate.
- **Failures:** errors after dispatch are accounted UNKNOWN with no fallback.
- **Schemas:** v1–v5 open; unsupported versions are refused before any change (F01).
- **Result:** PASS.

## 10. Unsupported-schema journal mode

See F01. Ledger: FIXED. Storage and audit: already correct. No migration.

## 11. Storage cryptography

- **Primitives (cryptography 51.0.1, bundled OpenSSL 4.1.1; no custom crypto):**
  - AES-256-GCM with a per-database HKDF-SHA256 key;
  - HMAC key binding, principals and fingerprints;
  - random 96-bit nonces;
  - a persistent 2³¹ counter.
- **Budget:** `size` bypass fixed (F02).
- **Documented limits:** backup, restore and copy counter limits; a file writer can lower the counter; trusted host; no secure erasure.
- **Result:** PASS with accepted limitations.

## 12. Audit subsystem

- **Documented:** not encrypted, not tamper-evident, archival guidance.
- **Store initialization:** identity and version checked before WAL.
- **Result:** PASS. No signature subsystem added.

## 13. Disclosure review (synthetic sentinels)

- **Existing canaries:** M07.2, M08.1, M08.2 and M08.4.
- **New:** the sentinel-body test (F03).
- **Request logs:** request id, matching alias, provider, duration and outcome code only (`service.py:332`).
- **Result:** PASS.

## 14. Python dependency audit

- **Tool:** `pip-audit` 2.10.1, in an isolated temporary venv in the session scratchpad.
- **Services:** PyPI JSON API and OSV (`api.osv.dev`).
- **Runs:** 2026-12-05T19:45:50Z (first pass) and **2026-12-06T05:51:02Z / 05:51:49Z** (corrected sets).
- **Lock:** `uv.lock` revision 3, 91 packages, all from `https://pypi.org/simple` except the project.
- **Corrected closures:** follow requested extras (`litellm` → `httpx[http2]`). All 90 registry packages fall into a set.

| Set (2026-12-06) | Packages | PyPI | OSV | Errors |
|---|---|---|---|---|
| runtime (closure of `[project.dependencies]`, extras followed) | 70 | 0 vulns | 0 vulns | none |
| dev group (beyond runtime) | 6 | 0 | 0 | none |
| examples group (beyond runtime) | 14 | 0 | 0 | none |
| installed `.venv-local` (`--path`, 89 distributions) | 89 | 0 (project itself skipped: not on PyPI) | 0 | none |

- **Coverage proof (actual package sets):**
  - **Image:** the image's application venv (69 distributions) equals the runtime closure, minus `colorama` (Windows marker) and `httpx2-jsfetch` (emscripten marker), plus the project itself. The versions are identical.
  - **Local:** the local environment equals the full lock minus the same two packages, also at identical versions.
- **Lock check:** `uv lock --check` (uv 0.9.26 in `python:3.12-slim`, on a copy of `pyproject.toml`, `uv.lock` and `README.md` only): PASS, 91 packages.
- **Transitive note:** `httpx2`, `httpcore2` and `truststore` come from openai, huggingface-hub and langsmith (`httpx2`: a Pydantic-maintained fork, BSD-3-Clause). The gateway's own adapters use `httpx`.
- **No upgrades.** These are point-in-time lookups.

## 15. Native components and advisory dispositions

| Component | Version | Authoritative advisory source | Disposition |
|---|---|---|---|
| Local Python `ssl` OpenSSL | 3.5.9 (`.venv-local`) | OpenSSL advisories 2026-11-10, -17, -24 ("OpenSSL 3.5 users should upgrade to OpenSSL 3.5.10"; all rated Low by OpenSSL) | **Affected.** CVE-2026-35190 (TLS 1.3 key-share OOB read) is reachable by a TLS peer before certificate verification (DoS). Owner action before future live use (F13). Offline validation is unaffected (no outbound TLS). |
| Docker Python `ssl` OpenSSL | Debian 3.5.10-1~deb13u1 (`OpenSSL 3.5.10 1 Dec 2026`) | same advisories; Debian package changelog via Trivy | **Fixed** (F04). No OpenSSL finding in the re-scan. |
| OpenSSL bundled in `cryptography` 51.0.1 | 4.1.1 (`1 Dec 2026`), local and image | same advisories ("OpenSSL 4.1 users should upgrade to OpenSSL 4.1.1") | **Fixed release.** Used for storage crypto only (AES-GCM, HKDF, HMAC). No `cryptography` advisory (pip-audit, OSV). |
| Python | 3.12.16, local and image | python.org release listing (3.12.16 is the newest 3.12 release on 2026-12-06); PSF advisory database (64 records 2025–2026) | **Latest 3.12 release.** Per-advisory applicability **NOT_VERIFIED**: PSF records express affected ranges as CPython commits, not versions, and were not resolved against the 3.12.16 tag. |
| SQLite, local | 3.54.1 | sqlite.org/cves.html (every 2026 core CVE fixed in 3.54.0); sqlite.org chronology (3.54.1 latest) | **Not affected** by the listed CVEs. |
| SQLite, image | Debian 3.46.1-7+deb13u2 | sqlite.org/cves.html; Debian security tracker (`<no-dsa>` Minor issue for the HIGH ones) | **Affected, unfixed in Debian.** Dispositions in §16. |

This is an advisory review only: no native code was audited.

## 16. Container

### Scan provenance

- **Scanner:** Trivy **0.77.0** (`aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`).
- **Database freshness:**
  - The first-pass cache (DB updated 2026-12-05 13:13:38 UTC) was still inside Trivy's `NextUpdate` window, so a plain refresh would not download. A forced download into an empty cache found a newer build.
  - **DB schema 2, UpdatedAt 2026-12-06 01:12:45 UTC, DownloadedAt 2026-12-06 05:47:45 UTC.**
  - Scan run 2026-12-06T05:48:13Z (report `CreatedAt` 05:48:20Z), **offline** (`--network none --offline-scan --skip-db-update`) on a `docker save` archive.
- **Filters:** none other than `--scanners vuln`. No severity filter and no ignore file.
- **Image:** `zerocost-gateway-audit:m09-1c`, ID `sha256:d2b10da80c1b398607c316aab523f6b08b383becdcf323ef0668b524a87379c3`, built 2026-12-06T05:46:26Z from the current working tree. Local only; not pushed.
- **Totals:**
  - OS (Debian 13.8): **47 HIGH, 62 MEDIUM, 72 LOW, 12 UNKNOWN, 0 CRITICAL**.
  - Python packages: **5 MEDIUM, 1 LOW, all in the base image's `pip` 25.0.1** (F07).
- **What "no fix available" means:** precisely, **no OS-package finding has a Debian fixed version**. The base image's `pip` findings *do* have upstream fixes (pip 25.3 / 26.1 / 26.1.2 / 26.2.0). pip is unused at runtime, and its removal is approved for M09.2.
- **This is not a claim of zero vulnerabilities.**

### Residual HIGH inventory (47 package findings = 11 advisories)

Common facts:
- **Severity source:** Trivy reports no Debian severity for these, so the HIGH rating comes from other vendors. Red Hat CVSS 7.0–8.8; NVD 7.5–7.8 where present.
- **Fixed version:** none in Debian.
- **Debian security tracker (trixie):** `<no-dsa>` Minor issue, except Perl `<postponed>`. No security update is planned.

Runtime facts established in the image (`--network none --read-only --cap-drop ALL --security-opt no-new-privileges`):
- The gateway process maps only `libssl`, `libcrypto`, `libsqlite3` and `libuuid` among the affected libraries.
- The ledger code path maps `libcrypto`, `libsqlite3` and `libuuid`.
- No gateway, adapter or quota code spawns a process (no `subprocess`, `os.system` or `exec` in `src/`). LiteLLM imports `subprocess` only in modules the gateway path does not call (review-level).
- Kernel (Docker Desktop): 5.15.49-linuxkit.
- `/etc/fstab`: `# UNCONFIGURED FSTAB FOR BASE SYSTEM`.
- SUID binaries: 11, including `mount`, `umount` and `su`. `no-new-privileges` is verified (`NoNewPrivs 1`), and capabilities are 0.

| Advisory | Packages (installed version) | Vulnerable functionality | Present / invoked / reachable in runtime | Disposition | Remaining uncertainty |
|---|---|---|---|---|---|
| CVE-2026-76642 (RH 7.8) | util-linux, mount, bsdutils, login, libmount1, libblkid1, libsmartcols1, liblastlog2-2, libuuid1 (2.41.5-0+deb13u1; login 1:4.16.0-2+really2.41.5-0+deb13u1) | SUID `mount` post-mount hooks (`X-mount.idmap`/`X-mount.owner`) after a failed helper | `mount` present (SUID); never invoked; needs fstab entries (none) and privilege gain (blocked by no-new-privileges, no CAP_SYS_ADMIN). `libuuid1` is mapped but does not contain mount code | **Unfixed; mitigated** (no-new-privileges, no capabilities, empty fstab) | Deployments without the compose flags lose the mitigation |
| CVE-2026-78408 (RH 7.9) | same 9 packages | `nsenter --join-cgroup` fd leak, needs a privileged operator to run nsenter | `nsenter` present; never invoked by the gateway; no privileged operator inside the container | **Unfixed; not applicable to the gateway runtime** | An operator running privileged `nsenter` against the container on the host is outside the image |
| CVE-2026-78409 (RH 7.0) | same 9 packages | `X-mount.subdir` detached-tree path on Linux ≥ 6.15 with an fstab-authorized entry | Kernel 5.15 here; no fstab entry; mount never invoked | **Unfixed; not applicable** (kernel, fstab) and mitigated | Hosts with kernel ≥ 6.15 rely on the fstab/no-new-privileges argument only |
| CVE-2026-78410 (RH 7.8) | same 9 packages | SUID `mount` restricted bind mounts with an fstab entry | no fstab entry; mount never invoked; SUID neutralized | **Unfixed; mitigated** | as CVE-2026-76642 |
| CVE-2026-54369 (RH 7.1) | libacl1 2.3.2-2+b1 | pathname-based libacl calls by a privileged caller | libacl not mapped by the gateway; no `setfacl`/`getfacl`; coreutils may link it but is never run by the gateway | **Unfixed; demonstrably unreachable from the gateway process** (not loaded) | none material |
| CVE-2025-69720 (NVD 7.8) | libncursesw6, libtinfo6, ncurses-base, ncurses-bin (6.5+20250216-2) | stack overflow in the `infocmp` CLI | `infocmp` present, never executed; `_curses`/`readline` link ncurses but are not imported (not mapped) | **Unfixed; demonstrably unreachable** | none material |
| CVE-2026-119373 (RH 7.0) | libsqlite3-0 3.46.1-7+deb13u2 | FTS5 `detail=none` prefix MATCH | SQLite loaded and built with `ENABLE_FTS5`; the gateway issues only static SQL with no FTS5, MATCH or virtual tables; needs attacker-controlled SQL or a crafted database (owner-only files) | **Unfixed; not reachable under the trust model** | A crafted ledger file (write access to owner-only files, F15) is out of the trust model and was not tested |
| CVE-2026-119374 (RH 7.8) | libsqlite3-0 | crafted FTS5 index deleted with secure-delete | same; no FTS5; `secure_delete` never set | **Unfixed; not reachable under the trust model** | as above |
| CVE-2026-119379 (RH 7.8) | libsqlite3-0 | session-extension `sqlite3changeset_apply()` | built with `ENABLE_SESSION`, but CPython's `sqlite3` exposes no session API (verified: no changeset or session attribute) and the gateway loads no extension | **Unfixed; demonstrably unreachable** (no API path) | none material |
| CVE-2026-16742 (RH 8.8) | libsystemd0, libudev1 (257.13-1~deb13u1) | `systemd-homed` daemon | `systemd-homed` and `homectl` absent; libraries not mapped | **Unfixed; not applicable** (component absent) | none material |
| CVE-2026-9538 (NVD 7.5) | perl-base 5.40.1-6+deb13u1 | `Archive::Tar` memory exhaustion | `Archive/Tar.pm` absent from the image; perl never invoked by the gateway | **Unfixed; not applicable** (module absent) | none material |

- **Other severities:**
  - The 62 MEDIUM and 72 LOW OS findings cover the same and other base packages: glibc, gcc runtime, PAM, tar, bzip2, systemd, util-linux, SQLite (for example CVE-2026-119375, a crafted WAL file; CVE-2026-119371/-119376, crafted SQL).
  - They were triaged at package level, not individually. The SQLite MEDIUM items need a crafted database, WAL file or SQL, so the same trust-model argument applies.
  - **Their individual reachability is NOT_VERIFIED.**
- **Re-assessment:** re-scan at each release, and rebuild when Debian publishes fixes (M09.2 rescan approved).

## 17. Git history secret audit

- **Scope:** every ref in the repository.
  - 5 branches and 10 commits (`git rev-list --all`);
  - the 3 `refs/codex/...` tree refs;
  - no tags, stashes or remotes;
  - no deleted files in history.
- **Ignored-file check:** no path in history or the checkpoint trees matches `.gitignore`.
- **Isolation:** the scanner saw only a bare clone and `git archive` extracts, under `--network none`.
- **Tool:** gitleaks **v8.30.1** (`ghcr.io/gitleaks/gitleaks@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f`), `--redact`, 2026-12-05T19:53:14Z.
  - History: 1 synthetic finding (F11).
  - Trees: 0 findings.
- **Manual checks:** a provider, storage and private-key pattern sweep of every commit found 0 matches. Commit messages are clean.
- **Genuine secrets found: none.** No history rewrite, no ref deletion.

## 18. Licences and redistribution

- **Project:** Apache-2.0, with `LICENSE` and `NOTICE` shipped in the image. Unchanged.
- **Method:** the dependency classifications below were checked against installed distribution metadata **and** the licence files shipped in each `dist-info` (2026-12-06).

| Package (version, set) | Declared metadata | Licence file(s) | Confirmed |
|---|---|---|---|
| certifi 2026.11.20 (runtime, in image) | `License: MPL-2.0`; classifier MPL 2.0 | `licenses/LICENSE`: CA bundle extracted from Mozilla's `certdata.txt`, "subject to the terms of the Mozilla Public License, v. 2.0" | **MPL-2.0** |
| tqdm 4.70.1 (runtime, in image) | `License: MPL-2.0 AND MIT` | `licenses/LICENCE`: all files MPL-2.0 (© Casper da Costa-Luis) with MIT exceptions for `tqdm/_tqdm.py` (and README), MIT text included | **MPL-2.0 AND MIT** |
| orjson 3.13.0 (**examples group only, not in the image**) | `License-Expression: MPL-2.0 AND (Apache-2.0 OR MIT)` | `LICENSE-APACHE`, `LICENSE-MIT`, `LICENSE-MPL-2.0` | **MPL-2.0 AND (Apache-2.0 OR MIT)** |
| regex 2026.11.30 (runtime) | `Apache-2.0 AND CNRI-Python` | `licenses/LICENSE.txt` (derived from CPython's `re`) | **Apache-2.0 AND CNRI-Python** |
| tokenizers 0.23.3 (runtime) | classifier Apache Software License | **no licence file in `dist-info`** | Apache-2.0 (metadata only) |

- **Rest of the image venv (69 distributions):** MIT, BSD, Apache-2.0, ISC, PSF, MIT-0 or dual-licensed combinations of these, from metadata (first pass).
- **NOTICE files** are shipped by `boto3`, `botocore`, `s3transfer`, `requests`, `propcache` and `yarl` (plus the project).

Redistribution obligations (engineering summary, not legal advice):
- **Source repository:** it vendors no third-party code, so only the project's own Apache-2.0 `LICENSE` and `NOTICE` apply.
- **Container image** (a redistribution of all included software):
  - **Apache-2.0 components:** keep their licence text and any `NOTICE` content. The image keeps every `dist-info` licence and NOTICE file. `tokenizers` ships none, so its Apache-2.0 text must be added to the release notices.
  - **MPL-2.0 (certifi, tqdm):** unmodified files may be redistributed under a larger work. Keep the MPL notice and say where the source form is available (PyPI sdists). Any modification of MPL files would require publishing those files.
  - **MIT and BSD:** keep the copyright and licence notices.
  - **Debian packages:** under their own licences, including GPL/LGPL (for example glibc, util-linux, bash). The copyright files under `/usr/share/doc/*/copyright` must stay in the image. Corresponding source must be offered or obtainable per the GPL when the image is distributed.
  - The notice bundle is **approved for M09.2**.
- **No licence was changed.** This is not legal certification.

## 19. Test infrastructure

- **`host_clock_steps_isolated`:** patches only the default ledger clock in-process. Rollback tests inject clocks, and child processes use the real clock. No false-positive path found.
- **Network:** blocked for `connect`, `connect_ex`, `create_connection` and `getaddrinfo`.
- **Mocks:** adapters are exercised through `httpx.MockTransport`. No test mocks the guard, `verify_bearer` or `enforce_registry`.
- **Skips:** 0 in this environment; F16 noted.
- **Mutation checks:**
  - F01: 3 failing tests;
  - F02: 1;
  - F03 bound disabled: 8 (first pass);
  - F18 encoding refusal removed: 19;
  - code restored after each.
- **Not certification:** the tests are the project's own regression evidence, not an external security certification.

## 20. Known-risk register

| Risk | Source | Status after M09.1 |
|---|---|---|
| Zero cost cannot be guaranteed; evidence is an operator assertion | M01–M05 | accepted, documented (F14) |
| Shared gateway key = one principal | M06-V | accepted |
| Gemini continuation in-memory, single process | M06 | accepted |
| Real-provider RECORD and CACHE not validated | M07 | NOT_VERIFIED, deferred (owner) |
| Size metadata budget distortion | M07.2 | **fixed (F02)** |
| Counter reset or fork by backup, restore or copy; counter lowerable by a file writer | M07.2 | accepted, documented |
| Filesystem races, trusted host, no secure erasure | M07.2 | accepted |
| pip-audit, container re-scan, bundled-OpenSSL review outstanding | M07.2 / ROADMAP | **done (§14–§16)** |
| Audit not encrypted, not tamper-evident; markers consume capacity | M08.2 | accepted |
| Disk failure and power loss NOT_VERIFIED; clock rollback refusals; best-effort metrics; manual slot recovery | M08 | accepted (owner, 2026-12-05) |
| Future-schema header rewrite | M08.4 observation | **fixed (F01)** |
| Unbounded or compressed non-streaming bodies | M09.1 | **fixed (F03, F18)**; live encoding behaviour NOT_VERIFIED |
| System OpenSSL advisories | M09.1 | **fixed in image (F04)**; local interpreter pending owner (F13) |
| 47 unfixed Debian HIGH advisories | M09.1 | per-advisory dispositions (§16); none reachable from the gateway runtime; mitigation depends on the compose flags |
| Unfixed Debian MEDIUM/LOW advisories | M09.1 | package-level triage only; individual reachability NOT_VERIFIED |
| CPython 3.12.16 advisories | M09.1 | latest 3.12 release; per-advisory applicability NOT_VERIFIED |
| Tag-pinned bases, unused system pip, licence notice bundle | M09.1 | approved for M09.2 (F06, F07, §18) |
| `refs/codex` tree refs | M09.1 | kept; never push with `--mirror` or `--all` (F09) |
| Author e-mail in commits | M09.1 | resolved by the 2026-12-06 privacy rewrite (F10) |
| Ledger identity, substitution and crafted files | M09.1 | deferred, documented (F15) |
| Broad skip in one cache test | M09.1 | open (F16) |

**No applicable unresolved HIGH or CRITICAL finding is silently accepted.** The 47 HIGH scanner findings each have an explicit disposition, and none is applicable to, or reachable from, the gateway runtime as deployed with compose.

## 21. Corrections policy applied

- **Applied:** F01, F02, F03, F18, F04 and F05 as narrow corrections, plus documentation (F17, F19).
- **Not applied, per owner decisions:** F06, F07, F09, F10, F13 and F15.
- **No** schema migration, crypto format change, authentication change, history rewrite, ref or image deletion, or dependency replacement.

## 22. Recommendation: CONDITIONAL GO

No unresolved applicable CRITICAL or HIGH finding. Every requested scanner ran with a fresh database.

Conditions:
1. The owner reviews the M09.1 diff and the dispositions in §3 and §16.
2. Author e-mail exposure (F10) was accepted by the owner on 2026-12-06 (M09.2), then resolved the same day by the owner-authorized privacy rewrite. Publication never uses `--mirror` or `--all` (F09).
3. The local interpreter links OpenSSL 3.5.10 or later before any future live use (F13). Until then, validation stays offline-only.
4. M09.2 performs the approved packaging work (digest pinning, pip removal, licence notices including `tokenizers` and Debian) and rescans the release image.
5. Live behaviour of the identity-only non-streaming bound stays NOT_VERIFIED until an owner-operated live check.

## 23. Files changed (uncommitted)

**Source:**
- `src/zerocost_gateway/providers/bounded.py` (new)
- `providers/http_adapter.py`, `providers/gemini_native.py`, `providers/litellm_adapter.py`
- `domain/errors.py` (reasons `response_too_large`, `unsupported_content_encoding`)
- `quotas/repository.py` (F01)
- `storage/repository.py` (F02)

**Tests:**
- `tests/integration/test_security_audit_m09.py` (new, 58 tests)

**Container:**
- `Dockerfile` (OpenSSL pin)
- `compose.yaml` (hardening)

**Documentation:**
- `docs/SECURITY.md`, `docs/ARCHITECTURE.md`, `docs/DEPENDENCY_SECURITY_REVIEW.md`, `docs/ROADMAP.md`, `CLAUDE.md`
- this report

No README marketing changes.

## 24. Verification (final run 2026-12-06, this machine)

All local checks ran from `set -eu` scripts.

| Check | Command | Result |
|---|---|---|
| Full suite | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: **1156 passed** in 40.44 s (1098 + 58) |
| Full suite, umask 0077 | `sh -c 'umask 077 && env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider'` | **PASS**: 1156 passed in 40.59 s |
| M09.1 security tests | `… pytest -q tests/integration/test_security_audit_m09.py` | **PASS**: 58 passed |
| Ruff | `ruff check .` and `ruff format --check .` | **PASS** |
| `uv lock --check` | uv 0.9.26 in `python:3.12-slim` (uv is not on PATH here) | **PASS** (2026-12-05; lock unchanged since) |
| Compose | `docker compose config --quiet` | **PASS** |
| Docker | `sh scripts/validate_docker.sh` (current tree) | **PASS**: 15/15 (2026-12-06) |
| Examples | the six offline examples | **PASS**: 6/6 (rerun 2026-12-06 after F18) |
| Whitespace | `git diff --check` | **PASS** |
| Credential and private-artifact scan | pattern scan of changed and new files; `git check-ignore` | **PASS** |
| Dependency audit | §14 (2026-12-06) | **PASS**: 0 known vulnerabilities |
| Container audit | §16 (fresh DB 2026-12-06 01:12 UTC) | 0 CRITICAL; 47 HIGH unfixed upstream with explicit dispositions; pip fixable (M09.2) |
| History audit | §17 | **PASS**: no genuine secret |
| Mutation checks | §19 | **detected** |

Temporary artifacts (scanner caches, image archives, bare clone, pip-audit venv) are in the session scratchpad only. The local audit images `zerocost-gateway-audit:m09-1`, `m09-1b` and `m09-1c` and `zc-m091-audit-gateway` were kept (no image deletion).

## 25. Owner-operated offline commands

Run from the repository root; all are offline and synthetic.

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q
sh -c 'umask 077 && env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q'
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_security_audit_m09.py
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check . && env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
for ex in reliability_offline doctor_offline audit_offline metrics_offline exact_cache_offline record_replay_offline; do env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/$ex.py || break; done
docker compose config --quiet && sh scripts/validate_docker.sh
git diff --check && git status --short
```

## 26. Targeted review (owner request, 2026-12-06)

1. **Residual HIGH inventory:** §16. There are 11 advisories across 47 package findings, each with severity source, fix status, functionality, runtime presence, disposition and uncertainty.
2. **Trivy freshness:** the stale-window issue was found and fixed with a forced download (DB 2026-12-06 01:12:45 UTC), and the scan was repeated on the current tree. Counts are unchanged.
3. **Bounded responses:** the F18 gap (decompression) was found and fixed; the verification matrix is in §3 F03/F18. 38 tests were added (20 → 58 in the M09.1 file).
4. **Native dispositions:** §15.
5. **Licences:** §18. Corrections from the first pass:
   - `orjson` is examples-only and not in the image;
   - `tokenizers` has no licence file;
   - the `h2` extras are runtime dependencies (F19).
6. **Owner decisions** recorded in F06, F07, F09, F10, F13 and F15.
7. **Risk register:** §20, with every finding F01–F19 dispositioned in §3.

## 27. Owner validation (2026-12-06)

The owner validated M09.1 as **CONDITIONAL GO** for release-candidate preparation. This is not authorization to publish.

**Owner-operated macOS verification:**

| Check | Result |
|---|---|
| Full offline suite | 1156 passed in 41.27 s |
| Dedicated security audit suite (`tests/integration/test_security_audit_m09.py`) | 58 passed in 3.33 s |

**Previously verified:**
- Docker offline validation 15/15;
- the six offline examples;
- Python dependency audits;
- the Git history secret audit;
- the container vulnerability review;
- F01–F19 dispositions, including the F18 compressed-response correction and the F19 inventory correction.

**Accepted limitations and outstanding conditions (preserved):**
- **Container findings:**
  - All residual container findings documented in §16 remain.
  - Individual MEDIUM and LOW reachability remains NOT_VERIFIED.
  - Kernel-dependent dispositions (for example CVE-2026-78409) apply to the tested host (Linux 5.15), not to every possible host.
  - SQLite extension risks (FTS5, R-Tree, session) are accepted under the trusted-host deployment model.
- **Runtime and provider evidence:**
  - The local OpenSSL 3.5.9 must be remediated before any future live use (F13).
  - CPython advisory applicability remains NOT_VERIFIED.
  - Real-provider `Accept-Encoding: identity` behaviour remains NOT_VERIFIED.
  - The 1 MiB response limit is a memory bound independent of the output-token budget.
- **Deferred and existing risks:**
  - The ledger identity mechanism is deferred (F15).
  - All M06–M08 residual risks remain.
- **Owner-accepted (2026-12-06, during M09.2):** author e-mail exposure (F10); no history rewrite. **Superseded the same day:** resolved by the owner-authorized privacy rewrite (M09.2 report section 24).
- **Git constraints:** no history rewrite, no ref deletion, no audit image deletion.

**Consolidation commit:** owner-authorized, local, on `m09-release-audit`, parent `4a0ad9c`. Its hash is recorded in the M09.2 report, because a commit cannot contain its own hash.
