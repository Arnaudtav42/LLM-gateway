# Handover — Codex to Claude Code

Date: 2026-12-03. Scope: repository state recovery only. No functional code was changed, no milestone was started, no live inference was performed and no credential file was opened.

## 1. Executive summary

The repository contains a complete offline implementation through **M06, including M06.1** (Gemini native non-streaming tool continuation). M06 is **READY_FOR_REVIEW**. No milestone (M00–M06) is recorded as owner **VALIDATED**. The current offline baseline reproduces the last Codex report exactly: **315 passed**, Ruff lint and format clean, Compose configuration valid. The Docker image was **not rebuilt** this session because the Docker daemon was not running. Recommended next step: owner review/validation of M00–M06, optionally preceded by owner-operated live smoke tests. M07 must not start before that.

## 2. Repository state

- Branch `main`, **no commits**. All 16 top-level project entries are untracked; no remote is configured.
- `git add --dry-run .` lists 101 files (source, tests, docs, examples, config examples, build/CI files). `.env.local`, `.env.owner-local`, `.venv`, `.venv-local`, `.runtime` and `config/*.local.yaml` are correctly Git-ignored. A filename-only scan of those 101 files for common Groq/Gemini/OpenRouter/OpenAI key and private-key patterns found no matches (limited pattern scan, not a guarantee).
- No owner-local registry (`config/*.local.yaml`) exists, so no Gemini/OpenRouter target is configured locally.
- `uv` is not on PATH. `.venv-local` uses Python 3.12.16 / OpenSSL 3.5.9 (reviewed runtime); `.venv` uses Python 3.12.2 / OpenSSL 3.2.1 (older, not recommended for live use).
- `/private/tmp/m061-docker-validation.sh` (cited by the M06 report) **no longer exists**.

## 3. Existing architecture

Modular monolith in `src/zerocost_gateway/` (~5,000 lines):

| Area | Modules |
| --- | --- |
| API / composition | `main.py` (FastAPI, Bearer auth → HMAC client identity), `local_server.py` (loopback owner-attested launcher), `settings.py`, `cli.py` |
| Orchestration | `core/service.py` (`CompletionService`: physical/virtual paths, bound execution, reconciliation), `core/streams.py` (SSE bridge) |
| Domain | `domain/contracts.py`, `domain/errors.py` |
| Registry | `config/registry.py` (providers, accounts, projects, credentials, models with upstream/gateway capabilities, scopes, targets, evidence, virtual models, routing profiles) |
| Security | `security/guard.py` (fail-closed evaluator), `security/dispatch.py` (bound dispatch, capability enforcement), `security/credentials.py` |
| Quotas | `quotas/` (SQLite WAL repository schema v3, manager, windows, estimator, scope resolver) |
| Routing | `routing/planner.py`, `routing/scoring.py` (balanced, latency, quality, quota_preserving) |
| Providers | `litellm_adapter.py` (Groq non-streaming), `http_adapter.py` (Gemini OpenAI-compatible, OpenRouter), `streaming.py` (direct HTTPX SSE for all three), `gemini_native.py` + `gemini_continuation.py` (M06.1), `fake.py` (test injection only) |

The conceptual pipeline in the handover matches the code: the router proposes, `security/dispatch.py` and the guard authorize, the quota manager reserves, and adapters only execute.

## 4. Recovered milestone status

| Milestone | Recorded status | Tests at report | Owner VALIDATED |
| --- | --- | --- | --- |
| M00 Bootstrap | READY_FOR_REVIEW | 5 | No |
| M01 Core gateway (+ M01-V.1) | READY_FOR_REVIEW | 61 / 95 | No |
| M02 Registry & credentials | READY_FOR_REVIEW | 147 | No |
| M03 Quotas | READY_FOR_REVIEW | 172 | No |
| M04 Routing & fallback | READY_FOR_REVIEW | 204 | No |
| M05 Security enforcement | READY_FOR_REVIEW | 245 | No |
| M06 Agent compatibility (+ M06.1) | READY_FOR_REVIEW | 284 → 315 | No |
| M07–M09 | TODO | — | — |

The handover's "M00–M05 externally reviewed and acceptable" is not recorded anywhere in the repository; formal validation remains an owner action. The Apache 2.0 license is still a proposal pending owner confirmation.

## 5. Latest implemented features

