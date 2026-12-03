# M06-V — Operational Validation & Baseline Preparation

Date: 2026-12-03. Scope: record review status, prepare the first Git commit, prepare license review, add reproducible Docker validation, harden Gemini continuation regression coverage, and prepare owner-operated live validation. **No live inference was performed, no credential or private file was read, nothing was staged, committed or pushed, and M07 was not started.**

## 1. Recorded review status

M00–M06 (including M06.1) received an **external report-based technical review** and are **acceptable within their offline implementation scope**. This is recorded in [ROADMAP.md](../ROADMAP.md) under each milestone. Every status remains **READY_FOR_REVIEW**: none is owner VALIDATED, and offline verification is not live validation.

## 2. Baseline and final test results

| Check | Command (from repository root) | Result |
| --- | --- | --- |
| Full offline suite | `env -i PATH=/usr/bin:/bin HOME=$HOME .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: 319 passed, 0 skipped (baseline 315 plus 4 new tests) |
| Focused continuation, run 3 times | `... pytest -q tests/integration/test_gemini_continuation.py tests/unit/test_gemini_continuation_store.py` | **PASS**: 33 passed on each of 3 runs |
| Ruff lint | `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check --no-cache .` | **PASS** |
| Ruff format | `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check --no-cache .` | **PASS**: 91 files already formatted |
| Compose | `docker compose config --quiet` | **PASS** |
| Docker image and runtime | `sh scripts/validate_docker.sh` | **PASS** (section 6) |
| Hosted CI | — | **NOT VERIFIED** (no commit or remote) |

New tests: `test_clients_sharing_one_gateway_key_cannot_cross_continuations` and `test_concurrent_lookups_preserve_principal_and_prefix_isolation` (section 7); `test_live_validation_template_loads_and_fails_closed` and `test_completed_live_template_and_routing_snippet_behave_as_documented` (section 9). No existing assertion was changed.

## 3. Git readiness

| Item | Result | Evidence |
| --- | --- | --- |
| Intended files present | PASS | `git add --dry-run .` lists 107 files: `src` 32, `tests` 20, `docs` 31, `config` 6, `examples` 4, `scripts` 2, `.github` 1, plus 11 root files (`.dockerignore`, `.env.example`, `.gitignore`, `AGENTS.md`, `CLAUDE.md`, `Dockerfile`, `LICENSE`, `README.md`, `compose.yaml`, `pyproject.toml`, `uv.lock`) |
| Private configuration ignored | PASS | `git check-ignore`: `config/*.local.yaml`, `secrets/` |
| Environment files ignored | PASS | `.env.local`, `.env.owner-local` ignored by `.env.*`; only `.env.example` included |
| Virtual environments and runtime ignored | PASS | `.venv/`, `.venv-local/`, `.runtime/` |
| SQLite and runtime data excluded | **PASS after fix** | `data/`, `*.sqlite3`, `*.db-*`, `.quota-locks/` were already ignored. **Gap fixed:** WAL/SHM sidecars (`*.sqlite3-wal`, `*.sqlite3-shm`) and `*.init.lock` were not ignored when `ZEROCOST_QUOTA_DATABASE` points outside `data/`. Added `*.sqlite-*`, `*.sqlite3-*` and `*.init.lock` to `.gitignore`. No such file exists today |
| Build artifacts and caches | PASS | `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `build/`, `dist/`, coverage files; no candidate matches a disallowed name or extension |
| Provider credentials | PASS (bounded scan) | 0 credential matches; see below |
| Continuation data | PASS | The continuation store is process memory only and is never written to disk. Test signatures are synthetic literals; no recorded provider data exists |

**Secret scan.** A Python regex scan of all 107 candidate files (ignored files were not opened) looked for: Groq, Google, OpenRouter and OpenAI-style keys; AWS key IDs; GitHub and Slack tokens; private-key blocks; JWTs; long Bearer literals; quoted secret assignments; base64 blobs of 120 or more characters; and email addresses. Result at M06-V time: **1 match, benign**: the email pattern matched a public no-reply commit-attribution address in the commands of this section, since removed. There were no credential, token or key matches. Only file, line and pattern name were printed. *Limitations:* pattern-based only; it cannot detect secrets in unknown formats, split strings or encodings, and it covered the working tree only, since there is no history.

**Personal identifier (owner decision).** The owner's absolute macOS home path, which contains a personal username, appears once in each of `docs/M02_CONFIGURATION.md`, `docs/milestones/M01_VALIDATION_REPORT.md` and `docs/milestones/M06_REPORT.md`. It is harmless in a private repository. Replace it with a placeholder before any public push if the username should not be published. Commit author metadata (`git config user.name`/`user.email`) will be public too.

**Recommended commands (do not run without explicit authorization):**

```sh
cd /path/to/zero-cost-llm-gateway
git status --short --ignored          # confirm .env.local, .env.owner-local, .venv*, .runtime are "!!"
git add --dry-run . | wc -l           # expect 107
git add .                             # .gitignore excludes private and runtime files
git diff --cached --name-only | grep -E '(^|/)\.env\.(local|owner-local)$|\.sqlite|(^|/)data/' \
  && echo 'STOP: private file staged' || echo 'staging check OK'
git commit -m "feat: establish ZeroCost LLM Gateway baseline through M06"
```

No push command is given: no remote is configured, and publishing is a separate decision.

## 4. License status

**Status: ADOPTED (owner decision, 2026-12-03): Apache License 2.0, copyright holder Arnaudtav42** (recorded in `NOTICE`; `LICENSE` kept verbatim). The review below is the pre-decision record.

**Pre-decision status: PROPOSED, NOT FINALIZED.** `LICENSE` contains the unmodified Apache License 2.0 text. Its `Copyright [yyyy] [name of copyright owner]` line belongs to the license's standard appendix template and is not a defect. There is no `NOTICE` file. `pyproject.toml` already declares `license = "Apache-2.0"`. That declaration predates owner approval and should be confirmed or changed together with the decision.

Installed-package metadata in `.venv-local` (all groups) was reviewed:

- **Permissive (no concern):** MIT, BSD-2/3-Clause, Apache-2.0, PSF-2.0, CNRI-Python (the `regex` package). This covers FastAPI, Starlette, Pydantic, HTTPX, LiteLLM (MIT), Uvicorn, PyYAML, jsonschema, OpenAI SDK, LangChain (MIT) and their dependencies.
- **Weak copyleft, file-level: MPL-2.0** for `certifi`, `tqdm` and part of `orjson` (all runtime transitive dependencies). These are used unmodified, which is compatible with an Apache-2.0 project. If the Docker image or a bundled distribution is published, keep their license notices; MPL source is available upstream.
- **No GPL, LGPL or AGPL** Python dependency was found.
- **Not reviewed:** Debian packages inside the published image (many under GPL/LGPL; publishing an image carries their notice and source obligations); LiteLLM's bundled data files; the license terms of provider APIs (contractual, not copyright).

This is a metadata-level review, **not a comprehensive legal audit**.

## 5. Docker validation script

`scripts/validate_docker.sh` (driver) and `scripts/docker_probe.py` (piped into `python -` inside the container; not added to the image) do the following:

1. Run `docker compose config --quiet`.
2. Build the production `Dockerfile` with a unique tag `zerocost-gateway-validation:zcgw-validate-<timestamp>-<pid>`, labelled `org.zerocost.validation=<run id>`, and assert that the image declares the `gateway` user.
3. Create a fresh, uniquely named, labelled volume. No existing volume or private configuration is mounted.
4. Start the container with `--network none --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges`. The only environment variable passed is a random synthetic gateway key generated for the run.
5. Probe from inside the container: UID 10001; `/health` and `/version` return the exact expected bodies; `/v1/models` returns 401 with no key and with a wrong key, and 200 with the run's key; TCP to an external IP and DNS both fail (the script aborts if egress is possible); `langchain_openai` is absent.
6. Drive one request through the real `CompletionService` (guard → bound reservation → dispatch → reconciliation). This uses a synthetic in-memory registry (`provider_verified` synthetic evidence, local limit of 2 requests), a synthetic credential string and the injected `FakeProvider`. The probe then asserts schema version 3, exactly one `COMMITTED` reservation bound to a distinct logical request and attempt, and the expected target fingerprint (recomputed independently).
7. Remove the container, start a replacement on the same volume and repeat the runtime probe. It then verifies that the reservation and binding survived, makes one more request, and confirms the persisted usage enforces the local limit: the third request gets `LocalQuotaExhausted` with zero provider calls.

Cleanup removes only the run's containers, volume and image tag (`KEEP_IMAGE=1` keeps the tag) and runs on success, failure and interruption. The exit status is non-zero on any failure. Building pulls base images and locked packages from registries; no LLM provider is contacted, and the runtime containers have no network.

## 6. Docker validation results

| Run | Result |
| --- | --- |
| Full run 1 (cold build) | **PASS**: `runtime: uid=10001 health=200 version=200 auth-deny=401 egress=blocked`; `reserve: one bound COMMITTED reservation …`; `verify: reservation persisted across replacement; persisted usage enforced the synthetic limit with zero provider calls on denial` |
| Interruption test (SIGTERM while the first container ran) | **PASS**: exit 143; `created resources were removed`; 0 labelled containers, 0 volumes, 0 image tags left |
| Final run after all changes | **PASS** in 12 s (warm cache); 0 resources left. Unrelated host containers and volumes were untouched |

Docker 20.10.22 and Compose v2.15.1 (Docker Desktop) on macOS.

## 7. Continuation isolation findings

**Review.** Entries are keyed by an HMAC over: the gateway principal (an HMAC of the Bearer key), the target ID plus its configuration fingerprint, the canonical conversation prefix, and the canonical assistant message. Gateway-issued tool-call IDs are `gmc_` plus 128-bit random hex. Each entry carries an integrity tag. Lookups are rechecked before and after the quota dispatch transition. All store operations hold one lock.

| Required check | Result | Evidence |
| --- | --- | --- |
| Unrelated prefixes cannot retrieve another conversation's metadata | PASS | New integration test: 6 concurrent clients on **one key**. Splicing client B's assistant turn onto client A's prefix is denied, and each second turn restores only its own synthetic signature. Existing tests cover the "other conversation" mutation |
| Modified assistant messages rejected | PASS | New: swapped call ID, changed function name, injected content. Existing: changed arguments |
| No reuse across unrelated targets | PASS | Existing: same provider with a different target (`m-two`), and a different provider (`o-one`); unit test with a changed fingerprint |
| Expired metadata cannot authorize continuation | PASS | Existing: TTL expiry, expiry after reservation, restart |
| Concurrent lookups preserve isolation | PASS | New unit test: 512 concurrent lookups across 4 principals and 16 conversations; each returns only its own entry and cross-entry probes fail |
| Failed validation causes zero provider calls | PASS | All new denial cases assert the outbound call count is unchanged; existing quota and evidence denials do too |

**No defect found; no application code changed.**

**Trust boundary with one shared gateway key** (also in [SECURITY.md](../SECURITY.md#m06-v-shared-gateway-key-trust-boundary)):

- All clients of one key are one principal. Separation comes from transcript binding and unguessable call IDs, not from authentication.
- A client that obtains another client's full transcript (for example from shared logs) can continue that conversation. Gemini then receives the original hidden parts. Those parts are never returned to any client.
- Text-only assistant turns contain no random ID. Byte-identical transcripts from different clients share an entry. If the hidden parts differ, the later save is rejected **after** the provider call and local reconciliation, returning `continuation_unavailable` (fail closed, but one request is consumed).
- Store capacity (128 entries) and quotas are shared, so one client can exhaust them. That denial happens before dispatch, with no provider call.
- Operational rule: treat every client of a gateway instance as one trust domain. Separate trust domains would need per-client keys. That is a future design decision, not implemented here.

## 8. Existing live evidence

| Path | Evidence | Status |
| --- | --- | --- |
| Groq, legacy M01 environment path, one 16-token text request | Owner **reported** HTTP 200 and an entry on the usage dashboard (2026-12-01, [M01-V.1](M01_VALIDATION_REPORT.md)). Not independently observed; attestation expired 2026-12-02 | Owner-reported only |
| Groq via registry (M02+), quotas (M03), routing (M04), bound dispatch (M05), agent and stream paths (M06) | None | NOT VERIFIED |
| Gemini, all paths | None | NOT VERIFIED |
| OpenRouter, all paths | None | NOT VERIFIED |

The registry, quota and bound-dispatch path differs materially from the M01 legacy path, so repeating a Groq text request (test A1) is justified. Holding credentials establishes nothing about eligibility or compatibility.

## 9. Owner configuration instructions

**Template:** [`config/live-validation.example.yaml`](../../config/live-validation.example.yaml) is sanitized and fail-closed as shipped: everything disabled, pricing unknown, evidence expired (year 2000), limits disabled. A test enforces this. A second test proves that a template completed with synthetic values serves all aliases and that the routing snippet in test D behaves exactly as documented.

1. `cp -n config/live-validation.example.yaml config/gateway.local.yaml` (`-n` never overwrites; the target is Git-ignored). `config/gateway.local.yaml` does not exist today.
2. For **each** provider you want to test, verify the items below yourself, today, for your own account. Edit only those entries. Leave providers you have not verified disabled.
3. Do not reuse evidence across providers, accounts, credentials or models. Do not copy the expired 2026-12-01 Groq attestation. Never extend `expires_at` without re-verifying.

| Item to verify | Where (official sources) | Field(s) to set |
| --- | --- | --- |
| Free-tier eligibility of **your** account/project | Groq: [billing FAQ](https://console.groq.com/docs/billing-faqs) + your console plan page. Gemini: [pricing](https://ai.google.dev/gemini-api/docs/pricing) + whether your key's Google Cloud project has billing enabled. OpenRouter: [pricing](https://openrouter.ai/pricing), [free models](https://openrouter.ai/collections/free-models) + your account's credits/settings | `account.billing_policy: free_only`, `authorization_status: authorized`; evidence `free_tier_verified`, `account_plan: free` |
| Model availability and exact ID | Groq [models](https://console.groq.com/docs/models); Gemini [models](https://ai.google.dev/gemini-api/docs/models); OpenRouter model page and its endpoint (upstream) list | `external_model_id` (`groq/…`, `gemini-…`, `publisher/model:free`); OpenRouter `openrouter_provider` and evidence `upstream_provider` (identical exact slug) |
| Zero token **and** per-request pricing | Same pricing pages, for your account | `prompt_price: 0`, `completion_price: 0`, `request_price: 0`, `pricing_verified_at` |
| Billing restrictions (cannot be charged, even after free limits) | Account billing settings at each provider; OpenRouter BYOK settings | evidence `billing_protection_verified`, `no_charge_confirmed`, `payment_method: none` (the owner-attested path **requires** `none`; if an account has a registered payment method or purchased credits, the owner-attested path will refuse it, by design); OpenRouter `byok_disabled: true` |
| Applicable quota scopes | Groq [rate limits](https://console.groq.com/docs/rate-limits) (organization/model); Gemini [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) (project/model); OpenRouter limits docs/account | `quota_scopes` / target `quota_scope_ids`; `quota_scopes_verified: true` |
| Actual account-specific rate limits | The rate-limit page of **your** console (not generic docs) | Add limits with `source: operator`, `source_reference`, `verified_at`, `expires_at`; keep or tighten the local smoke budget; then `enabled: true` |
| Model capabilities | Groq [tool use](https://console.groq.com/docs/tool-use/overview); Gemini [function calling](https://ai.google.dev/gemini-api/docs/function-calling), [thought signatures](https://ai.google.dev/gemini-api/docs/thought-signatures); OpenRouter model page "supported parameters" and [tool calling](https://openrouter.ai/docs/guides/features/tool-calling) | `context_window`, `maximum_output_tokens` (≥ 64 for tests B and C), and each capability `true` in **both** `upstream_capabilities` and `gateway_capabilities`; Gemini `gemini_signature_policy` |
| Verification expiry | — | evidence `verified_at` (now) and `expires_at` (≤ 24 h later for owner-attested); `local_development_authorized: true` |

Finally set `enabled: true` on the verified provider, account, project (Gemini), credential, model, limits and target; then on `smoke-auto` if needed; then `policies.live_enabled: true`. Keep `paid_fallback_enabled: false`. Before any live request, validate offline. This loads the file, resolves no credentials and makes no request:

```zsh
env -i PATH=/usr/bin:/bin ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml \
  .venv-local/bin/python -c 'import os; from zerocost_gateway.config.registry import load_config; r=load_config(os.environ["ZEROCOST_REGISTRY_FILE"]); print("enabled aliases:", r.list_public_models())'
```

Provider documentation links above were reviewed in earlier sessions (2026-12-01/02) and were **not re-fetched** in M06-V. Re-read them at verification time.

## 10. Owner smoke-test commands

> **For execution use [docs/LIVE_VALIDATION.md](../LIVE_VALIDATION.md)**, the incremental, provider-by-provider procedure prepared after the owner decisions. This section is the M06-V planning record.

**Not executed by the assistant.** Budget: **at most 20 provider requests** in total (A 3, B 6 + optional B4 2, C 4, D 5), each ≤ 64 output tokens, using only fixed non-sensitive prompts from the examples. Stop at the first unexpected denial, error, charge or behavior. Never paste a key into chat.

### 10.1 Session setup (one clean shell; keys never in history or argv)

```zsh
env -i PATH=/usr/bin:/bin HOME="$HOME" TERM="${TERM:-dumb}" /bin/zsh -f
cd /path/to/zero-cost-llm-gateway
umask 077
# Hidden prompts: values go into unexported shell variables only. Press Enter to skip a provider you did not enable.
read -rs 'ZC_GROQ_KEY?Groq key (hidden): '; print
read -rs 'ZC_GEMINI_KEY?Gemini key (hidden): '; print
read -rs 'ZC_OPENROUTER_KEY?OpenRouter key (hidden): '; print
ZEROCOST_GATEWAY_API_KEY="$(.venv-local/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ZEROCOST_GATEWAY_API_KEY
export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3
# Non-secret live settings; also needed by the read-only `cli routing inspect` (without them it reports dispatch_denied).
export ZEROCOST_EXECUTION_MODE=live ZEROCOST_LIVE_INFERENCE_ENABLED=true
export ZEROCOST_PAID_FALLBACK_ENABLED=false ZEROCOST_VERIFICATION_SOURCE=owner_attested

start_gateway() {   # provider keys are passed only to the gateway process environment
  ZC_GROQ_KEY="$ZC_GROQ_KEY" ZC_GEMINI_KEY="$ZC_GEMINI_KEY" ZC_OPENROUTER_KEY="$ZC_OPENROUTER_KEY" \
    .venv-local/bin/python -m zerocost_gateway.local_server &
  GATEWAY_PID=$!
  for i in {1..30}; do curl --noproxy '*' -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 1; done
  curl --noproxy '*' -fsS http://127.0.0.1:8000/health && print '\ngateway up' || print 'gateway NOT healthy: stop here'
}
stop_gateway() { kill "$GATEWAY_PID" 2>/dev/null; wait "$GATEWAY_PID" 2>/dev/null; }
accounting() {   # local, read-only; no credentials, no provider calls
  .venv-local/bin/python -m zerocost_gateway.cli quotas status
  /usr/bin/sqlite3 -readonly "$ZEROCOST_QUOTA_DATABASE" \
    "SELECT target_id, state, count(*) FROM reservations GROUP BY 1,2;" \
    "SELECT count(*) AS unbound FROM reservations WHERE logical_request_id IS NULL OR target_fingerprint IS NULL OR target_id IS NULL;" \
    "SELECT r.target_id, e.limit_id, sum(e.reserved), sum(e.consumed) FROM entries e JOIN reservations r ON r.id=e.reservation_id GROUP BY 1,2;"
}
start_gateway
```

### 10.2 Matrix

Run `accounting` after each block and record the output. Skip any row whose capability you have not asserted; an unasserted capability **must** be denied before dispatch, which is itself a valid result.

| ID | Command | Requests | Prerequisite assertions | Expected |
| --- | --- | --- | --- | --- |
| A1–A3 Basic text | `ZEROCOST_SMOKE_CONFIRM=I_HAVE_VERIFIED_FREE_BILLING .venv-local/bin/python examples/smoke_groq.py --model smoke-groq` (repeat with `smoke-gemini`, `smoke-openrouter`) | 1 each | text_generation | `Gateway status: 200`, model equals the alias, usage or "unavailable" |
| B1 Groq two-turn tools | `.venv-local/bin/python examples/openai_tool_agent.py --model smoke-groq --tool-choice auto --live` | ≤ 2 | tool_calling, tool_history | One `lookup` call, local result, final text; second turn on the same physical alias |
| B2 Gemini two-turn with native metadata | `... openai_tool_agent.py --model smoke-gemini --tool-choice auto --live` | ≤ 2 | tool_calling, tool_history, `gemini_signature_policy` | Same; the second turn succeeds only if the original signed parts are replayed (no `continuation_unavailable`) |
| B3 OpenRouter two-turn | `... openai_tool_agent.py --model smoke-openrouter --tool-choice auto --live` | ≤ 2 | tool_calling, tool_history | Same |
| B4 LangChain (optional) | `.venv-local/bin/python examples/langchain_tool_agent.py --model smoke-groq --live` (or `smoke-openrouter`) | 2 | + required_tool_selection | Selected model, tool name, final text. **Not runnable for Gemini:** the example forces `required`, which is disabled for Gemini |
| C1–C3 Text streaming | `.venv-local/bin/python examples/openai_stream.py --model smoke-groq --live` (repeat for `smoke-gemini`, `smoke-openrouter`) | 1 each | streaming | Incremental text, normal termination |
| C4 Tool-call streaming | `... openai_stream.py --model smoke-groq --tools --live` (or `smoke-openrouter`) | 1 | streaming, tool_call_streaming, tool_calling, required_tool_selection | Reconstructed tool call printed, not executed. **Never Gemini** (disabled) |
| D1 Explicit virtual model | `.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-auto --owner-local` then `ZEROCOST_SMOKE_CONFIRM=… examples/smoke_groq.py --model smoke-auto` | 0 + 1 | `smoke-auto` enabled | Response `model` is the physical alias that `inspect` predicted |
| D2 Capability-aware routing | `... openai_tool_agent.py --model smoke-auto --tool-choice auto --live` | ≤ 2 | ≥1 `smoke-auto` target with tool assertions | First turn selects a tool-asserted target; second turn is pinned to the returned physical alias. If no target asserts tools: denial with 0 requests |
| D3 Local exhaustion → authorized alternative | See 10.3 | 2 | Groq and Gemini text targets verified | `smoke-route` → `smoke-groq`, then `smoke-gemini`; `smoke-groq` → `local_quota_exhausted` with **no** provider call |
| E Accounting | `accounting`, then provider consoles | 0 | — | Section 10.4 |

### 10.3 D3: isolated synthetic exhaustion (no real quota is exhausted)

This uses a separate registry copy and a separate database, so the real smoke accounting is untouched. The extra scope is a **local** cap of 1 request on the Groq credential. The exact snippet below is verified offline by `test_completed_live_template_and_routing_snippet_behave_as_documented`.

```zsh
stop_gateway
cp -n config/gateway.local.yaml config/gateway.routing.local.yaml
# Append the snippet's four entries to the matching top-level lists in config/gateway.routing.local.yaml:
#   quota_scopes:      - {id: smoke-exhaustion, provider_id: groq, scope_type: credential, entity_ids: [owner-groq-key]}
#   quota_limits:      - {id: smoke-exhaustion-requests, scope_id: smoke-exhaustion, metric: REQUESTS, capacity: 1, window: {type: rolling, duration_seconds: 86400}, accounting_basis: actual, source: local, enabled: true}
#   routing_profiles:  - {id: smoke-priority, strategy: balanced, weights: {priority: 1}, max_provider_attempts: 1, max_candidate_evaluations: 3, deadline_seconds: 30, allow_rate_limit_fallback: false}
#   virtual_models:    - {id: smoke-route, routing_profile_id: smoke-priority, target_ids: [owner-groq-target, owner-gemini-target], enabled: true}
export ZEROCOST_REGISTRY_FILE=config/gateway.routing.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-routing.sqlite3
start_gateway
export ZEROCOST_SMOKE_CONFIRM=I_HAVE_VERIFIED_FREE_BILLING
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-route --owner-local   # predicts smoke-groq
.venv-local/bin/python examples/smoke_groq.py --model smoke-route                        # Model: smoke-groq
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-route --owner-local   # smoke-groq excluded (quota)
.venv-local/bin/python examples/smoke_groq.py --model smoke-route                        # Model: smoke-gemini
.venv-local/bin/python examples/smoke_groq.py --model smoke-groq                         # HTTP 429 local_quota_exhausted, no provider call
accounting                                                                               # 2 COMMITTED reservations only
stop_gateway
export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3
```

The weights `{priority: 1}` matter. With default balanced weights, a 1-request local scope zeroes Groq's quota-headroom score, so Gemini would win the **first** request (observed offline). D3 tests pre-dispatch quota filtering, not 429 fallback. 429 fallback stays disabled and must never be provoked against real limits.

### 10.4 E: accounting and billing comparison

1. In `accounting` output: `unbound = 0`. One `COMMITTED` reservation per request that reached a provider (A, B, C, D1, D2). Denials add no reservation. No `UNKNOWN` (any `UNKNOWN` must be investigated per [M05 recovery](../M05_SECURITY.md#manual-recovery-of-uncertain-concurrent-slots), not reset).
2. Per target, compare the local request count with the provider record: Groq console usage/logs, Google AI Studio usage for the project, OpenRouter Activity. Compare token totals approximately: local `consumed` reflects provider-reported usage when supplied, and estimated or reserved amounts otherwise.
3. Independently confirm **$0**: Groq billing page (Free plan, no charges); Google Cloud billing for the key's project (no billing account, or no charges); OpenRouter Activity cost column $0 and credit balance unchanged. Repeat the next day, because dashboards can lag.

### 10.5 Shutdown

```zsh
stop_gateway
unset ZC_GROQ_KEY ZC_GEMINI_KEY ZC_OPENROUTER_KEY ZEROCOST_GATEWAY_API_KEY ZEROCOST_SMOKE_CONFIRM GATEWAY_PID
export ZEROCOST_EXECUTION_MODE=mock ZEROCOST_LIVE_INFERENCE_ENABLED=false
exit
```

Then set `policies.live_enabled: false` in `config/gateway.local.yaml` (or let the evidence expire). Keep `data/m06v-*.sqlite3` (Git-ignored) as accounting evidence. Report results as owner-reported evidence: alias, HTTP status, selected model, token usage, `accounting` output and dashboard observations, but not response contents if they are sensitive.

## 11. Acceptance matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| Review status recorded without VALIDATED | PASS | ROADMAP review lines; statuses unchanged |
| Offline regression, focused continuation, Ruff, Compose | PASS | Section 2 |
| Git baseline prepared; private and runtime files excluded; secret scan | PASS | Section 3; `.gitignore` gap fixed |
| License compatibility review (metadata level) | PASS | Section 4; not a legal audit |
| Reproducible Docker validation script, cleanup and interruption | PASS | Sections 5–6 |
| Continuation isolation under a shared key | PASS | Section 7; no defect |
| Sanitized fail-closed template; owner instructions; smoke matrix | PASS | Sections 9–10; template and routing snippet tested offline |
| Live compatibility (Groq registry path, Gemini, OpenRouter, agents, streaming, routing) | NOT VERIFIED | Owner-operated; section 10 |
| Provider-side billing and quota | NOT VERIFIED | Owner-operated; section 10.4 |
| Hosted CI | NOT VERIFIED | No commit or remote |
| Owner validation, license, commit | NOT VERIFIED | Owner decisions |
| M07 not started | PASS | No cache, record, replay or mock code |

## 12. Files changed in M06-V

Created: `scripts/validate_docker.sh`, `scripts/docker_probe.py`, `config/live-validation.example.yaml`, `docs/milestones/M06_VALIDATION_REPORT.md`. Modified: `.gitignore` (SQLite sidecars and init locks), `tests/integration/test_gemini_continuation.py` and `tests/unit/test_gemini_continuation_store.py` (isolation tests), `tests/unit/test_registry.py` (template tests), `docs/ROADMAP.md` (review status), `docs/SECURITY.md` (trust boundary), `docs/TESTING.md`, `README.md`, `CLAUDE.md`. No application code under `src/` changed.

## 13. Outstanding blockers

- Live validation requires the owner to complete `config/gateway.local.yaml` with fresh evidence and to run section 10.
- Owner-attested execution requires `payment_method: none`. An account with a registered payment method or OpenRouter credits cannot use this path as designed.
- Hosted CI cannot run until a commit and a remote exist.

## 14. Required owner decisions

1. Formal VALIDATED status for M00–M06, or feedback.
2. Apache-2.0 license: approve or choose another, plus the copyright holder name for any NOTICE file.
3. Authorize the baseline commit (section 3 commands), and decide whether to scrub the home-directory path first.
4. Whether to run the live matrix before validating M06, and which providers to include.
5. Whether separate trust domains on one gateway (per-client keys) should become a future requirement; currently all clients of a key are one domain.
6. Authorization to start M07 after the above.

## 15. Owner decisions (2026-12-03)

1. **M00–M05: VALIDATED** within their documented offline implementation scope. Live verification statuses are unchanged.
2. **M06: READY_FOR_REVIEW** until owner-operated live validation is complete.
3. **License: Apache License 2.0 adopted.** The copyright holder is Arnaudtav42. `NOTICE` was added; `LICENSE` is the verbatim standard text (compared with two independently packaged copies); `pyproject.toml` declares `Apache-2.0`; the package and the Docker image now ship `LICENSE` and `NOTICE` (checked by `scripts/validate_docker.sh`).
4. **First local commit authorized:** no AI co-author trailer, owner Git identity unchanged, no remote, no push.
5. **Live validation against Groq, Gemini and OpenRouter** precedes M07: [LIVE_VALIDATION.md](../LIVE_VALIDATION.md).
6. **Per-application gateway authentication and multi-tenant isolation are deferred** beyond v0.1.0 ([roadmap](../ROADMAP.md#deferred-beyond-v010)).

Sanitization: the owner's absolute home path was replaced by `/path/to/zero-cost-llm-gateway` in `docs/M02_CONFIGURATION.md`, `docs/milestones/M01_VALIDATION_REPORT.md` and `docs/milestones/M06_REPORT.md`. The remaining `/private/tmp/...` paths are generic system temporary paths recorded as historical command evidence, not personal data.
