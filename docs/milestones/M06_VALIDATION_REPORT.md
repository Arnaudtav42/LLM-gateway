# M06-V — Operational Validation & Baseline Preparation

> **Final owner decision (2026-12-04):** M06 and M06.1 are **VALIDATED (scoped)** and M06.2 is **VALIDATED**, within the v0.1.0 capability matrix of [M06_VALIDATION_REPORT §27.10–§28](#28-final-acceptance-and-consolidation). The original live criterion (zero `UNKNOWN` reservations) was **not met**; the owner explicitly accepted the narrower scope with documented limitations.
> Sections 1–27 are the dated record and keep the statuses that applied when they were written.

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

## 16. First owner-operated live test: Groq Phase 1 — FAILED (owner-reported)

**Status: live verification FAILED / NOT VERIFIED.** Nothing in this section claims a successful live result. No live inference was run during the investigation; no provider credential, private environment file, private registry file or the owner's quota database was opened.

### 16.1 Owner-reported observations (baseline `9a58e2835985403da4e0d1fe8a9614783cb633e7`)

| Item | Owner-reported result |
|---|---|
| Gateway startup, `/health` | PASS |
| Authenticated `/v1/models` pre-flight | PASS (`smoke-groq` listed, so every guard check passed) |
| Upstream model | `groq/openai/gpt-oss-20b` |
| `examples/smoke_groq.py --model smoke-groq` (`max_tokens=16`) | FAIL: generic "Smoke test failed" message |
| Reservations | `owner-groq-target UNKNOWN 1`; unbound 0 |
| Reserved / consumed | 1 request and 98 tokens reserved; actual consumption unknown |
| Quota limits loaded / cooldown | all six loaded / none |

### 16.2 What the smoke client hid

The baseline client mapped every `URLError` (including `HTTPError` for 4xx/5xx), `ValueError`, `KeyError`, `TypeError`, `IndexError` and `UnicodeDecodeError` to one message, so the gateway's normalized status and code were discarded. An `UNKNOWN` reservation with zero unbound rows proves the gateway reached the provider call: authentication, the Zero Cost Guard, the reservation, the bound dispatch and the credential resolution all succeeded, because a failure in any of those releases the reservation instead.

### 16.3 Execution path analysis

- **Authorization, reservation, bound dispatch:** passed (see 16.2). The binding was verified (no unbound rows).
- **Credential resolution:** the value is stripped and validated before dispatch; an empty or placeholder value is refused before any reservation is dispatched. Not implicated.
- **LiteLLM adapter and restricted transport:** offline capture with a mock transport shows that LiteLLM 1.111.1 sends exactly `{model: "openai/gpt-oss-20b", messages, max_tokens: 16, stream: false}` to `https://api.groq.com/openai/v1/chat/completions`. This is within the transport allowlist, so the request leaves the gateway. Transport restrictions are not implicated.
- **Response normalization (defect):** `normalize_response` rejected any response without visible content and without tool calls. GPT-OSS returns its reasoning in `message.reasoning` (Groq [reasoning docs](https://console.groq.com/docs/reasoning): "By default, these models will include reasoning content in the `reasoning` field"), and the output-token limit covers reasoning. With `max_tokens=16`, a response with `content` empty or absent and `finish_reason: "length"` is a plausible, completed, billed answer. The gateway converted it into `502 provider_response` and recorded the reservation as `UNKNOWN` without reconciling the usage that Groq had reported.
- **Usage reconciliation:** every provider exception finishes the reservation as `UNKNOWN`. `inflight=0` marks completed rejections (`provider_response`, `provider_authentication`, `provider_rate_limit`); `inflight=1` marks ambiguous ones (`provider_unavailable`, `provider_timeout`). A 429 with `retry-after` also writes a cooldown row.
- **Comparison with M01:** the M01 legacy path and the registry path build the same `LiteLLMProvider`, so they send the same upstream request and apply the same normalization. The difference is in the configuration and accounting (registry, scopes, bound reservations), not in the Groq exchange. The repository has no history before the baseline commit, so the M01-era adapter code cannot be diffed. The M01 success with the same 16-token limit is consistent with reasoning length varying between runs.

### 16.4 Offline reproduction (mock transport, synthetic key)

| Synthetic upstream response | Baseline result | Reservation |
|---|---|---|
| 200, content + `reasoning`, `stop` | success | COMMITTED |
| 200, `content: ""` + `reasoning`, `length` | **502 `provider_response`** | UNKNOWN, `inflight=0` |
| 200, content absent + `reasoning`, `length` | **502 `provider_response`** | UNKNOWN, `inflight=0` |
| 401 | 502 `provider_authentication` | UNKNOWN, `inflight=0` |
| 429 (with `retry-after`) | 429 `provider_rate_limit` | UNKNOWN, `inflight=0`, cooldown row |
| 400 / 403 / 404 / 413 / 498 / 5xx | 503 `provider_unavailable` | UNKNOWN, `inflight=1` |

### 16.5 Ranked hypotheses (root cause NOT CONFIRMED)

1. **Most likely: the reasoning used up the 16-token budget.** Groq returned empty visible text with `finish_reason: "length"`, and the gateway refused it (`provider_response`). This fits every reported fact, and the response shape is documented by Groq. It is not confirmed because the client discarded the status and code.
2. **Groq rejected the credential (`provider_authentication`)**, for example a wrong or revoked key entered at the hidden prompt. This also leaves `UNKNOWN`, `inflight=0` and no cooldown.
3. **Other HTTP error or network/TLS failure (`provider_unavailable`)**: for example model access, organization restrictions or 5xx. This would show `inflight=1`.
4. **Timeout (`provider_timeout`)**: this would show `inflight=1` with a duration near `provider_timeout_seconds`.

The owner's read-only query in 16.8 separates hypotheses 1–2 from 3–4 without any provider request. The Groq console usage page then separates 1 from 2: an accepted key means the request appears there.

### 16.6 Corrections (offline verified)

- `src/zerocost_gateway/providers/litellm_adapter.py`: a response with empty or absent content and no tool calls is now accepted only when `finish_reason == "length"`. Its usage is reconciled and the reservation becomes `COMMITTED`. Everything else is unchanged: an empty response with `stop` is still `502 provider_response`; JSON output and forced tool choices still fail closed after accounting; and the upstream `reasoning` text is never forwarded to clients. The Gemini native adapter is unchanged.
- `examples/smoke_groq.py`: on failure, prints only the gateway HTTP status, the normalized error `code` and `type` (only when each is a short `[a-z][a-z0-9_]*` identifier from a body of at most 4 KiB), and a fixed failure category. It never prints messages, raw bodies, headers, keys or exception text, and it exits 1. On success, it prints `Finish reason`, and a length-truncated empty answer is labelled as such. A new `--max-tokens` option (1–64, default 16) lets the runbook use 64 tokens, the existing per-request bound.
- `docs/LIVE_VALIDATION.md`: smoke commands use `--max-tokens 64`, plus a read-only failure triage table and query.

**Predicted Phase 4 blocker, not changed (owner decision):** a Groq GPT-OSS tool-call response that carries a non-null `message.reasoning` is refused (`provider_response`) by the existing rule that opaque provider metadata must not be dropped silently across tool turns (verified offline). Options are: (a) keep fail-closed and accept that Groq GPT-OSS tool workflows fail; (b) request `include_reasoning: false` upstream for Groq, which needs a reviewed transport allowlist change; or (c) explicitly allow dropping Groq `reasoning`, which Groq does not require to be replayed. No change was made.

### 16.7 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 344 passed (319 before; 25 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (93 files) |

New tests:
- `tests/integration/test_groq_reasoning_truncation.py`: empty and absent truncated content through the ASGI app and the OpenAI SDK (COMMITTED, usage reconciled, reasoning not forwarded); empty `stop` still fails closed; and the `inflight`/cooldown triage signals per failure class.
- `tests/unit/test_litellm_adapter.py`: accepted and refused truncation shapes.
- `tests/unit/test_smoke_preparation.py`: sanitized error fields per gateway code; no echo of unsafe, oversized or non-JSON bodies; unreachable gateway and timeout; length-truncation output; `--max-tokens` bounds.

### 16.8 Next owner-operated diagnostic step

1. **No inference.** In the session shell, run the read-only query from [LIVE_VALIDATION.md](../LIVE_VALIDATION.md) ("If a smoke request fails") against `data/m06v-smoke.sqlite3`. Report `state`, `inflight` and `seconds` for the `owner-groq-target` row, and whether any cooldown row exists. Do not release or delete the `UNKNOWN` reservation.
2. **No inference.** Check whether the request appears on the Groq console usage page.
3. **Only after reviewing this change and with fresh evidence** (renew `verified_at`/`expires_at` and re-stamp `pricing_verified_at` if more than 23 h have passed): `stop_gateway; start_gateway; preflight`, then send one request with `.venv-local/bin/python examples/smoke_groq.py --model smoke-groq --max-tokens 64` and run `accounting`. Report the printed lines; they contain no secrets. Expected under hypothesis 1: `Gateway status: 200` with text, or `Finish reason: length` with an empty-text notice and usage. Either way a new `COMMITTED` row appears. This adds one request to the Phase 1 budget (21 → 22 total).

### 16.9 Additional owner-reported evidence (no new request)

| Source | Owner-reported value |
|---|---|
| Groq usage dashboard | input 74, output 16, total 90 tokens |
| Local reservation (read-only) | `UNKNOWN`, `inflight = 0`, 2.2 s, no cooldown, 98 tokens reserved |

Interpretation: `inflight = 0` with no cooldown rules out timeout, 429 and other HTTP or network errors (hypotheses 3–4). Groq processed and billed the request, which argues against a rejected credential (hypothesis 2). Output equal to the full `max_tokens=16` budget is what reasoning exhaustion produces. Status: **hypothesis 1 strongly supported, not confirmed**. The upstream response body was never recorded, so the exact refused shape cannot be shown. The `UNKNOWN` reservation is preserved unchanged. It still holds its reserved capacity (98 tokens) rather than the actual 90.

## 17. Groq reasoning compatibility (owner decision: `include_reasoning: false`)

**Status: implemented and offline verified only. Live behaviour NOT VERIFIED.** No live inference was run.

### 17.1 Implementation

- `src/zerocost_gateway/providers/groq_reasoning.py` (new): a frozen allowlist of the exact upstream models `openai/gpt-oss-20b` and `openai/gpt-oss-120b`. For `groq` plus one of these, it returns the read-only control `{include_reasoning: false}`; for any other provider or model it returns nothing. The source is Groq's [reasoning docs](https://console.groq.com/docs/reasoning) and the [API reference](https://console.groq.com/docs/api-reference) ("If false, the model's reasoning will not be included in the response"). `reasoning_format` is not sent; it is unsupported for GPT-OSS and mutually exclusive with `include_reasoning`.
- `litellm_adapter.py`: passes the control as LiteLLM `extra_body`. The restricted transport now allows `include_reasoning` **only** for those models, and only with the value `false` (identity check); for every other model the field is still refused. Every other check is unchanged: URL, headers, credential, single attempt, fields and values.
- `streaming.py` (direct HTTPX adapter): adds the same control to Groq stream bodies for those models only. Gemini and OpenRouter bodies are untouched.
- Clients cannot set it: `CompletionRequest` forbids unknown fields, so `include_reasoning`, `reasoning_effort`, `reasoning_format` or `extra_body` from a client get `400 invalid_request` with zero upstream calls.
- **Not changed:** the rule that refuses opaque metadata next to tool calls, and the stream-delta key allowlist. If Groq ignored the control and returned `reasoning`, the gateway would still fail closed (tested). Gemini native continuation and signatures are unaffected.
- Usage: the provider's `prompt_tokens`, `completion_tokens` and `total_tokens` are reconciled unchanged. Reasoning tokens are part of Groq's completion count and are preserved; the `completion_tokens_details` breakdown is not stored separately.

### 17.2 Pre-existing defect found and corrected: Groq multi-turn tool continuation

LiteLLM 1.111.1 omits `"content": null` from an assistant message that carries `tool_calls` when it builds the Groq body. The transport check compared messages for exact equality, so **every** Groq second tool turn was refused before sending (`503 provider_unavailable`, no upstream request). This happened both with and without the new control, verified with a mock transport. The existing multi-turn tests used OpenRouter only.

Correction: `_canonical_messages` treats an absent `content` and a `null` one as equal **only** on assistant messages with non-empty `tool_calls`. Any other difference is still refused: an empty string versus null, messages without tool calls, other roles, different tool calls, extra or missing messages, and non-list values.

### 17.3 Verified outbound bodies (mock transport, actual HTTP body)

| Path | Body fields (besides `messages`) |
|---|---|
| LiteLLM, `groq/openai/gpt-oss-20b` | `model`, `stream: false`, `max_tokens`, `include_reasoning: false` |
| LiteLLM, `groq/llama-3.1-8b-instant` | `model`, `stream: false`, `max_tokens` (no control) |
| Direct HTTPX stream, GPT-OSS | `model`, `stream: true`, `max_tokens`, `stream_options`, `include_reasoning: false` |
| Gemini, OpenRouter | no `include_reasoning` |

Compatibility, offline:
- Basic text: PASS, with usage 74/16/90 reconciled and `COMMITTED`.
- Tool call, then a two-turn continuation through the OpenAI SDK: PASS, both turns carry the control and both are `COMMITTED`.
- JSON-object output: PASS.
- Streaming with usage: PASS (`COMMITTED`).
- A reasoning delta in a stream: still refused, with no `[DONE]` and the reservation `UNKNOWN`.

`json_schema` output follows the same body path; no separate Groq-specific test was added.

### 17.4 `reasoning_effort: low` (evaluated, not implemented)

Groq documents `reasoning_effort` for GPT-OSS with `low`, `medium` and `high`; the API reference gives `medium` as the default and says unsupported values return 400. `low` would reduce reasoning tokens and the chance of `finish_reason: length` at small limits. It would fit as an optional, per-model registry setting with an allowlisted value, sent through the same frozen-control mechanism and pinned in the transport check. It was not implemented, and no default changed, as instructed. Before it is enabled, it needs an owner decision, a registry schema field and its own live verification.

### 17.5 Smoke client

- The client now prints `Result: USABLE_TEXT` and exits 0 only for non-blank text.
- A completed response without visible text prints `Result: COMPLETED_WITHOUT_TEXT` and exits 2; it is not a pass.
- Failure output is unchanged: sanitized status, code, type and category, and exit 1.

### 17.6 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 359 passed (344 at section 16; 15 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (95 files) |
| `sh scripts/validate_docker.sh` | NOT RUN for this change (no Docker or packaging file changed) |

New tests:
- `tests/integration/test_groq_reasoning_suppression.py` (14): exact allowlist, basic text and usage, no control for other Groq models, client parameters refused, tool call plus continuation, fail-closed reasoning on tool calls, JSON output, stream body and usage, fail-closed stream reasoning delta, no control for Gemini or OpenRouter.
- `tests/unit/test_litellm_adapter.py`: exact outbound field set including `include_reasoning: false`, and narrow message canonicalization.
- `tests/unit/test_smoke_preparation.py`: `Result` lines and exit status 2.

### 17.7 Remaining limitations

- Groq has not confirmed live that it honours `include_reasoning: false` for tool calls, JSON mode and streaming; its documentation does not say. This must be checked by the owner's live tests.
- Reasoning tokens still consume the output limit. A 64-token limit can still end in `COMPLETED_WITHOUT_TEXT`, or in a truncated tool call.
- The model allowlist is static: a renamed or new GPT-OSS model ID gets no control until it is reviewed and added.
- The existing `UNKNOWN` reservation conservatively keeps 98 tokens until its window passes.

### 17.8 Next owner-operated step (one request)

1. Review this change. Renew the evidence if needed (new `verified_at`/`expires_at`, and re-stamp `pricing_verified_at` at or after `verified_at`). Then run `stop_gateway; start_gateway; preflight` so the new code is loaded.
2. Run `.venv-local/bin/python examples/smoke_groq.py --model smoke-groq --max-tokens 64; print "exit=$?"`, then `accounting`.
3. Report every printed line and the exit status. PASS requires `exit=0`, `Result: USABLE_TEXT` and a new `owner-groq-target COMMITTED` row. `exit=2` is a completed request without text; `exit=1` is a failure with a sanitized category. Do not retry without reporting first. Phases 2 onward remain pending.

## 18. Quota configuration startup regression after enabling Gemini

**Status: root cause confirmed by offline reproduction; correction implemented and offline verified.** Groq live text passed (owner-reported: one `COMMITTED` reservation of 107 tokens, plus the earlier `UNKNOWN` reservation of 98 tokens, with zero unbound). Gemini live behaviour is NOT VERIFIED. No inference was run. The owner's database, registry and environment files were not opened.

### 18.1 Owner-reported failure

After Gemini (`gemini-3.5-flash-lite`) was enabled with local caps of 20 requests and 20000 tokens per rolling day, plus operator limits of 15 RPM, 500 RPD and 250000 input TPM, startup failed in `manager_for → cleanup → _definitions` with `QuotaConfigurationError` at `repository.py:162`. No Gemini request was dispatched.

### 18.2 Confirmed root cause

At startup, `cleanup()` passed **every** registry limit to `_definitions()`, including disabled ones. Each limit's full definition is hashed and pinned (`policy_revisions`), and line 162 refuses any later mismatch. At Groq's first startup, the template's **disabled** `owner-gemini-*` and `owner-openrouter-*` limits were therefore pinned with `enabled: false` (and the template capacities), and the Gemini scope was pinned with only the two template limit IDs. Enabling Gemini changed those pinned definitions, so line 162 refused startup even though Gemini had never been used.

Reproduction (temporary database, shipped template, fake provider; startup through `manager_for` exactly as `build_service` does):

| Scenario | Before the fix | After the fix |
|---|---|---|
| Groq used, restart unchanged | starts | starts |
| Then enable the template Gemini limits only | `repository.py:162` | starts |
| Then enable the template Gemini limits and add RPM/RPD/input-TPM limits | `repository.py:162` (the scope pin would also fail at line 176) | starts; Gemini and Groq both serve |
| Gemini added with brand-new limit IDs (never pinned) | starts | starts |
| Change dates on an already-used Groq operator limit | `repository.py:162` | still refused (`active_limit_modified`) |

What is and is not rejected, against the owner's list:
- **New provider definitions, new scopes, new limit IDs:** accepted before the fix too.
- **Newly enabled limits that had been pinned while disabled:** rejected before the fix; this was the defect.
- **Definition ordering:** not rejected; the scope signature uses sorted IDs.
- **Policy fingerprint changes on a used limit or scope:** rejected, by design (unchanged).
- **Serialization:** stable; a plain restart re-pins identically.
- **Previously registered disabled limits:** the defect.

My earlier statement in the runbook, "Enabling a *new* provider later in the same database is fine", was based on a test that used brand-new limit IDs. It was wrong for the template workflow and has been corrected.

### 18.3 Correction (`src/zerocost_gateway/quotas/repository.py`, `_definitions`)

1. **Only enabled limits are pinned or checked.** A disabled limit is never enforced: `QuotaManager.policies()` refuses any scope with a disabled limit.
2. **An existing pin whose limit, or scope, no usage entry has ever referenced is not active.** A differing definition replaces it within the same `BEGIN IMMEDIATE` transaction. No reservation, entry, cooldown or target binding is touched.
3. **Once any entry references a limit or scope, its pins are frozen exactly as before.** This applies to every state: COMMITTED, UNKNOWN, RELEASED and EXPIRED. Any change raises `QuotaConfigurationError`, and the transaction rolls back, so nothing is written, including other providers' pins.
4. **Concurrent processes with different definitions still cannot both charge a limit.** Pin checks, re-pinning and the reservation insert happen in one serialized write transaction, so once one configuration has written an entry, the other fails closed.
5. **Limitation of rule 2:** after `cleanup()` prunes all of a limit's entries, the limit becomes not active again. Pruning happens only once every configured window can no longer count those entries.

### 18.4 Sanitized diagnostics

- `QuotaConfigurationError` now carries a fixed `reason` and an optional `subject` (a validated limit or scope ID; never a secret, value, capacity or evidence reference). They appear only locally, in the startup traceback, for example `QuotaConfigurationError: active_limit_modified: owner-groq-provider-rpm`.
- Reasons are:
  - pin conflicts: `active_limit_modified`, `active_scope_modified`, `incomplete_pin`;
  - configuration problems: `no_limits`, `duplicate_limit`, `policy_file_invalid`, `scope_not_verified`, `limit_disabled`, `scope_without_limits`, `required_metrics_missing`, `limit_evidence_not_current`, `token_estimates_not_allowed`, `demand_invalid`.
- Registering a new definition is not an error.
- HTTP responses are unchanged: `503`, code `quota_configuration`, with the fixed message (tested).

### 18.5 Accounting preservation guarantees (offline verified)

The tests snapshot every existing reservation row, all of its fields, every entry (reserved and consumed), cooldowns, target cooldowns and target revisions. They also snapshot the Groq limit and scope pins. All of these are byte-identical after enabling Gemini, after enabling OpenRouter, and after repeated restarts (both `manager_for` and the real `build_service` from a registry file).

Groq accounting after the change, with a synthetic history of 1 COMMITTED, 1 UNKNOWN (refused response) and 1 UNKNOWN (429 with a cooldown):
- `used` 2, `unknown` 2 after a later Groq request;
- UNKNOWN reservations keep counting their reserved amount;
- the cooldown row is kept.

### 18.6 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 368 passed (359 before; 9 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (96 files) |

New file `tests/integration/test_quota_incremental_providers.py` covers:
- the owner workflow: Groq history, restart, add Gemini, both serve, add OpenRouter, repeated restarts, accounting identical;
- four forbidden changes to used Groq limits (capacity, evidence dates, adding a limit to the used scope, window). Each fails with the expected reason and subject, is atomic (Gemini pins not written either), and dispatches nothing;
- Gemini corrections are allowed before Gemini's first use and frozen after it;
- disabling and re-enabling a used limit unchanged is accepted;
- sanitized diagnostics, and an HTTP body without diagnostics.

### 18.7 Remaining limitation: operator-limit evidence on used limits (owner decision)

`source: operator` limits are enforced only between `verified_at` and `expires_at`. Once they expire, the provider gets `503 quota_configuration` (`limit_evidence_not_current`). Renewing the dates on a **used** limit is refused (`active_limit_modified`), because the pin deliberately covers evidence. Groq's operator limits therefore end Groq use on this database when they expire. The options, none implemented:
- (a) Keep this and use a new database file for each evidence period.
- (b) Add a separate enforcement signature (capacity, window, basis, metric, scope, source, `allow_estimates`), so that renewing evidence alone is allowed on used limits. Existing pins cannot prove their previous enforcement values, so this needs a reviewed migration.
- (c) Remove the dates from operator limits that are local copies of console values, and keep evidence on the target's `verification_evidence`. This is a policy change.

### 18.8 Owner-operated restart (no inference until step 4)

1. Stop the running gateway (`stop_gateway`). Keep the same `ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3`. Do not delete or edit it.
2. Load the corrected code (this working tree) in the same clean shell. Then `start_gateway`. Expected: `gateway up`. If startup fails, report only the last traceback line (`QuotaConfigurationError: <reason>[: <id>]`), which contains no secrets.
3. `preflight`, expecting `smoke-groq` and `smoke-gemini`. Then run `accounting` and confirm that the Groq rows are unchanged: one COMMITTED and one UNKNOWN, unbound 0.
4. Only if the Groq operator limits and all evidence are still current, run Phase 2: `.venv-local/bin/python examples/smoke_groq.py --model smoke-gemini --max-tokens 64; print "exit=$?"` and `accounting`. Report the printed lines.

## 19. Owner-reported live results: Gemini and OpenRouter text; smoke-test output budgets

All results in 19.1 are **owner-reported**; they were not observed by the implementer. No inference was run during this task, and no credential, private configuration or quota database was accessed.

### 19.1 Live results (owner-reported)

| Phase | Groq text | Gemini text | OpenRouter text |
|---|---|---|---|
| Status | **PASS** (section 18 context) | **PASS** | **PARTIAL PASS** |
| Model | `openai/gpt-oss-20b` | `gemini-3.5-flash-lite` | `recursive/flint-v1.1:free`, endpoint `recursive/bf16` |
| HTTP / exit | 200 / 0 | 200 / 0 | 200 / 2 |
| Result / finish | `USABLE_TEXT` | `USABLE_TEXT` / `stop` | `COMPLETED_WITHOUT_TEXT` / `length` |
| Tokens (prompt / completion / total) | 107 total | 4 / 9 / 13 | 5 / 64 / 69 |
| Duration | — | 1124 ms | 2612 ms |
| Reservation | `COMMITTED` | `COMMITTED` | `COMMITTED` |

For OpenRouter:
- **Verified:** provider communication, the pinned endpoint, response normalization (an empty truncated response accepted per section 16.6), and quota reconciliation.
- **Usable text:** NOT VERIFIED. All 64 output tokens were consumed without visible text.

Accounting (owner-reported):
- 3 `COMMITTED` reservations, 189 confirmed consumed tokens (107 + 13 + 69).
- 1 earlier Groq `UNKNOWN` reservation, conservatively keeping 98 tokens.
- 0 unbound reservations.
- Existing accounting was preserved across provider additions, consistent with section 18.5.

M06 remains **READY_FOR_REVIEW**. Phases 4–7 (tools, streaming, routing, billing comparison) are NOT VERIFIED.

### 19.2 Bounded output budgets in the owner examples

| Example | Default | Explicit maximum |
|---|---|---|
| `examples/smoke_groq.py` (basic text) | 16 | 256 (was 64) |
| `examples/openai_stream.py` (streaming) | 64 | 256 (was fixed at 64) |
| `examples/openai_tool_agent.py` (agent, each of 2 requests) | 64 | 1024 (was fixed at 64) |
| `examples/langchain_tool_agent.py` (agent, each of 2 requests) | 64 | 1024 (was fixed at 64) |

- Larger budgets require `--max-tokens N`. The parser accepts only a plain decimal integer from 1 to the maximum (no sign, spaces, underscores or hex). Anything else exits with status 2 before any client is created or any request is sent.
- **Unchanged:** the gateway default `ZEROCOST_MAX_OUTPUT_TOKENS=256`, the request schema bound, the model's `maximum_output_tokens` check (403 `unsafe_request_bounds`, no reservation, no dispatch), quota reservations (estimated input plus N tokens against the local caps), single-attempt transports and every security check.
- A 1024-token agent run therefore also needs the owner to raise `ZEROCOST_MAX_OUTPUT_TOKENS` explicitly and to configure a sufficient model `maximum_output_tokens`. The runbook shows how, and how to revert.
- `maximum_output_tokens` is not part of the target dispatch fingerprint, so raising it does not invalidate a used target's binding.

### 19.3 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 377 passed (368 before; 9 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (97 files) |

New file `tests/unit/test_example_budgets.py` covers, for all four examples:
- the defaults and maxima;
- strict parsing;
- the value actually sent with recording client stubs, for both agent requests;
- refusal of out-of-range values with zero client calls;
- the smoke client's command-line path.

`tests/unit/test_smoke_preparation.py` now uses the new upper bound of 256.

### 19.4 OpenRouter retry (owner decision; 1 request)

Prerequisites:
- `owner-openrouter-model.maximum_output_tokens` is at least 256, within the model's documented maximum; restart if changed.
- `ZEROCOST_MAX_OUTPUT_TOKENS` is unset or at least 256.
- The evidence is current.

```zsh
.venv-local/bin/python examples/smoke_groq.py --model smoke-openrouter --max-tokens 256; print "exit=$?"
accounting
```

PASS requires `exit=0` and `Result: USABLE_TEXT`. Report the output lines; do not retry automatically.

## 20. OpenRouter text retry, Groq tools, and the OpenRouter tool-calling failure

All live results are **owner-reported**. No inference was run during this investigation. No credential, private registry or quota database was accessed.

### 20.1 Owner-reported results

| Test | Result |
|---|---|
| OpenRouter text retry (`recursive/flint-v1.1:free`, endpoint `recursive/bf16`, `max_tokens` 256) | **PASS**: HTTP 200, `USABLE_TEXT`, `stop`, 5/123/128 tokens, 4328 ms, `COMMITTED`, exit 0. OpenRouter usable text is now owner-verified. |
| Groq two-turn tools (`openai/gpt-oss-20b`, `auto`, `max_tokens` 1024) | **PASS**: one `lookup_weather` call; local synthetic result; final answer "Nice is sunny."; 177 and 204 tokens; 2.285 s and 0.448 s; both `COMMITTED`; exit 0. This live-confirms `include_reasoning: false` and the multi-turn fix from section 17 for this path. |
| OpenRouter two-turn tools (`auto`, `max_tokens` 1024) | **FAIL**: the first request returned `502 provider_response`; exit 1; no tool executed; no second turn. OpenRouter tool calling is **NOT VALIDATED**. |

Owner-verified accounting after the failure:
- **OpenRouter:** 2 `COMMITTED` (197 tokens, unchanged), plus 1 new `UNKNOWN` (1462 tokens reserved).
- **OpenRouter local remaining:** 17/20 requests, 18341/20000 tokens, provider RPD 47/50.
- **Global:** 6 `COMMITTED` (698 tokens), 2 `UNKNOWN` (1560 tokens), 0 unbound.
- Groq and Gemini were unchanged. Both `UNKNOWN` reservations are preserved.

### 20.2 Confirmed findings

1. **Which stage failed.** The new reservation is `UNKNOWN`, not `COMMITTED`, so the failure happened inside the OpenRouter adapter, before usage reconciliation. That rules out the post-reconciliation checks: unknown tool name, too many calls, argument size, tool-choice mismatch and JSON output, all of which leave the reservation `COMMITTED`. Only two adapter paths produce `502 provider_response`:
   - an upstream HTTP status other than 200, 401, 403, 429 or 5xx (for example 400 or 404);
   - a 200 response refused by `normalize_response`.
2. **The baseline diagnostics could not tell these two apart**, nor the normalizer's individual rules. Both produced the same public error and the same `UNKNOWN`/`inflight=0` row, and nothing was logged.
3. **Outbound request (offline, mock transport, actual body):**
   - `model`, `messages`, `max_tokens`, `stream: false`, `tools` (as supplied) and `tool_choice: "auto"`;
   - `provider: {only: [<pinned endpoint>], allow_fallbacks: false, require_parameters: true, max_price: 0/0/0}`;
   - no reasoning parameters; exactly one request, no retry.
4. **Retries:** all live examples already disable SDK retries (`max_retries=0` in `openai_tool_agent.py`, `openai_stream.py` and `langchain_tool_agent.py`; the smoke client uses urllib with one attempt). No change was needed.
5. **Public OpenRouter metadata** (`/api/v1/models/recursive/flint-v1.1:free/endpoints`, read today):
   - one endpoint, tag `recursive/bf16`;
   - `supported_parameters` includes `tools`, `reasoning` and `include_reasoning`, but **not `tool_choice`**; a separate `supports_tool_choice` field lists `auto`, `none`, `required` and `function` as true;
   - `max_completion_tokens` is 235929.
6. **OpenRouter documentation:**
   - Reasoning "tokens are included in the response by default if the model decides to output them", in `message.reasoning` and `message.reasoning_details`.
   - Preserving reasoning blocks "is useful specifically for tool calling".
   - The response example shows choice `index`, `logprobs` and `native_finish_reason`, and message `refusal`, `reasoning` and `reasoning_details`. Tool calls are `{id, type, function}`, without `index`.
   - `finish_reason` is one of `tool_calls`, `stop`, `length`, `content_filter`, `error`.
   - With `require_parameters`, the request "won't even be routed" to a provider that does not support the parameters. The status returned in that case is not stated on the pages read, and the error-code page returned 404 to the fetch.

### 20.3 Remaining hypotheses (ranked; root cause NOT ESTABLISHED)

1. **The response carried non-null `reasoning`/`reasoning_details` next to `tool_calls`.** The gateway refuses this by design: opaque metadata cannot be dropped silently across tool turns (sections 16–17). It is supported by the documented default reasoning output, by the endpoint's reasoning parameters, and by the earlier text runs. Those runs used 64 output tokens without visible text, and 123 output tokens to answer "Say hello."; both are consistent with hidden reasoning. The reasoning shape is not observed.
2. **OpenRouter refused routing (400 or 404)** because `tool_choice` is absent from the endpoint's `supported_parameters` while `require_parameters: true`. The earlier text request, which sends no `tool_choice`, succeeded. Whether OpenRouter checks `tool_choice` against `supported_parameters` or against `supports_tool_choice` is not documented.
3. **`finish_reason: "error"`** (an upstream mid-generation error) or a tool-call shape outside the strict schema, such as an extra `index` field, non-JSON arguments or a bad name pattern. These are less likely: the documented tool-call shape matches the gateway schema.

### 20.4 Changes (offline verified)

- **`ProviderResponseError`** now carries local-only fields: `reason` (fixed set), `upstream_status` (an integer from 100 to 599) and `detail`. `detail` is a short lowercase identifier list chosen by the gateway: rejected message field names from an allowlist (`reasoning`, `reasoning_details`, `reasoning_content`, `refusal`, `annotations`, `audio`, else `other`), or a finish-reason code from an allowlist (else `other`). The public HTTP error is unchanged.
- **`normalize_response`** raises a `ResponseShapeError` naming which rule refused the response. The rules themselves are unchanged and nothing that was refused before is accepted now; tests cover the documented OpenRouter shape and every refused variant. The reasons are:
  - `tool_calls_with_provider_metadata`, `invalid_role`, `legacy_function_call`, `invalid_content`;
  - `unsupported_finish_reason`, `too_many_tool_calls`, `missing_content`, `finish_reason_mismatch`;
  - `invalid_identity`, `invalid_usage`, `invalid_tool_call`, `duplicate_tool_call_id`, `unsupported_response_schema`.
- **`http_adapter.py`** (Gemini/OpenRouter) reports these reasons. Other non-200 statuses become `upstream_http_rejection` with the status; JSON decoding failures become `malformed_json`; tool calls without tools in the request become `unexpected_tool_calls`. The status-to-error mapping is unchanged.
- **`litellm_adapter.py`** (Groq) carries the same reasons.
- **`core/service.py`**: the post-reconciliation tool and JSON checks carry `post_check_tool_calls` and `post_check_json_output`. Every `ProviderResponseError` on the registry path emits exactly one WARNING to the `zerocost_gateway.diagnostics` logger, which reaches stderr under uvicorn's logging configuration (tested). The line is JSON with:
  - `event`, `provider`, `target_id` and `reservation_id`;
  - `reason`, `upstream_status` and `detail`;
  - `accounting`: `unknown` or `committed`.

  It never contains bodies, prompts, tool arguments, reasoning text, headers or keys (tested against synthetic markers).
- No validation, accounting, routing, endpoint-pinning, retry or fallback behaviour changed.

### 20.5 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 393 passed (377 before; 16 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (98 files) |

New file `tests/integration/test_openrouter_tool_diagnostics.py`:
- **Documented shape:** a documented tool-call response (null `refusal` and `reasoning`) passes a two-turn OpenAI SDK workflow; both reservations are `COMMITTED`; the exact outbound body and pinned endpoint are checked.
- **Failure classes** (12 cases), each with the public 502 body, exactly one upstream request, the reservation state, and one sanitized log line with the expected reason, status and detail:
  - reasoning next to tool calls;
  - empty `reasoning_details` plus an unknown field;
  - upstream 404 and 400;
  - malformed JSON and a non-list `choices`;
  - `finish_reason` `error` and a finish/tool mismatch;
  - a tool call with `index`, and invalid arguments;
  - invalid usage;
  - a disallowed tool name (`COMMITTED`, `post_check_tool_calls`).
- **Other tests:** error-field sanitization, the same reasons on the Groq path, and stderr delivery.

### 20.6 Next owner-operated diagnostics

No inference:
1. On the OpenRouter **Activity** page, find the failed request (it came after the two text requests). If it appears as a completed generation with output tokens, OpenRouter answered and the gateway refused the answer (hypotheses 1 or 3). If it is absent, or shown as an error without generation, OpenRouter rejected it (hypothesis 2).
2. Read-only timing:
   ```zsh
   /usr/bin/sqlite3 -readonly "$ZEROCOST_QUOTA_DATABASE" "SELECT state, inflight, round(ended-created,1) FROM reservations WHERE target_id='owner-openrouter-target' ORDER BY created;"
   ```
   A routing rejection is typically sub-second; a generation of a tool call usually takes longer. This is indicative only.

**Is a live retest justified?** Only as a single **diagnostic** request with the new code loaded, and only by owner decision. It costs one more OpenRouter request and a new `UNKNOWN` reservation of about 1462 local tokens if it fails again. A blind retry would not fix anything: no root cause has been addressed, and the validation policy is unchanged. If you run it:
```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-openrouter --tool-choice auto --live --max-tokens 256; print "exit=$?"
accounting
```
Then report the exit status and the single `provider_response_rejected` line from the gateway terminal.
- `--max-tokens 256` keeps the default gateway cap; 1024 is not needed to classify the failure.
- `reason=tool_calls_with_provider_metadata` with `detail` containing `reasoning` would confirm hypothesis 1. Possible responses, each an owner decision with its own review and test (none implemented): request reasoning exclusion through OpenRouter's documented `reasoning` parameter; preserve and replay `reasoning_details` across turns; or keep fail-closed and exclude this model from tool use.
- `reason=upstream_http_rejection` with status 404 or 400 would confirm hypothesis 2. A model whose endpoint lists `tool_choice` in `supported_parameters` would then be the conservative choice; `require_parameters` stays as it is.

OpenRouter tool calling remains **NOT VALIDATED** until a real two-turn workflow succeeds. M06 remains READY_FOR_REVIEW.

## 21. OpenRouter tool request: upstream 404 confirmed

All live data in this section is **owner-reported**. No inference was run during this analysis. No credential, private registry or quota database was accessed.

### 21.1 Owner-reported evidence

- **Diagnostic retry** (`recursive/flint-v1.1:free`, endpoint `recursive/bf16`, `tool_choice: auto`, output budget 1024): the gateway logged one line, `{"event": "provider_response_rejected", "provider": "openrouter", "reason": "upstream_http_rejection", "upstream_status": 404, "detail": null, "accounting": "unknown"}`. The client received 502 and the example exited with 1.
- **Before the retry:** OpenRouter Activity showed 2 successful requests, 197 tokens and $0.00 spend, which exactly matches local committed accounting. The original failed tool request lasted 0.3 s.
- **Accounting after the retry:**
  - Global: 6 `COMMITTED` (698 tokens) and 3 `UNKNOWN` (3022 reserved tokens); 0 unbound.
  - OpenRouter: 2 `COMMITTED` (197 tokens) and 2 `UNKNOWN` (2924 reserved tokens); local remaining 16/20 requests and 16879/20000 tokens.
  - All reservations are preserved.

### 21.2 Confirmed findings

1. **OpenRouter rejected the tool request before any generation.** It returned HTTP 404 with no completion. The sanitized event shows it, the request is absent from Activity, and 0.3 s fits a routing decision. Response normalization was not involved, and no tokens were consumed upstream. Locally, both failed attempts stay `UNKNOWN`, which is the conservative and correct outcome for this classification.
2. **The pinned endpoint does not list `tool_choice`.** Its `supported_parameters` includes `tools` but excludes `tool_choice`; its separate `supports_tool_choice` field marks `auto`, `required` and `function` as true. The gateway sends `tool_choice` together with `require_parameters: true`. The earlier text request, which carried neither `tools` nor `tool_choice`, was routed and succeeded.
3. **OpenRouter documentation does not settle equivalence** (pages read today: parameters, tool calling, provider selection, errors and debugging, API overview, chat-completion reference):
   - **No default:** no default is documented for `tool_choice` (the parameters page gives none, unlike for example `parallel_tool_calls`), and no page says that omitting it is equivalent to `"auto"`.
   - **How `require_parameters` filters is not specified:** the provider-selection page says only that with `require_parameters` the request "won't even be routed" to a provider that does not support every parameter specified. It does not say whether `supported_parameters` or `supports_tool_choice` is consulted, and it does not name `tool_choice`.
   - **No documented routing-failure error:** the status and body for this case are not documented. The error code list mentions 503 for "no available model provider that meets your routing requirements", and the provider-selection page mentions 404 for an `only` list that no provider satisfies.
4. **Root cause: probable, not confirmed.** That `tool_choice` triggered the `require_parameters` filter is the most probable explanation, consistent with every observation. Because OpenRouter's response body was neither stored nor logged, this cannot be confirmed without sending a request without `tool_choice`, which would itself be a live request and a behaviour change.

### 21.3 Proposed resolution: no adapter normalization

Removing an explicit `tool_choice: "auto"` when tools are present is **not implemented**, for these reasons:
- OpenRouter does not document that omission is equivalent. OpenAI's API defines `auto` as the default when tools are present, but nothing documents that OpenRouter, or this endpoint, applies the same default.
- It would not make the workflow pass. The second turn of every agent example sends `tool_choice: "none"`, which must be preserved, and is presumably filtered the same way. Required and named selection would be rejected too.
- It would silently change a client-supplied parameter and blur `require_parameters` semantics, which this project uses as a hard routing constraint.

**Recommendation:**
1. Keep `recursive/flint-v1.1:free` **text-only**. Set `tool_calling` and `tool_history` to false (or remove them) for this model before further tool tests.
2. For OpenRouter tool workflows, verify and pin a different free endpoint whose public `supported_parameters` lists **both** `tools` and `tool_choice`. It also needs zero prompt, completion and request pricing, BYOK disabled and no credits. Record the endpoint metadata as evidence, then run one two-turn workflow. This rule has been added to the runbook (Phase 4).
3. Unchanged: `require_parameters: true`, `only: [<pinned endpoint>]`, `allow_fallbacks: false`, `max_price` 0/0/0, the single attempt, and no SDK retries.

### 21.4 Optional diagnostics: not implemented

OpenRouter documents a generic error object `{error: {code, message, metadata?}}`, where `metadata` "contains additional error information such as provider details, the raw error message". Typed `error_type` values are documented only for other cases (moderation, budgets, provider errors), and no structured, allowlistable field is documented for routing rejections. Mapping that metadata would mean interpreting raw upstream content, so it was not implemented. The existing `upstream_status` already identified this case.

### 21.5 Regression coverage

New parametrized test `test_openrouter_tool_choice_is_forwarded_exactly_with_require_parameters`, in `tests/integration/test_openrouter_tool_diagnostics.py`. For `auto`, `none`, `required`, a named function and an omitted `tool_choice`, it checks that:
- the outbound body carries exactly the client's value, or no key when omitted;
- `require_parameters` stays true and fallbacks are off;
- there is a single pinned endpoint and one request.

This guards against a silent future rewrite.

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 398 passed (393 before; 5 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (98 files) |

No application code changed in this step.

### 21.6 Remaining uncertainties

- The exact OpenRouter rejection reason, and whether `tool_choice` alone triggered it, remain unconfirmed (21.2, item 4).
- Whether `supports_tool_choice` or `supported_parameters` governs `require_parameters` is undocumented. Endpoint metadata may change; re-check it on the day of any test.
- OpenRouter tool calling remains **NOT VALIDATED**. Gemini tool workflows, streaming (Phase 5), routing (Phase 6) and the billing comparison (Phase 7) remain NOT VERIFIED. M06 remains READY_FOR_REVIEW.

## 22. OpenRouter reasoning-model tool continuation (Nemotron)

**Status: option A implemented and offline verified. OpenRouter tool calling remains NOT VALIDATED live.** No inference was run. No credential, private registry or quota database was accessed. All `UNKNOWN` reservations are preserved.

### 22.1 Owner-reported evidence

- **New model:** `nvidia/nemotron-3.5-lightning:free`, endpoint `nvidia/nvfp4`, alias `smoke-openrouter-nemotron`. It shares the OpenRouter account, credential and quota scope with Flint; Flint stays text-only.
- **Tool request:** HTTP 200 upstream; the gateway refused it with `{"reason": "tool_calls_with_provider_metadata", "detail": "reasoning,reasoning_details", "upstream_status": 200, "accounting": "unknown"}`. The client received 502 and the example exited with 1. This was intended behaviour.
- **Shared OpenRouter scope:** remaining requests went from 16 to 15; `UNKNOWN` tokens from 2924 to 4386; remaining tokens from 16879 to 15417. Both aliases report identical accounting.
- **Global accounting:** 6 `COMMITTED` (698 tokens), 4 `UNKNOWN` (4484 reserved tokens), 0 unbound.

### 22.2 Documentation findings (read today)

- **OpenRouter reasoning tokens guide** (`/docs/guides/best-practices/reasoning-tokens`):
  - `reasoning.exclude: true`: "The model will still use reasoning, but it won't be returned in the response. The tokens are still billed and count against `max_tokens`". It is honoured on Chat Completions, not on the Responses API.
  - Legacy `include_reasoning: false` is "Equivalent to `reasoning: { exclude: true }`".
  - **Exclusion is therefore not disabling.** Disabling (`effort: "none"`) is documented only for OpenAI reasoning and Grok models, and is not documented for this model.
  - `reasoning_details` types are `reasoning.summary`, `reasoning.encrypted` and `reasoning.text`. "Preserving reasoning blocks is useful specifically for tool calling." The only stated constraint applies *when providing* blocks: "the entire sequence … must match the outputs generated … you cannot rearrange or modify". Whether passing them back is required, and for which models, is not stated.
- **Nemotron endpoint metadata** (`/api/v1/models/nvidia/nemotron-3.5-lightning:free/endpoints`):
  - one endpoint, `nvidia/nvfp4`;
  - `supported_parameters`: `reasoning`, `include_reasoning`, `temperature`, `max_tokens`, `seed`, `top_p`, `tools`, `tool_choice`;
  - `supports_tool_choice`: all four modes true;
  - pricing 0/0; `max_completion_tokens` 65536;
  - no mandatory-reasoning flag; the description says nothing about reasoning controls.
- **NVIDIA model documentation:** no Nemotron 3.5 Lightning model card was found. NVIDIA's reasoning toggle and chat-template handling of prior-turn reasoning are NOT VERIFIED.

### 22.3 Alternatives evaluated

**A. Documented exclusion per verified model (selected).** It is documented by OpenRouter for Chat Completions and is a listed parameter of the pinned endpoint, so `require_parameters: true` stays satisfied. If the endpoint stops supporting `reasoning`, routing fails closed upstream.

Multi-turn semantics:
- With exclusion, the client's tool history contains no reasoning. That is exactly what any OpenAI-compatible client produces anyway, because the gateway never forwards reasoning to clients. It is also the same model as the Groq GPT-OSS path, which is live-verified (section 20).
- OpenRouter does not require reasoning blocks to be replayed for this model; it constrains them only when provided.
- **Residual risk:** quality could differ if the model's provider would have used prior reasoning. This is not documented either way.

**B. Provider-native continuation (not implemented).** The section 16–17 Gemini continuation architecture could be reused, with a bounded HMAC-keyed store bound to principal, target, endpoint, exact prefix and tool-call IDs, plus a TTL, eviction, concurrency and tamper rejection. It would store `reasoning_details` server-side and replay them unmodified to the same target only.

It was not implemented because:
- nothing documents it as required for this model;
- it would retain model reasoning text in gateway memory;
- OpenRouter does not state whether reasoning can be replayed across providers or endpoints;
- it is substantially larger than A.

It remains the right design if a model is documented to *require* replay (for example, models returning `reasoning.encrypted`).

### 22.4 Implementation

- **Registry** (`config/registry.py`): a new optional model field, `openrouter_reasoning: exclude`, defaulting to unset. Any other value, or using it on a non-OpenRouter model, is a configuration error. Nothing is enabled by default and there is no hard-coded model list: the owner sets it only after verifying that the pinned endpoint lists `reasoning`.
- **`http_adapter.py` and `streaming.py`**: when the field is set, the OpenRouter body gains `reasoning: {"exclude": true}`. The adapters accept only a real boolean, and only for OpenRouter. The legacy `include_reasoning` is not sent.
- **`providers/factory.py` and `core/service.py`**: adapters are built from the model's policy.
- **`security/dispatch.py` (`enforce_adapter`)**: the adapter's reasoning policy must exactly match the registry. A mismatch is denied before reservation and dispatch (`zero_cost_policy`).
- **Unchanged:**
  - `normalize_response` still refuses any non-null metadata next to tool calls, so reasoning returned despite exclusion still fails closed;
  - `require_parameters: true`, `only: [pinned endpoint]`, `allow_fallbacks: false`, `max_price` 0/0/0, single attempt, no retries;
  - accounting (provider usage, reasoning tokens included);
  - streaming tool calls stay disabled unless `tool_call_streaming` is asserted;
  - clients cannot send `reasoning`, `include_reasoning` or `provider`.

### 22.5 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 408 passed (398 before; 10 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (99 files) |

New file `tests/integration/test_openrouter_reasoning_exclusion.py` covers:
- strict configuration: OpenRouter only, the value `exclude` only, and adapter argument validation;
- a two-turn OpenAI SDK tool workflow with exclusion, checking both bodies (`reasoning.exclude`, `tool_choice` `auto` then `none`, `require_parameters`, no fallbacks, zero price, one endpoint), that no reasoning appears in history, that usage is kept, and that both reservations are `COMMITTED`;
- reasoning returned despite exclusion: still 502, `UNKNOWN`, no reasoning text in the response;
- the default policy sends no reasoning field (Flint unchanged);
- an adapter/registry policy mismatch in either direction: 403, zero requests, no reservation;
- clients cannot set `reasoning`, `include_reasoning` or `provider`;
- an OpenRouter text stream carries the policy, and tool streaming is refused without an outbound request.

### 22.6 Next owner-operated step (2 requests; owner decision)

1. In `config/gateway.local.yaml`, on the Nemotron model only, add `openrouter_reasoning: exclude`. Re-check that the pinned endpoint's public `supported_parameters` still lists `reasoning`, `tools` and `tool_choice`, and record it. For a 1024-token budget, make sure `maximum_output_tokens` is at least 1024.
2. Run:
   ```zsh
   export ZEROCOST_MAX_OUTPUT_TOKENS=1024; stop_gateway; start_gateway && preflight
   .venv-local/bin/python examples/openai_tool_agent.py --model smoke-openrouter-nemotron --tool-choice auto --live --max-tokens 1024; print "exit=$?"
   accounting
   unset ZEROCOST_MAX_OUTPUT_TOKENS; stop_gateway; start_gateway
   ```
3. Report the printed lines and any `provider_response_rejected` line.
   - **PASS:** exit 0, one `lookup_weather` call, a final answer, and two new `COMMITTED` reservations.
   - `upstream_http_rejection` 404 would mean the endpoint no longer accepts the parameter set.
   - `tool_calls_with_provider_metadata` would mean exclusion was not honoured.
   - `finish_reason: length` without a tool call would mean the reasoning consumed the budget.

Note: with exclusion, the reasoning tokens are still billed at the endpoint's price (0 for this free endpoint) and still count against local quotas.

### 22.7 Remaining limitations

- Whether this model performs equally well without its prior-turn reasoning is undocumented (see A).
- NVIDIA documentation for this exact model was not found.
- Provider-native reasoning replay (B) is not implemented. Models that require replayed reasoning (for example, encrypted reasoning) remain unsupported for tools.
- OpenRouter tool calling, Gemini tool workflows, streaming, routing and the billing comparison remain NOT VERIFIED live. M06 remains READY_FOR_REVIEW.

## 23. Live results and the Gemini streaming finalization failure

Date: 2026-12-04. No live inference was run. No credential, private file or owner quota database was read or modified. No reservation was released. Nothing was staged, committed or pushed, and M07 was not started.

### 23.1 Owner-reported results

| Check | Result | Owner-reported evidence |
|---|---|---|
| OpenRouter Nemotron tool workflow (`smoke-openrouter-nemotron`) | **FAIL / DEFERRED** | `reason: invalid_tool_call`, upstream 200, accounting unknown, client 502, exit 1. Owner decision: OpenRouter tool calling is deferred for v0.1.0; no further OpenRouter tool fix in this task. |
| Shared OpenRouter accounting | **PASS** | Owner-reported. |
| Gemini two-turn tool workflow | **PASS** | `gemini-3.5-flash-lite`, signature policy `required`, `tool_choice` `auto`, budget 1024. Turn 1: 54/16/70 tokens in 0.860 s. Turn 2: 91/8/99 tokens in 1.425 s. Final answer "The weather in Nice is currently sunny.", exit 0, both reservations `COMMITTED`, 169 tokens. |
| Groq text streaming | **PASS** | `openai/gpt-oss-20b`, budget 256, text "Hello!", exit 0, 98 tokens, one new `COMMITTED`, no new `UNKNOWN`. |
| Gemini text streaming (`smoke-gemini`, budget 256) | **FAIL** | "Hello! How can I help you today?", then "Stream failed or was interrupted", exit 1. |

Gemini accounting:
- **Before:** `COMMITTED` 3, `UNKNOWN` 0, 182 confirmed tokens, 19818 remaining local tokens.
- **After:** `COMMITTED` 3, `UNKNOWN` 1 (338 tokens, 82 of them input), 182 confirmed tokens, 19480 remaining local tokens, 16 remaining local requests.
- **Global:** `COMMITTED` 9, `UNKNOWN` 6, 965 confirmed tokens, 6284 tokens reserved in `UNKNOWN`, 0 unbound.

The new `UNKNOWN` reservation is the correct conservative outcome: the stream ended in an error after text was delivered. It is preserved.

### 23.2 Analysis (root cause NOT ESTABLISHED)

- The gateway streams Gemini through the OpenAI-compatible endpoint (`/v1beta/openai/chat/completions`), not native `streamGenerateContent` SSE. Native `finishReason` and `usageMetadata` are therefore never parsed by the gateway; Google translates them upstream.
- The client error proves that the gateway's stream parser raised after forwarding text. Before an error, the sink only emits an SSE `error` event, and the OpenAI SDK raises on that. An upstream stream that met every rule would have ended with `[DONE]` and exit 0. Without `stream_options` (the example sends none), a valid stream lacking usage completes for the client and leaves the reservation `UNKNOWN`. This was not the observed failure.
- Before this task, the parser raised `ProviderUnavailableError` with no detail, so the failing rule could not be identified from existing evidence.
- Google's OpenAI-compatibility page shows a streaming example and a `stream_options.include_usage` example. It does not document:
  - the chunk shapes;
  - whether `usage` is sent on intermediate chunks, on the finish chunk or in a separate final chunk;
  - whether `[DONE]` is sent;
  - whether streamed deltas can carry `extra_content` (thought signatures; reasoning cannot be disabled for Gemini 3 models).
- Candidate causes consistent with "text delivered, then error", all unconfirmed:
  1. `usage` repeated on every chunk (it is accepted only once, with or after the finish);
  2. a delta carrying `extra_content` or another undeclared field;
  3. a chunk after the finish chunk that carries a choice;
  4. a missing `[DONE]`;
  5. `id` or `created` changing between chunks;
  6. an unlisted `finish_reason`.
- No validation rule was relaxed. Accepting any of these shapes without evidence would be a speculative workaround.

### 23.3 Changes (offline verified)

- `providers/streaming.py`: each parser rejection now carries a fixed reason code, and where useful a bounded detail.
  - **Invalid native event:** `invalid_event_framing`, `invalid_event_json`, `invalid_event_schema`, `invalid_event_identity`, `invalid_choices`, `invalid_role`, `invalid_content`, `invalid_tool_call_delta`, `invalid_tool_call`, `content_too_long`, `line_too_long`, `invalid_utf8`.
  - **Undeclared field:** `unexpected_delta_field`. The detail lists the field names, drawn only from a fixed list of known names; anything else becomes `other`.
  - **Missing terminal finish reason:** `missing_finish_reason` (`[DONE]` received without a finish) and `unexpected_eof` (stream closed before a finish).
  - **Missing `[DONE]`:** `missing_done`.
  - **Missing or invalid usage:** `missing_usage`, `invalid_usage`, `duplicate_usage`, `usage_before_finish`.
  - **Invalid ordering:** `event_after_finish`, `event_identity_changed` (detail `id` or `created`), `unsupported_finish_reason` (detail from a fixed allowlist, otherwise `other`), `empty_stream`.
  - **Transport:** `transport_interrupted` (after at least one event), `transport_error`, `timeout`, `truncated_event`, `invalid_content_type`, `upstream_http_status`, `upstream_http_rejection`.
- `core/service.py`: on a streaming failure, the gateway writes one line to `zerocost_gateway.diagnostics` (WARNING, stderr).
  - The line is `{"event": "provider_stream_failed", ...}`. It contains provider, target ID, reservation ID, `reason`, `detail`, upstream status, public error `code`, `accounting`, the count of data events received and whether content had already reached the client.
  - Client cancellation is logged with reason `client_cancelled` and then re-raised unchanged.
  - It never contains SSE bodies, prompts, response text, reasoning, tool arguments, signatures, headers or keys.
- Unchanged:
  - the public error (still `provider_unavailable` in an SSE `error` event, with no internal reason exposed);
  - accounting (`UNKNOWN`, inflight);
  - no retry and no fallback after streamed output;
  - Groq streaming and the Gemini non-streaming tool continuation.

### 23.4 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 427 passed (408 before; 19 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (100 files) |

New file `tests/integration/test_gemini_stream_diagnostics.py`, using the Gemini target, mocked HTTP and the OpenAI SDK:
- **Valid terminal sequences**, each completed in the SDK with exactly one upstream request, exact usage and one `COMMITTED` reservation:
  - usage on the finish chunk;
  - content and finish in one chunk, then usage in a separate final chunk (`choices: []`);
  - the OpenAI `include_usage` sequence (finish chunk, then a usage-only chunk).
- **A valid stream without usage:** the client completes, the reservation stays `UNKNOWN`, and no usage is fabricated.
- **13 malformed or truncated streams**: missing `[DONE]`, EOF before finish, `[DONE]` without finish, an `extra_content` thought signature in a delta, an event after finish, usage on every chunk, duplicate usage, `created` changing, an unlisted finish reason, invalid usage, invalid JSON, a truncated event and invalid framing. For each:
  - the SDK raises;
  - there was one upstream request;
  - the reservation is `UNKNOWN` with inflight 1;
  - exactly one `provider_stream_failed` line carries the expected reason and detail;
  - the line contains no text, signature, prompt, key or `Bearer`.
- **Transport interruption after text:** `transport_interrupted`, `UNKNOWN`, no retry, and the exception message is not logged.
- **Public SSE stream:** text, then the `provider_unavailable` error event, no `[DONE]`, and no internal reason or detail.
- Existing Groq streaming, Gemini continuation and stream tests pass unchanged.

### 23.5 Remaining uncertainties

- The exact Gemini terminal sequence is unknown until the diagnostic line is observed live. A parser change, if any, will be proposed only once the owner reports the exact `reason` and `detail`.
- Without `stream_options.include_usage`, Gemini may omit usage. If so, even a correct stream would end `UNKNOWN` rather than `COMMITTED`. This needs a live observation; the example does not request usage.
- Gemini streaming is **NOT VALIDATED**. M06 remains READY_FOR_REVIEW.

### 23.6 Next owner-operated step (1 request)

```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python examples/openai_stream.py --model smoke-gemini --max-tokens 256 --live; print "exit=$?"
accounting
```

Report the printed lines, the exit code, the accounting delta and the `provider_stream_failed` line from the gateway terminal, if one appears. Expect one more `UNKNOWN` reservation of about 338 tokens if the stream fails again. Do not retry automatically.

## 24. Gemini streaming metadata compatibility

Date: 2026-12-04. No live inference was run. No credential, private file or owner quota database was read or modified. No reservation was released. Nothing was staged, committed or pushed, and M07 was not started.

### 24.1 Confirmed finding (owner-reported live diagnostic)

The §23.6 retest logged:

```json
{"accounting": "unknown", "code": "provider_unavailable", "content_delivered": true, "detail": "extra_content", "event": "provider_stream_failed", "events": 2, "provider": "gemini", "reason": "unexpected_delta_field", "target_id": "owner-gemini-target", "upstream_status": null}
```

- **Root cause (confirmed):** the second Gemini stream event carried an `extra_content` field in its delta. The generic stream validator accepts only `role`, `content` and `tool_calls` and rejects anything else.
- The visible text ("Hello! How can I help you today?") had already been delivered. The client then received the error event and exited 1.
- **Not confirmed:** the nested structure. Values are never logged, and the diagnostic lists field names only.
- Gemini accounting after the retest:
  - `COMMITTED` 3;
  - `UNKNOWN` 2, holding 676 reserved tokens;
  - 182 confirmed tokens;
  - 19142 remaining local tokens and 15 remaining local requests.
- Global accounting: `COMMITTED` 9, `UNKNOWN` 7, 965 confirmed tokens, 6622 tokens reserved in `UNKNOWN`, 0 unbound.
- All historical reservations are preserved.

### 24.2 Documentation basis (read today)

- **Google Cloud, OpenAI compatibility overview.** Gemini-specific fields travel in an `extra_content` container as `"extra_content": {"google": {...}}`. Under `google`, three keys are documented:
  - `thought`: a boolean that marks a part as a thought;
  - `thought_signature`: an opaque signature value;
  - `parts`: tool messages only.
- **Google Cloud, thought signatures:**
  - The only concrete Chat Completions example places `extra_content.google.thought_signature` on a `tool_calls[]` entry.
  - Signatures may appear in any part, including text. When streaming, a signature "might be returned in a part with empty text content". Clients should parse until `finish_reason`.
  - For non-function-call parts, returning the signature "is recommended … but omitting it won't cause an error"; the API "does not strictly enforce validation" for them.
  - Signatures have no fixed size limit and must be treated as opaque.
- **Google AI Studio, OpenAI compatibility page:** says Gemini 3 supports thought signatures in Chat Completions. It does not show a streaming `extra_content` example.
- **googleapis/python-genai#2868** (third-party report, not documentation): shows `extra_content.google.thought_signature` on a streamed `delta.tool_calls[]` entry, then `[DONE]`. With `include_usage`, it shows usage on every chunk.
- **Not documented:** delta-level `extra_content` on a streamed text chunk. It is consistent with the live diagnostic and with the documented "signature in an empty-text part" behaviour, but the exact live shape remains inferred.

### 24.3 Supported metadata schema

The metadata is accepted only when **all** of these hold:
1. The provider is `gemini`.
2. The request does not use tools: no `tools` and no tool history (`request.uses_tools()` is false).
3. The field sits on the choice `delta`, not on a tool call.
4. Its value is exactly `{"google": {"thought_signature": <string>}}`:
   - no other key at either level;
   - the string is non-empty, at most 16384 characters (`MAX_GEMINI_SIGNATURE_CHARS`, the same bound as native M06.1 signatures), and not one of the documented dummy validator-bypass values.

A delta whose `extra_content` is `null` is treated like any other `null` field and ignored, as before.

### 24.4 Exact normalization behaviour

- **Accepted metadata:** in `StreamingProvider._consume`, after the existing `null` filtering, `_check_gemini_text_metadata` validates the value. `extra_content` is then removed from the delta before the generic checks, and every existing rule still applies to the remaining fields. The signature is discarded: it is never forwarded to the client, stored, logged or returned upstream.
- **Metadata-only deltas** (with `content: ""` or no content) are forwarded as an empty delta. **Metadata on the finish chunk** is accepted with the finish.
- **Refused metadata:** any other shape on a Gemini text stream fails with `invalid_provider_metadata`. The detail is one of:
  - `extra_content`: not an object, or empty;
  - `google`: not an object, or empty;
  - `thought`, `parts`: documented but unsupported keys;
  - `other`: unknown key names;
  - `thought_signature`: wrong type, empty, oversized, nested or a dummy value.

  The details are structural codes only. Values are never logged.
- **Unchanged rejections:**
  - for Groq, OpenRouter or a Gemini request with tools, `extra_content` is still refused with `unexpected_delta_field` / `extra_content`;
  - `extra_content` on a tool-call entry still fails tool-call validation.
- **Bounds:** `thought: true` is refused, so thought text is never treated as answer text. Size and depth are bounded by the exact schema, by the signature length limit and, before parsing, by the existing per-line limit (`line_too_long`).

### 24.5 Security invariants (preserved)

- Strict tool-call validation is unchanged. Metadata cannot hide a tool call: a text-only request that receives `tool_calls`, with or without metadata, fails with `invalid_tool_call_delta`.
- Gemini tool streaming stays unsupported: 400 before any outbound request.
- The Gemini native tool continuation and M06.1 signature handling are untouched; non-streaming code is unchanged.
- Target and provider binding (`enforce_adapter`) and the outbound request body are unchanged.
- Every generic SSE rule is unchanged: framing, identity (`id` and `created`), finish-reason allowlist, usage ordering and duplicates, `[DONE]`, no event after finish, content bounds. No finish reason or usage is fabricated.
- No retries and no fallback. Failures stay `UNKNOWN` with inflight 1. Client output and logs never contain metadata.

### 24.6 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 463 passed (427 before; 36 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (101 files) |

New file `tests/integration/test_gemini_stream_metadata.py`. Each item below maps to one of the 12 coverage items the owner requested:
- **(1, 3) Text and metadata in one delta; (2) metadata-only deltas,** with empty text or no text; **(4) terminal deltas with metadata,** including text, metadata and finish in one chunk, then a separate usage chunk; and a `null` metadata value.
  - Each runs without and with `include_usage`.
  - **(9, 10)** Each completes in the OpenAI SDK with one upstream request, exact usage (9/10/19), one `COMMITTED` reservation and no diagnostics.
- **(12) Raw client SSE stream:** text, then `[DONE]`; no signature, `extra_content`, `thought_signature` or `google` string.
- **(5, 6) 15 refused structures**, each `UNKNOWN` with no retry, no `[DONE]`, a structural detail, and no signature in the client output or logs:
  - a string, empty or list `extra_content`;
  - a sibling key;
  - a non-object or empty `google`;
  - `thought` (`true`, and `false` alone);
  - `parts`;
  - an unknown key;
  - an integer, empty, dummy, oversized or 64-level nested signature.
- **(6)** A 2 MB signature is refused by the line limit before parsing.
- **(7)** Identical metadata from Groq is still refused with `unexpected_delta_field` / `extra_content`.
- **(8) Metadata with unexpected tool calls:** delta-level metadata next to `tool_calls`, and metadata on the tool-call entry. Both fail with `invalid_tool_call_delta`, and the tool name never reaches the client.
- **Ordering:** metadata after the finish fails with `event_after_finish`. Metadata does not replace a missing finish (`missing_finish_reason`).
- **Tools:** Gemini tool streaming is still a 400 with zero upstream requests and no reservation.
- **(11) Interruption after a metadata chunk:** `transport_interrupted`, `UNKNOWN`, no signature in the client output or logs.

In `tests/integration/test_gemini_stream_diagnostics.py`, the failure case that used a valid signature (expected `unexpected_delta_field`) now uses an unknown wrapper key and expects `invalid_provider_metadata` / `other`. This reflects the intended behaviour change. Its assertions were not weakened, and the helpers now accept a provider. Groq streaming, Gemini continuation and all other tests pass unchanged.

### 24.7 Remaining uncertainty

- The live nested shape is inferred from the documentation, not observed. If Gemini sends any other structure (for example `thought`, or extra keys), the retest fails closed with `invalid_provider_metadata` and a structural detail. That would be the evidence for the next decision.
- Whether Gemini sends usage without `stream_options.include_usage` is unknown. If it doesn't, a successful stream ends with the client exiting 0 but the reservation `UNKNOWN` (no usage is fabricated).
- With `include_usage`, the third-party report shows usage on every chunk. That would still fail with `usage_before_finish`. This was not changed without live evidence.
- Gemini streaming is **NOT VALIDATED**. M06 remains READY_FOR_REVIEW.

### 24.8 Next owner-operated step (1 request)

```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python examples/openai_stream.py --model smoke-gemini --max-tokens 256 --live; print "exit=$?"
accounting
```

- **PASS:** streamed text, exit 0, no `provider_stream_failed` line, and one new `COMMITTED` Gemini reservation with no new `UNKNOWN`.
- **Exit 0 but a new `UNKNOWN` reservation:** Gemini did not send usage (see 24.7). Record this as PARTIAL.
- **Otherwise:** report the `provider_stream_failed` line. Do not retry.

## 25. Gemini streaming usage accounting

Date: 2026-12-04. No live inference was run. No credential, private file or owner quota database was read or modified. No reservation was released. Nothing was staged, committed or pushed, and M07 was not started.

### 25.1 Owner-reported result: PARTIAL PASS

The §24.8 retest:
- **Run:** `gemini-3.5-flash-lite`, budget 256, response "Hello! How can I help you today?", exit 0, no `provider_stream_failed` line.
- **Verdict:** the metadata normalization works for the observed live stream.
- **Gemini accounting:** `UNKNOWN` went from 2 to 3 (676 → 1014 reserved tokens). `COMMITTED` stayed at 3, with 182 confirmed tokens, 18804 remaining local tokens and 15 → 14 remaining local requests.
- **Global accounting:** `COMMITTED` 9, `UNKNOWN` 8, 965 confirmed tokens, 6960 tokens reserved in `UNKNOWN`, 0 unbound.
- Historical reservations are preserved.

A completed stream that stays `UNKNOWN` means the parser saw a valid finish and `[DONE]` but no `usage`. Without `include_usage`, a missing usage is not a fault. The gateway records `UNKNOWN` and fabricates nothing.

### 25.2 Request-path findings

1. **Client.** The OpenAI SDK supports `stream_options={"include_usage": True}`, but `examples/openai_stream.py` never sends it.
2. **Gateway acceptance.** `StreamOptions.include_usage` is accepted only with `stream: true`, and only when `stream_usage` is asserted in both the upstream and gateway capability sections (`security/dispatch.py`). Otherwise the request is refused with a 400 before dispatch.
3. **Forwarding.** Before this change, `providers/streaming.py` added `"stream_options": {"include_usage": true}` upstream only when the client had asked.
4. **Google support.** Google's OpenAI-compatibility page (AI Studio) shows streaming with `stream_options={'include_usage': True}` and reads `chunk.usage`. It does not document where usage arrives: on the final chunk, on a separate chunk, or on every chunk.
5. **Independent request.** None: the gateway's own accounting depended on the client's preference.
   - Groq commits without `stream_options` because it already sends final usage (owner-observed §23.1).
   - The live Gemini result shows Gemini does not.

### 25.3 Change (offline verified)

`providers/streaming.py`: for the `gemini` provider only, the gateway always sends `"stream_options": {"include_usage": true}` upstream. The two concerns are now separate:
- **Upstream accounting:** Gemini is always asked for usage.
- **Client-facing usage:** unchanged. A usage chunk reaches the client only when the client sent `include_usage`, which still requires the `stream_usage` capability. A missing usage is a stream fault (`missing_usage`) only when the client asked for it. When only the gateway asked, a missing usage leaves the reservation `UNKNOWN` with no error and nothing fabricated.

Unchanged:
- usage validation: integer and non-negative values, at most one usage object, accepted only with or after the finish (§23.3);
- Groq and OpenRouter outbound bodies, so OpenRouter `require_parameters` is not affected;
- no retries;
- the M06.1 non-streaming paths.

Cumulative or per-chunk usage (seen only in the third-party report googleapis/python-genai#2868) is **not** accepted.

### 25.4 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 481 passed (463 before; 18 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (102 files) |
| Mutation check: the change reverted | the new tests fail (2 failed), then the change was restored |

New file `tests/integration/test_gemini_stream_usage.py`:
- **Exact Gemini outbound body:** `model`, `messages`, `max_tokens`, `stream` and `stream_options.include_usage` only.
- **A client without `stream_options`:**
  - the raw stream ends with `[DONE]`;
  - no usage chunk or provider metadata reaches the client;
  - the reservation is `COMMITTED` with exactly 19 tokens;
  - no diagnostics.
- **OpenAI SDK, without and with `include_usage`:**
  - the stream completes;
  - usage is delivered only when requested, with exact values 9/10/19;
  - one `COMMITTED` reservation;
  - one upstream request.
- **Usage requested by the gateway but absent:** the client completes, the reservation is `UNKNOWN` (inflight 0), nothing is consumed and there is no diagnostic.
- **Usage requested by the client but absent:** still fails with `missing_usage` and `UNKNOWN`.
- **Invalid usage is still rejected,** with and without the client option, each with one request, `UNKNOWN` and the exact reason:
  - usage on every chunk (`usage_before_finish`);
  - duplicate usage;
  - a float or negative value, or a non-object (`invalid_usage`).
- **Groq and OpenRouter:** no `stream_options` unless the client asks; forwarded when it does; both `COMMITTED`.

### 25.5 Remaining uncertainty

Google does not document where streamed usage arrives. The next live request settles it:
- **Usage on the final or a separate terminal chunk:** `COMMITTED`. PASS.
- **Usage on every chunk, as in the third-party report:** the stream now fails after text with `usage_before_finish`, exit 1, `UNKNOWN`. The same request previously ended exit 0, also `UNKNOWN`, so the accounting outcome is the same and the change fails closed. Accepting cumulative usage would need this live evidence plus a documented or verifiable rule for which value is final. It is not implemented.
- **Still no usage:** exit 0 and `UNKNOWN`. The parameter is not honoured on this endpoint.

Gemini streaming stays **PARTIAL** (text PASS, accounting NOT VERIFIED). M06 remains READY_FOR_REVIEW.

### 25.6 Next owner-operated step (1 request)

No registry change is needed: the example client still does not send `stream_options`, so this checks that the gateway collects usage on its own.

```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python examples/openai_stream.py --model smoke-gemini --max-tokens 256 --live; print "exit=$?"
accounting
```

Report the printed lines, the exit code, the Gemini and global accounting deltas, and any `provider_stream_failed` line.

| Outcome | Meaning |
|---|---|
| Exit 0, one new Gemini `COMMITTED`, no new `UNKNOWN`, no diagnostic line | PASS |
| Exit 1 with `reason: usage_before_finish` | Gemini sends usage on every chunk; next step to be decided on that evidence |
| Exit 0, one new `UNKNOWN` | Usage still absent; the parameter is not honoured |
| Any other `provider_stream_failed` reason | Report the line |

Do not retry automatically.

## 26. Live results and virtual-model client compatibility

Date: 2026-12-04. No live inference was run. No credential, private file or owner quota database was read or modified. No reservation was released. Nothing was staged, committed or pushed, and M07 was not started.

### 26.1 Owner-reported results

| Check | Result | Owner-reported evidence |
|---|---|---|
| Gemini text streaming | **DEFERRED** (v0.1.0) | After §25, the stream failed with `usage_before_finish`, 1 event, no content delivered, accounting unknown. Gemini sends usage before the finish event, with unknown cumulative semantics. Gemini streaming is disabled locally. No further streaming fix for v0.1.0. |
| OpenRouter Flint streaming | **DEFERRED** | `unexpected_delta_field`, detail `reasoning,reasoning_details`, 1 event, no content delivered, accounting unknown, exit 1. Flint streaming is disabled locally. No further OpenRouter fix. |
| Groq streamed tool call (`smoke-groq`, budget 256) | **PASS** | Reconstructed `lookup` with `{}`, exit 0, one new `COMMITTED`, 174 tokens, no new `UNKNOWN`. Validates streamed tool-call reconstruction only, not a full streaming agent loop. |
| Virtual routing (`smoke-auto`, profile `smoke-balanced`, `balanced`, 1 attempt) | **PARTIAL PASS** | See below. |

Virtual routing details:
- **Inspection:** Groq 0.665 (rank 1), Gemini 0.560, OpenRouter 0.500; predicted `smoke-groq`. `smoke-auto` is listed in `/v1/models`.
- **Live request:** budget 256, HTTP 200. The client reported `malformed_gateway_response` and exited 1.
- **Groq accounting:** `COMMITTED` 5 → 6, confirmed tokens 760 → 863. `UNKNOWN` unchanged; other providers unchanged.

Global accounting: `COMMITTED` 11, `UNKNOWN` 10, 1242 confirmed tokens, 7636 tokens reserved in `UNKNOWN`, 0 unbound. All historical reservations are preserved.

### 26.2 Confirmed root cause (offline reproduction)

The gateway behaved as designed. The example client's response check was too strict for virtual aliases.

- **Gateway:** `CompletionService.complete` → `_virtual_complete` sends the request under the selected candidate's `public_alias`, and `_response(selected, result)` writes that alias to `model`.
- **Client:** `examples/smoke_groq.py` required `payload["model"] == <requested alias>`, so every successful virtual response was rejected *after* it had been accounted.
- **Reproduction:** `test_virtual_smoke_end_to_end_with_the_real_gateway_response` feeds the real service's serialized response for `smoke-auto` into the unchanged strict path. It gets `malformed_gateway_response` with exit 1, while the reservation is `COMMITTED` on the Groq scope: exactly the owner-observed result.
- **Not observed:** the live response's `model` value itself (only status and accounting were). The match is offline-confirmed.

### 26.3 API response contract (existing; unchanged)

- **Physical request:** `model` is the requested physical public alias.
- **Virtual request:** `model` is the **selected physical public alias**.
- `model` is never the virtual alias, a target ID, a provider or external model ID, or any credential reference.
  - `test_response_model_contract_for_physical_and_virtual_aliases` checks this with target IDs that differ from their aliases.
  - The provider model ID appears only in the upstream request body.
- A follow-up turn with tool history must use the physical alias: the gateway refuses tool history on a virtual alias with `unsupported_capability`, before any outbound request. Gemini continuation binding stays server-side and per target.

No gateway code changed in this section.

### 26.4 Client changes

**`examples/smoke_groq.py`:**
- New repeatable `--allow-resolved ALIAS` (also `main(..., allowed_resolved=...)`).
  - Values must match `[a-z0-9][a-z0-9._-]{0,63}`, so a `/` (provider model IDs) is refused before any request.
  - The allowlist may not contain `--model`.
- **Without an allowlist:** the response alias must equal `--model` (unchanged and strict).
- **With one:** the response alias must be a string, differ from `--model`, and be in the allowlist. Otherwise the client reports `malformed_gateway_response` and does not print the value.
- All other response checks are unchanged.
- Output now prints `Requested model:` and `Resolved model:` (formerly `Model:`).

**`examples/openai_tool_agent.py`:**
- **Same rules** and the same `--allow-resolved` option. Before this change, the first response's `model` was used for turn two without any check.
- **Turn one:** after the existing tool-call checks, the returned alias is validated. If it is not allowed, the agent exits with "Unexpected resolved model alias; not continuing" before turn two.
- **Turn two:** sent to the validated physical alias. The final response must name exactly that alias.
- **Output:** prints `Requested model:` and `Resolved model:`.
- This complements, and does not replace, the gateway's own authorization and continuation binding.

`examples/langchain_tool_agent.py` has the same pattern (it continues on `response_metadata["model_name"]` without an allowlist). It was reviewed but not changed, because the scope named the OpenAI agent only.

### 26.5 Regression results

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 505 passed (481 before; 24 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (103 files) |

New file `tests/integration/test_virtual_client_compat.py` (real `CompletionService`, mocked upstream HTTP):
- **Response contract:**
  - physical and virtual requests return `smoke-groq`, never `smoke-auto`, `g-one` or a provider model ID;
  - one upstream request per call;
  - accounting is on the selected target's scope only.
- **Virtual smoke, end to end:**
  - the real response is rejected by the strict client (live failure reproduced);
  - it is accepted with `--allow-resolved`, with `--max-tokens 256` sent;
  - both model lines and the usage are printed.
- **Smoke alias matrix (11 cases):**
  - physical exact match accepted;
  - other alias, virtual alias, target ID, provider IDs, `null` and list rejected;
  - an unauthorized physical alias rejected;
  - rejected values are never printed.
- **Allowlist arguments:** `/`, spaces or empty values are refused before any request, as is an allowlist containing `--model`. A malformed response is still rejected with an allowlist.
- **Virtual agent, end to end** (the example's OpenAI client bound to the real service):
  - turn one goes to `smoke-auto` and turn two to `smoke-groq`;
  - both turns hit the Groq endpoint only, both are `COMMITTED` on the Groq scope.
- **Agent with no allowlist, or a selected alias not allowed:** it stops after turn one, with exactly one upstream request.
- **Physical agent:** exact alias kept on both turns.
- **Agent allowlist containing `--model`:** refused, with no request.
- **Gateway:** tool history on a virtual alias is still refused with no outbound request and no reservation.
- **Unchanged:** existing smoke, budget, Gemini continuation, routing and streaming tests pass.

### 26.6 Remaining notes

- **D2's target choice:** a virtual tool request only considers tool-asserted targets, so D2 may differ from the text prediction. The allowlist should list only targets you accept for tools.
- **OpenRouter:** Nemotron tools and Flint streaming are deferred, so `smoke-openrouter` is left out of the D2 allowlist.
- **Status:** routing remains PARTIAL until the owner retest. M06 remains READY_FOR_REVIEW.

### 26.7 Next owner-operated steps

Virtual text (1 request):

```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-auto --owner-local
.venv-local/bin/python examples/smoke_groq.py --model smoke-auto --max-tokens 256 --allow-resolved smoke-groq --allow-resolved smoke-gemini --allow-resolved smoke-openrouter; print "exit=$?"
accounting
```

**Pass:** exit 0, `Requested model: smoke-auto`, `Resolved model:` equal to the `inspect` prediction (`smoke-groq`), and one new `COMMITTED` on that provider only.

Virtual agent (2 requests):

```zsh
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-auto --tool-choice auto --live --max-tokens 256 --allow-resolved smoke-groq --allow-resolved smoke-gemini; print "exit=$?"
accounting
```

**Pass:**
- exit 0;
- `Resolved model:` is `smoke-groq` or `smoke-gemini`;
- one `lookup_weather` call and a final answer;
- two new `COMMITTED` reservations, both on the resolved provider.

If the alias check fails, the client stops after one request; report the line. Do not retry automatically.

## 27. M06.2 — Evidence renewal, final hardening and live-validation closure

Date: 2026-12-04. **Status: READY_FOR_REVIEW.** No live inference was run. No credential, private registry or owner quota database was read or modified. No reservation was deleted, released or reset, and no usage was fabricated. Nothing was staged, committed or pushed, and M07 was not started. The live campaign is closed; no further live request is proposed.

### 27.1 Final owner-reported live evidence

| Run | Result | Owner-reported evidence |
|---|---|---|
| D1 virtual text (`smoke-auto`) | **PASS** | Predicted `smoke-groq`, resolved `smoke-groq`, HTTP 200, `USABLE_TEXT`, finish `stop`, 74/65/139 tokens, 2861 ms, exit 0. One new `COMMITTED`, no new `UNKNOWN`. |
| D2 virtual agent (`smoke-auto`) | **PASS** | Resolved `smoke-groq`. Turn 1: `lookup_weather`, 135/42/177 tokens, 1185 ms. Local synthetic result "Nice is sunny." Turn 2: pinned to `smoke-groq`, 168/28/196 tokens, 1019 ms. Final "Nice is sunny.", exit 0. Two new `COMMITTED`, no provider switch, no new `UNKNOWN`. Validates virtual agent continuation on Groq only. Virtual selection of Gemini followed by native continuation was **not** exercised live. |
| D3 local quota exhaustion (separate registry and database) | **PASS** | See below. |

D3 setup: artificial Groq limit of 1 request per 86400 s, a priority-only profile, 1 provider attempt, rate-limit fallback disabled.
- **Request 1:** `smoke-route` → `smoke-groq`, HTTP 200, 126 tokens, 2118 ms.
- **Inspection:** Groq `quota_exhausted` (0 remaining), Gemini eligible, predicted `smoke-gemini`.
- **Request 2:** `smoke-route` → `smoke-gemini`, HTTP 200, 13 tokens, 1207 ms.
- **Request 3:** direct `smoke-groq` → HTTP 429 `local_quota_exhausted`, exit 1 (expected), no reservation.
- **Routing database:** `COMMITTED` 2, `UNKNOWN` 0, unbound 0, 139 confirmed tokens.
- This demonstrates **pre-dispatch quota-aware selection**, not upstream HTTP 429 fallback.
- The separate database was a bounded test fixture. It is not a mechanism for resetting or multiplying production quota budgets.

### 27.2 Final combined local accounting (owner-reported, both databases)

| Provider | COMMITTED | UNKNOWN | Consumed tokens | UNKNOWN tokens (reserved) |
|---|---:|---:|---:|---:|
| Groq | 10 | 1 | 1501 | 98 |
| Gemini | 4 | 4 | 195 | 1352 |
| OpenRouter (Flint + Nemotron, shared account quota) | 2 | 5 | 197 | 6186 |
| **Total** | **16** | **10** | **1893** | **7636** |

There are 26 reservations in total and 0 unbound. UNKNOWN amounts are conservative reservations, not verified upstream consumption.

### 27.3 Dashboard and billing observations

The evidence comes in three kinds. Only the third is a fact this project independently verified.

| Kind | Observation |
|---|---|
| **Owner attestation** | No payment method was added and no paid plan was activated at any provider. Groq Free and Gemini Free Tier are owner-attested. Groq and Gemini billing statements were not independently inspected. Delayed billing observations remain possible. |
| **Dashboard evidence (owner screenshots, rounded)** | Groq, 2026-12-04: about 1.1K input, 412 output, about 1.5K total tokens; request count not visible; earlier usage on 2026-12-03 UTC. Gemini: 8 requests, 169 input, 78 output, 247 total tokens, 100% success, no API error data. OpenRouter: 5 requests, 892 tokens, USD 0.00 spend, USD 0.00 per million tokens blended, 0% cache hits. |
| **Independently verified here** | Only local offline behaviour, through the test suite and the Docker probe. No provider account, dashboard or invoice was accessed by this project. |

Interpretation, recorded without reconciliation:
- The Gemini dashboard request count (8) equals the local Gemini reservations (4 + 4).
- The Gemini dashboard reports 52 tokens more than locally confirmed consumption (247 vs 195).
- OpenRouter reports 695 tokens more than locally confirmed (892 vs 197).
- The two OpenRouter requests missing from the dashboard *may* be the two HTTP 404 rejections; this is **not** established.
- Aggregated dashboard figures are **not** used to settle any individual `UNKNOWN` reservation, and no per-request reconciliation is claimed.

### 27.4 Root cause of the evidence-renewal blocker

- Schema v3 (M05) kept two pins per enforced limit:
  - `definitions.signature`: scope, metric, window, basis;
  - `policy_revisions.signature`: SHA-256 of **every** `QuotaLimit` field, including the operator evidence `verified_at`, `expires_at` and `source_reference`.
- Once a reservation referenced a limit, `_definitions` refused any pin change with `active_limit_modified`. M05_SECURITY.md documented this as intended ("a later change to a pinned … dates … fails closed").
- Expiry is enforced separately: `QuotaManager.policies` refuses `limit_evidence_not_current` outside `verified_at <= now < expires_at`.
- So expired evidence on a used limit could not be renewed. The new dates changed the pin, and the limit stayed blocked until a manual database migration.
- Target fingerprints (`binding_for`) and `target_revisions` never contained evidence dates. Target verification evidence and model pricing dates were therefore already renewable; only quota-limit evidence was affected.

### 27.5 Fingerprint design: before and after

| Item | Before (v3) | After (v4) |
|---|---|---|
| `definitions.signature` | scope, metric, window, basis | unchanged |
| `policy_revisions.signature` | all fields, evidence included | **enforcement identity** (`format = 2`): every `QuotaLimit` field except `verified_at`, `expires_at`, `source_reference`, plus `evidence_dated` (whether the limit carries dates). Kept: `id`, `scope_id`, `metric`, `capacity`, `window` (type, duration, anchor, timezone), `accounting_basis`, `source` kind, `enabled`, `allow_estimates`. |
| Evidence | inside the policy pin | **new `evidence_revisions`**: `verified_at`, `expires_at`, SHA-256 of `source_reference` (the raw reference is not stored) |
| `scope_revisions` (limit membership per scope) | pinned | unchanged |
| `target_revisions` (target fingerprint and scope set) | pinned | unchanged |

Rules for a used limit (`entries` references it):
- **Enforcement identity:** any change fails with `active_limit_modified`, exactly as before. That includes capacity, window, basis, metric, scope, source kind, `allow_estimates`, and removing dates (which would drop expiry checks).
- **Evidence:** may change only with a **strictly newer** `verified_at`.
  - Older evidence fails with `limit_evidence_regressed`. A stale process or replayed record cannot keep running after a renewal.
  - The same `verified_at` with a different expiry or reference fails with `limit_evidence_not_reverified`. Validity cannot be extended without re-verification.
- **Future-dated evidence** is never recorded, so a typo cannot lock the owner out. Dispatch still refuses it (`limit_evidence_not_current`).
- **Unchanged:** expiry checks at dispatch, model validation of dates (aware, paired, `expires_at > verified_at`, a reference for non-local sources), the Zero Cost Guard, target evidence, pricing checks and bound dispatch.
- **Renewal cannot authorize a new provider, account, credential, model or endpoint.** Those are covered by the guard, the target fingerprint and `target_revisions`, which are unchanged.
- **Unused limits:** pins are still replaced freely (M06-V behaviour).

### 27.6 Migration design and safety guarantees

1. **Schema step** (`QuotaRepository.__init__`, under the existing file lock and one `BEGIN IMMEDIATE` transaction):
   - creates `evidence_revisions`;
   - adds `policy_revisions.format INTEGER NOT NULL DEFAULT 1`, so existing rows are marked legacy;
   - sets `user_version = 4`.

   It is additive only: no row is updated or deleted. Any failure rolls the whole transaction back. Versions above 4 are refused (`QuotaPersistenceError`). Re-running is a no-op.
2. **Pin conversion** (inside the normal startup, reserve or dispatch write transaction): a legacy pin is converted to `format = 2` **only** if the current configuration reproduces its stored legacy hash exactly. That proves the configuration is the one that produced it, so conversion loses nothing. Its evidence is then recorded.
   - **Used limit that does not match:** fails closed with `legacy_pin_mismatch`. The legacy hash cannot tell a renewal from a capacity change. A definition change is still reported as `active_limit_modified`.
   - **Unused legacy pin:** replaced, as before.
   - **One failure rolls back all conversions** in that transaction.
   - **Unknown `format` value:** fails with `unsupported_pin_format`.
3. **Read-only inspection** (`quotas status`, `routing inspect --owner-local`) works on an unmigrated v3 database. It compares legacy hashes and writes nothing.
4. **Preserved:**
   - reservation IDs, states (`COMMITTED`, `UNKNOWN`), inflight markers, reserved and consumed amounts;
   - logical request, target and fingerprint bindings;
   - scope and target revisions, cooldowns, target cooldowns and window timestamps.

   Stored fingerprints are never overwritten from configuration without that exact-match proof.

### 27.7 Migration limitations

- If the owner edits evidence (or anything else) **before** the first v4 start, used limits fail with `legacy_pin_mismatch`. The previous configuration must be restored for one start, so the pins can migrate, before the renewed values are applied (see 27.13).
- If the previous configuration cannot be reproduced exactly, the pins cannot be migrated safely. The gateway stays fail-closed. A reviewed manual migration would then be needed, using the owner's backup and private records; it is not automated.
- Pins for currently disabled limits are converted only when they are next enabled and used with the matching configuration.
- The legacy hash depends on the pydantic JSON serialization of the same `QuotaLimit` model. It was verified against the committed v3 algorithm (`git show HEAD:src/zerocost_gateway/quotas/repository.py`) in this environment.

### 27.8 UNKNOWN reservation lifecycle (audit result)

Verified offline (`tests/integration/test_unknown_lifecycle.py` and `test_quota_evidence_renewal.py`):
- **Charging:** an `UNKNOWN` reservation is charged its full reserved amount against every limit it entered, in each window that contains it. A concurrent slot stays held while `inflight = 1`.
- **Not released by:** evidence renewal, restart (initialization, recovery and cleanup), or a migration.
- **Window expiry** frees only the windows that no longer contain it; a longer window still charges it. The concurrent slot has no window and is freed only by the documented manual marker clear.
- **Manual recovery** (M05_SECURITY.md step 5) remains owner-only, explicit and narrow. It clears only `inflight` on a matching `UNKNOWN` row, keeps the request and token entries and the reservation, and a second application matches nothing.
- **No path imports aggregate usage:** no API or CLI accepts dashboard data, and usage is recorded only from a provider response to that request.
- **Finding: historical retention is bounded by design.**
  - `cleanup` (run at startup and on each reservation) permanently deletes finalized reservations, `UNKNOWN` included, once they are older than the longest configured window (3 days for windows without a duration).
  - Only in-flight concurrent `UNKNOWN` rows are kept.
  - The quota database is therefore **enforcement state, not an audit archive**. The campaign's 26 reservations will be pruned as their windows pass.
  - This is pre-existing M03 behaviour. It was not changed, since no new subsystem was authorized. The owner must keep an offline backup as the audit record (27.13).

### 27.9 LangChain example hardening

`examples/langchain_tool_agent.py` now follows the same contract as `openai_tool_agent.py`:
- `--allow-resolved` (repeatable; public aliases only; `/` refused; may not contain `--model`);
- exact match for a physical `--model`, and an explicitly allowed *different* physical alias for a virtual one;
- the alias is validated **before** the local tool result is produced;
- the continuation is pinned to the validated physical alias, so tool history never goes to a virtual alias;
- the final response must name exactly that alias;
- rejected values are never printed;
- `max_retries=0` (unchanged);
- the output prints `Requested model:` and `Resolved model:` (formerly `Selected model:`).

### 27.10 Validated capability matrix (v0.1.0 candidate)

| Target | Capability | Status |
|---|---|---|
| Groq (`openai/gpt-oss-20b`) | Text completion | LIVE PASS |
| | Non-streaming tool agent (two turns) | LIVE PASS |
| | Text streaming | LIVE PASS |
| | Streamed tool-call reconstruction | LIVE PASS |
| | Complete streaming agent loop | not live validated |
| Gemini (`gemini-3.5-flash-lite`) | Text completion | LIVE PASS |
| | Native non-streaming tool continuation | LIVE PASS |
| | Text streaming | DEFERRED (usage before finish; disabled locally) |
| | Tool streaming | unsupported |
| OpenRouter Flint | Text completion | LIVE PASS |
| | Tool calling | DEFERRED |
| | Streaming | DEFERRED (reasoning delta fields; disabled locally) |
| OpenRouter Nemotron | Tool calling | DEFERRED (`invalid_tool_call`) |
| | Usable text completion | not independently validated live; **not a release target** |
| Virtual routing | Text selection | LIVE PASS |
| | Agent selection and physical continuation on Groq | LIVE PASS |
| | Local quota exhaustion → Gemini | LIVE PASS |
| | Direct request denial before dispatch | LIVE PASS |
| | Upstream rate-limit (429) fallback | offline only |

Unchanged limitations:
- Evidence and quota scopes are owner-attested.
- Local counters are not provider truth.
- The Gemini continuation store is process-local, so a restart loses pending continuations.
- Virtual Gemini selection followed by native continuation was not exercised live.

### 27.11 Live-validation status against the original criteria

LIVE_VALIDATION.md Phase 7 required "**no `UNKNOWN`**". The campaign **did not meet** that criterion: there are 10 `UNKNOWN` reservations (7636 reserved tokens). Each traces to a recorded failure:
- Groq reasoning truncation (§16);
- Gemini stream faults (§23–§26);
- OpenRouter 404, tool and stream rejections (§20–§26).

The original criterion is left unchanged. The campaign is recorded as **COMPLETED WITH DOCUMENTED LIMITATIONS AND CONSERVATIVE ACCOUNTING**, not as an unconditional PASS.

**Proposed v0.1.0 acceptance decision, for owner review only:**

- **Accept for v0.1.0, scoped to:**
  - Groq text, non-streaming tools, text streaming and streamed tool-call reconstruction;
  - Gemini text and native non-streaming tool continuation;
  - OpenRouter Flint text;
  - virtual text and agent routing with physical pinning;
  - pre-dispatch quota-aware selection and denial;
  - the security and accounting invariants.
- **Deferred (disabled or unadvertised):** Gemini text streaming; OpenRouter tool calling (Flint and Nemotron); OpenRouter streaming; Nemotron as a target; complete streaming agent loops; upstream 429 fallback (offline only); virtual Gemini selection with native continuation.
- **Accepted risks:**
  - 10 `UNKNOWN` reservations stay conservatively charged until their windows pass. The dashboard token excess (Gemini +52, OpenRouter +695) is unreconciled.
  - Billing for Groq and Gemini is owner-attested only, and delayed billing remains possible.
  - Quota database retention is bounded, so audit history depends on owner backups.
  - Evidence, scopes and limits are owner assertions.
  - The Gemini continuation store is process-local.

The owner alone decides whether M06 (and M06.1, M06.2) are VALIDATED.

### 27.12 Verification

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 555 passed (505 before; 50 new) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (105 files) |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS (schema v4; bound reservation, persistence across container replacement, enforcement with zero provider calls on denial) |
| Concurrency tests (`-k concurrent`), run 3 times | PASS each run |
| Mutation: evidence fields put back into the enforcement identity | 12 renewal tests fail; the change was restored |

New and changed tests:
- **`tests/integration/test_quota_evidence_renewal.py` (33)** covers the owner's 14 requirements:
  - renewal keeps consumption;
  - expired evidence denies;
  - fresh evidence restores eligibility;
  - repeated renewals never replenish;
  - `UNKNOWN` and cooldowns survive renewal and restart;
  - capacity, window, basis, metric, scope, source kind and `allow_estimates` stay frozen, and so does date removal;
  - adding a limit to a used scope is refused;
  - regressed, extended and same-time-new-reference evidence is refused;
  - a stale process is refused after renewal;
  - future-dated evidence is not recorded and causes no lock-in;
  - invalid dates are refused by the model;
  - concurrent renewal and reservations never exceed capacity;
  - v3 → v4 migration with full preservation, idempotence, `legacy_pin_mismatch` and the owner procedure, partial-conversion rollback, schema-failure rollback, concurrent migration, refusal of a newer schema and an unknown format, and read-only inspection of v3;
  - at service level: expired quota evidence sends no upstream request until renewed, and renewed quota evidence does not bypass expired target evidence (403, no request).
- **`tests/integration/test_unknown_lifecycle.py` (5):** lifecycle audit (27.8).
- **`tests/integration/test_virtual_client_compat.py` (+12):** LangChain physical and virtual workflows, seven rejected-alias cases with no second request, the final-alias check, and argument validation.
- **Updated assertions (intentional; not weakened):**
  - `user_version == 3` → `4` in `test_quotas.py`, `test_security_m05.py` and `scripts/docker_probe.py`;
  - in `test_quota_incremental_providers.py`, the case "forward `verified_at` change is refused" became "older `verified_at` is refused (`limit_evidence_regressed`)". Forward renewal is now intended and covered in the new file.

### 27.13 Owner-operated migration and evidence renewal (no inference)

Run this once, when convenient. Stop every gateway process first.

1. Back up each database as the audit record. This is a read-only source with a consistent copy, and it never modifies the original:
   ```zsh
   stop_gateway
   for db in data/m06v-smoke.sqlite3 data/m06v-routing.sqlite3; do
     .venv-local/bin/python - "$db" <<'PY'
   import datetime, pathlib, sqlite3, sys
   src = pathlib.Path(sys.argv[1]).resolve()
   dst = src.with_name(f"{src.stem}.pre-m062-{datetime.datetime.now():%Y%m%dT%H%M%S}.sqlite3")
   with sqlite3.connect(src.as_uri() + "?mode=ro", uri=True) as s, sqlite3.connect(dst) as d:
       s.backup(d)
   print("backup:", dst)
   PY
   done
   ```
   Keep the backups outside the repository's tracked files (`data/` is ignored). They are the durable audit history (27.8).
2. Migrate with the **unchanged** configuration, the one used during the campaign. Do not edit any quota limit yet.
   ```zsh
   export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3
   start_gateway && preflight && stop_gateway
   .venv-local/bin/python - <<'PY'
   import os, pathlib, sqlite3
   p = pathlib.Path(os.environ["ZEROCOST_QUOTA_DATABASE"]).resolve()
   with sqlite3.connect(p.as_uri() + "?mode=ro", uri=True) as c:
       print("schema", c.execute("PRAGMA user_version").fetchone()[0])
       print("pin formats", c.execute("SELECT format, count(*) FROM policy_revisions GROUP BY 1").fetchall())
   PY
   ```
   Expect `schema 4`, and pins of enabled limits at format 2. If startup fails with `legacy_pin_mismatch`, a limit differs from the campaign configuration: restore it and retry. Do not delete or edit the database.
3. Renew evidence only after re-verifying each provider console today. For each expired limit in `config/gateway.local.yaml`:
   - set `verified_at` to the actual verification time (never in the future);
   - set a matching `expires_at`;
   - optionally set a new `source_reference`.

   Do **not** change `capacity`, `window`, `metric`, `accounting_basis`, `scope_id`, `source` or `allow_estimates`. Renew target `verification_evidence` and model `pricing_verified_at` the same way if they have expired.
4. Validate offline and inspect (no inference):
   ```zsh
   .venv-local/bin/python -c 'import os; from zerocost_gateway.config.registry import load_config; print("enabled:", load_config(os.environ["ZEROCOST_REGISTRY_FILE"]).list_public_models())'
   start_gateway && preflight
   .venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-auto --owner-local
   accounting
   stop_gateway
   ```
   Expect the same reservation and consumed totals as before the renewal, apart from rows pruned because their windows passed (still present in the backup).

The routing-test database (`data/m06v-routing.sqlite3`) needs no migration unless reused; back it up only.

### 27.14 Remaining release blockers

None in code. Owner decisions remain:
1. accept or reject the scoped v0.1.0 decision (27.11);
2. perform the migration and renewal procedure before the next live use (27.13);
3. keep the audit backup, given bounded retention (27.8).

M06, M06.1 and M06.2 remain **READY_FOR_REVIEW**.

## 28. Final acceptance and consolidation

Date: 2026-12-04. No live inference was run. No credential, private configuration or owner database was read or modified. Nothing was staged, committed or pushed, and M07 was not started.

### 28.1 Owner decision

The owner accepts the scoped v0.1.0 capability matrix proposed in §27.10–§27.11:

| Milestone | Final status (owner decision, 2026-12-04) |
|---|---|
| M06 — Agent Compatibility | **VALIDATED (scoped)** |
| M06.1 — Gemini native tool continuation | **VALIDATED (scoped)** |
| M06.2 — Evidence renewal and final hardening | **VALIDATED** |

The original live acceptance criterion, LIVE_VALIDATION.md Phase 7 ("no `UNKNOWN`"), is **preserved unchanged** and was **not met**: 10 `UNKNOWN` reservations (7636 reserved tokens). The owner explicitly accepts the narrower release scope with the documented limitations. These statuses claim none of the following:
- unconditional provider compatibility;
- exact per-request or dashboard reconciliation;
- guaranteed zero cost.

OpenRouter Nemotron is **not** a validated release target. No release example, configuration template or user document advertises it: a repository search shows it only in this report's dated record.

### 28.2 Final owner-operated verification (owner-reported; no inference)

| Check | Result | Owner-reported evidence |
|---|---|---|
| Audit backups (SQLite backup API) | **PASS** | Main campaign backup: integrity ok, `COMMITTED` 14, `UNKNOWN` 10. Routing backup: integrity ok, `COMMITTED` 2, `UNKNOWN` 0. All 26 historical reservations are preserved in local, Git-ignored backups. |
| Real v3 → v4 migration (main database, unchanged campaign configuration) | **PASS** | Schema 3 → 4. Integrity ok. Pin formats `[(2, 15)]`. `COMMITTED` 14, `UNKNOWN` 10. Confirmed 1754 tokens; `UNKNOWN` 7636 reserved tokens; 0 unbound. Startup and public model discovery succeeded. The routing-test database stays archived at v3. |
| Real evidence renewal | **PASS** | Pricing, quotas, endpoints and billing conditions were re-verified. Renewed: 9 quota-limit attestations, 4 verification-evidence records, 4 model pricing timestamps. Verified at 2026-12-04T03:07:19+00:00, expires 2026-12-05T02:07:19+00:00. Enforcement configuration unchanged. Startup and preflight succeeded. |
| Routing inspection after renewal | **PASS** | Groq eligible (0.605), Gemini eligible (0.560), OpenRouter Flint eligible (0.500); predicted `smoke-groq`. |
| Accounting after renewal | **PASS** | Unchanged: `COMMITTED` 14, `UNKNOWN` 10, 1754 confirmed tokens, 7636 `UNKNOWN` reserved tokens, 0 unbound. All long-window accounting is unchanged. |

Local budgets remaining after renewal:

| Scope | Requests | Tokens |
|---|---:|---:|
| Groq | 10/20 | 18527 |
| Gemini | 13/20 | 18466 |
| OpenRouter (shared) | 13/20 | 13617 |

Consistency checks:
- The main database's 1754 confirmed tokens plus the routing database's 139 make the 1893 in §27.2.
- The 14 + 2 `COMMITTED` reservations make 16.

Bounded operational retention is accepted. A separate, privacy-conscious audit history and a configurable retention policy are added to the **M08** backlog (ROADMAP.md) and are not implemented now.

### 28.3 Retained limitations and deferred capabilities

**Deferred (disabled or unadvertised):**
- Gemini text streaming;
- OpenRouter tool calling (Flint and Nemotron) and OpenRouter streaming;
- Nemotron as a release target;
- complete streaming agent loops;
- live upstream 429 fallback (offline only);
- virtual Gemini selection followed by native continuation.

**Accepted risks:**
- 10 `UNKNOWN` reservations stay conservatively charged until their windows pass.
- The dashboard token excess is unreconciled (Gemini +52, OpenRouter +695).
- Groq and Gemini billing is owner-attested only, and delayed billing remains possible.
- Evidence, quota scopes and limits are owner assertions. Local counters are not provider truth.
- The Gemini continuation store is process-local.
- The operational database is not an audit archive; audit history relies on owner backups.
- All clients of one gateway instance form a single trust domain (one gateway key).
- The renewed evidence expires at 2026-12-05T02:07:19Z. Live use after that needs a fresh owner verification and renewal (LIVE_VALIDATION.md, "Renewing quota evidence").

### 28.4 Consolidation verification

| Command | Result |
|---|---|
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 555 passed |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (105 files) |
| `docker compose config --quiet` | PASS |
| `git diff --check 9a58e2835985403da4e0d1fe8a9614783cb633e7` | PASS (no whitespace errors) |
| `sh scripts/validate_docker.sh` | PASS in §27.12; no runtime or schema change since |

Repository hygiene (tracked and non-ignored untracked files only; Git-ignored private files were not opened):
- No SQLite database, audit backup, private registry, `.env` file other than `.env.example`, key or log file is tracked or pending.
- These paths are confirmed Git-ignored: `config/*.local.yaml`, `.env.local`, `.env.owner-local`, `data/*.sqlite3` (including `*.pre-m062-*` backups), `secrets/`, `.venv-local/`.
- No home-directory path and no provider-key pattern appears in the diff since the baseline or in the untracked files.
- Earlier milestone reports (M00–M06, handover) still cite generic `/private/tmp` tool-cache paths from their recorded commands. They contain no user data and were left as historical record.
- An editor buffer `docs/ui` was seen during this session. It does not exist on disk and is not tracked.

Diff since baseline `9a58e2835985403da4e0d1fe8a9614783cb633e7`:
- **Tracked files:** 30 modified. This covers the source (providers, service, errors, quota repository and manager, dispatch, registry), the examples, `scripts/docker_probe.py`, tests and docs.
- **New untracked files:** 13, all reviewed: 1 source module (`providers/groq_reasoning.py`) and 12 test files.
- §12 of this report and §§16–28 itemize them.