M06: function tools and tool histories, model-specific capability assertions (upstream and gateway), capability-aware routing, physical-alias pinning for tool histories, `json_object` and bounded `json_schema` output (Groq/OpenRouter), OpenAI-compatible SSE with interleaved tool-call fragments (Groq/OpenRouter), Gemini text streaming, cancellation/UNKNOWN accounting, OpenAI SDK and LangChain examples. M06.1: Gemini native `generateContent` continuation with a bounded process-local store.

## 6. M06 / M06.1 status

**M06.1 is implemented and offline verified.** Evidence from code inspection and tests:

- `ContinuationStore`: 128 entries, 64 KiB per entry, 600 s TTL, `threading.Lock`, HMAC index over (gateway principal, target id + target fingerprint, canonical conversation prefix, canonical assistant message), integrity tag per entry, in-flight capacity slots, process-random key (state lost on restart by design).
- `GeminiNativeProvider`: replays stored native parts unchanged, maps tool results back to native call order and IDs, rejects the known signature-bypass placeholders, enforces `required` signature policy, reserves the `gmc_` call-ID prefix, rechecks stored metadata before and after the quota dispatch transition; the prepared native body is fingerprinted and counted in quota demand.
- Slot release is in a `finally` block in `core/service.py`; `client_identity=None` (programmatic use) fails closed.
- Focused run: `tests/integration/test_gemini_continuation.py` + `tests/unit/test_gemini_continuation_store.py`: **31 passed**. These include the actual OpenAI SDK and LangChain two-turn Gemini workflows (ASGI + mocked HTTPS), virtual-to-physical pinning and no virtual fallback on missing signatures.

Remaining, documented limitations (not defects): Gemini tool-call streaming and named/required tool choice are disabled; continuation needs a single process or sticky routing; one Bearer key equals one principal; **live behavior is NOT VERIFIED**.

## 7. Provider integration status

| Provider | Implementation | Offline | Live |
| --- | --- | --- | --- |
| Groq | LiteLLM 1.111.1 (non-streaming), direct HTTPX (streaming) | PASS | M01 text: owner-reported; M02–M06 paths NOT VERIFIED |
| Gemini Developer API | Direct HTTPX (OpenAI-compatible endpoint); native `generateContent` when a signature policy is set | PASS | NOT VERIFIED |
| OpenRouter | Direct HTTPX, single upstream, no fallback, zero price ceilings | PASS | NOT VERIFIED |

## 8. Live verification evidence

Only one item exists: the owner **reported** on 2026-12-01 that the M01 localhost Groq smoke returned HTTP 200 and later appeared in the Groq usage dashboard (`M01_VALIDATION_REPORT.md`). It was not independently observed. The M01 owner attestation expired 2026-12-02 03:35:21 UTC. Having credentials for Gemini and OpenRouter establishes nothing about eligibility or compatibility. The exact owner-operated procedure for each provider is in [M06_REPORT.md §29](M06_REPORT.md#29-exact-owner-operated-live-smoke-instructions); it requires the owner to first create a private `config/gateway.local.yaml` with fresh, target-specific evidence.

## 9. Current test baseline

`env -i PATH=/usr/bin:/bin HOME=$HOME .venv-local/bin/pytest -q -p no:cacheprovider` → **315 passed in 6.05 s**, 0 skipped (LangChain tests ran). This matches the M06 recovery report. The test count measures neither coverage nor correctness.

## 10. Lint and formatting

`ruff check --no-cache .` → **All checks passed**. `ruff format --check --no-cache .` → **87 files already formatted**.

## 11. Docker validation

- `docker compose config --quiet` → **PASS**.
- Image build and container checks → **NOT VERIFIED this session** (Docker daemon not running).
- Prior evidence (M03–M06 reports: non-root UID 10001, persisted SQLite volume across two `--network none` containers, health/version, 401 on protected endpoints, LangChain absent from the image) was produced with a temporary script that no longer exists. It is **not reproducible from project-owned files**. It remains acceptable as historical evidence for M06 review, but M09 needs a project-owned, reviewable Docker validation script.

## 12. Security invariants reviewed

Confirmed by code reading for the M06.1 path and by the existing suite: fail-closed capability and evidence checks before dispatch; one bound reservation per attempt; no fallback on virtual tool histories; signatures never fabricated or altered; fixed HTTPS endpoints, `trust_env=False`, no redirects, `retries=0`; credentials resolved late and sent only in headers; no metadata in public responses. The CI workflow runs no live inference. This was a targeted reading, not a full security audit (M09).

## 13. Known technical debt

1. No baseline Git commit; work is unprotected by version control.
2. Docker validation not reproducible from project-owned scripts (see §11).
3. Hosted GitHub Actions CI has never run (no commits or remote).
4. `uv` absent from PATH; local workflow depends on `.venv-local`. The older `.venv` (OpenSSL 3.2.1) still exists.
5. M06.1 modules (`gemini_native.py`, `gemini_continuation.py`) are largely untyped, unlike the "typed Python 3.12" convention.
6. `docs/TESTING.md` recommends `uv run --all-groups`; CI uses `uv run --locked pytest` after `uv sync --all-groups` (works because `uv run` syncs inexactly, but the commands differ). LangChain tests use `importorskip` and would silently skip if the `examples` group were missing.
7. Residual LiteLLM supply-chain and Debian base-image risk (documented in `DEPENDENCY_SECURITY_REVIEW.md`).

## 14. Incomplete implementation

None within M06 scope. Explicitly unsupported for v0.1.0 per M06 docs: Gemini tool streaming, Gemini named/required tool choice, Gemini JSON output, `parallel_tool_calls`, strict function schemas, structured output combined with tools or streaming, multimodal input. M07 (cache/record/replay/mock), M08 and M09 are not started.

## 15. Documentation discrepancies

Corrected in this handover (status text only):

- `README.md`: intro omitted M06; line on Gemini tool continuation said it fails closed unconditionally; section heading said "M06, in progress".
- `docs/SECURITY.md` intro: still described M01 state ("No real provider call has been verified").
- `docs/REQUIREMENTS.md` intro: "later requirements are design targets. Live Groq execution is not verified."
- `docs/TESTING.md` M01 paragraph: "No live smoke test has been run" without historical qualification.

Not changed (noted only):

- `docs/M06_REPORT.md` §24 and §26 cite the deleted `/private/tmp` script.
- The handover's statement that M00–M05 were "externally reviewed and acceptable" has no repository record.

## 16. CLAUDE.md changes

Created a concise root `CLAUDE.md` (none existed). It defers to `AGENTS.md`, lists the start-of-session reading and inspection steps, architecture and security pointers, the credential, live-inference and Git prohibitions, the offline check commands for this machine, and the reporting conventions. `AGENTS.md` is unchanged.

## 17. Commands actually executed

- `pwd`, `git status --short`, `git log --oneline -5` (no commits), `git remote -v` (none), `git add --dry-run .` (no index change), `find`/`wc`/`grep`/`sed`/`cat` on project files (private `.env.*` excluded).
- `.venv-local/bin/python --version` and the OpenSSL version, the same for `.venv`, `which uv` (absent), `docker --version`, `docker compose version`, `docker info` (daemon unreachable).
- `env -i PATH=/usr/bin:/bin HOME=$HOME .venv-local/bin/pytest -q -p no:cacheprovider` → 315 passed.
- `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_gemini_continuation.py tests/unit/test_gemini_continuation_store.py` → 31 passed.
- `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check --no-cache .` → pass; `... ruff format --check --no-cache .` → 87 formatted.
- `docker compose config --quiet` → pass.
- Filename-only `grep -l` key-pattern scan over the dry-run file list → no matches.

## 18. Recommended next milestone

Owner review of **M06** (and the pending M00–M05 validations). **M07 — Cache, Record, Replay & Mock** follows only after the owner validates M06.

## 19. Proposed next implementation scope

Before or alongside M07, and only if the owner authorizes it:

1. Owner-authorized **baseline commit** of the current tree (the dry-run list above), so that later diffs are reviewable.
2. Optional owner-operated live smoke tests per provider (M06 report §29). The most valuable is Gemini two-turn continuation with real thought signatures, because that behavior cannot be proven offline.
3. A small project-owned Docker validation script (`scripts/`), replacing the deleted temporary script; run when the daemon is available.

Then M07 per the owner's forthcoming prompt.

## 20. Remaining blockers

- Owner validation decisions for M00–M06 and the license.
- Docker daemon unavailable this session (image build NOT VERIFIED).
- Live verification of Gemini/OpenRouter/agent paths requires owner-created local registry evidence and owner execution.
