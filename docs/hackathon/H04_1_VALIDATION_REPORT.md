# H04.1 — Pre-Live Dispatch and Accounting Corrections

| Item | Value |
| --- | --- |
| Status | **VALIDATED** (owner, 2026-12-08, within the documented offline validation scope; the limitations remain: no dedicated container-level F1 scenario, internet-connected namespace isolation unverified, no new live provider capability, residual image vulnerabilities) |
| Branch | `hackathon-readiness`, on top of the H04 commit `151f7a2` (`test(h04): validate hardened container agent execution`) |
| Date | 2026-12-08 |
| Scope | F1 correction (production code, narrow), F3 analysis, F2 analysis, H05 stage 0. Offline only |
| Live inference | None. Synthetic transports, synthetic ledgers and synthetic credentials only |
| Owner data | Not read, not modified, not migrated. No private configuration opened |
| Commit | `fix(h04.1): release reservations on proven pre-dispatch rejection` on `hackathon-readiness` (local commit authorized by the owner at H04.1 closure; not pushed) |

**Labels used in this report:**
- **OFFLINE:** in-process tests against the real gateway with synthetic transports.
- **OBSERVED (container):** measured on the rebuilt image.
- **NOT VERIFIED:** not tested; the reason is stated.

**Files changed (uncommitted):**

| File | Change |
| --- | --- |
| [`src/zerocost_gateway/providers/litellm_adapter.py`](../../src/zerocost_gateway/providers/litellm_adapter.py) | New `authorize_outbound` preflight and `AuthorizedOutbound` digests. The outbound check is extracted unchanged into `_outbound_authorized`. `complete` accepts the authorization and enforces byte-identity |
| [`src/zerocost_gateway/core/service.py`](../../src/zerocost_gateway/core/service.py) | Calls the preflight before the durable `dispatch`, and passes the authorization to `complete` |
| [`src/zerocost_gateway/domain/errors.py`](../../src/zerocost_gateway/domain/errors.py) | New `ZeroCostPolicyError` reason `outbound_request_denied` |
| [`tests/integration/test_outbound_preflight_h041.py`](../../tests/integration/test_outbound_preflight_h041.py) | 23 F1/F3 regression tests |
| [`tests/integration/test_startup_idempotence_h041.py`](../../tests/integration/test_startup_idempotence_h041.py) | F2 regression test |
| [`tests/container_rehearsal/run_rehearsal.sh`](../../tests/container_rehearsal/run_rehearsal.sh) | Test-harness fix: the tracked-file sentinel scan now searches for the run's exact values (section 10) |
| [`docs/M05_SECURITY.md`](../M05_SECURITY.md), [`docs/ARCHITECTURE.md`](../ARCHITECTURE.md) | One sentence each on the preflight |
| [`docs/hackathon/H05_CANARY_PLAN.md`](H05_CANARY_PLAN.md) | Stage 0 and the H04.1 stop condition |
| [`docs/ROADMAP.md`](../ROADMAP.md), [`CLAUDE.md`](../../CLAUDE.md) | Status |

No new dependency, no schema migration, no change to production defaults, and no new provider or model.

## 1. H04 consolidation commit

H04 was marked **VALIDATED** within its offline container rehearsal scope in the H04 report, the ROADMAP and `CLAUDE.md`, and H04.1 IN_PROGRESS. The documented limitations were kept:
- internet-connected namespace isolation is an H05 stage 0 check;
- no x86-64 build;
- no new provider capability validated live;
- residual image vulnerabilities documented.

The owner authorized a local commit, created as:
- `151f7a2` — `test(h04): validate hardened container agent execution`, 14 files, on `hackathon-readiness`.

These checks ran on the staged content first, chained with `&&`; all PASS:
- the blocking privacy gate (clean);
- gitleaks on the staged tree (only the known `curl-auth-header` example in `M07_1_VALIDATION_REPORT.md:183`);
- `git diff --cached --check`;
- Ruff check and format;
- the full suite with all locked groups (1482 passed).

Nothing was pushed or merged. `main` and `v0.1.0` are untouched.

## 2. F1 root cause and state-transition analysis

**Ledger state machine** (unchanged):
- `reserve` → RESERVED.
- `dispatch` → DISPATCHED (`inflight=1`).
- `finish` → COMMITTED, or UNKNOWN (with or without the slot).
- `release` → RELEASED, **only from RESERVED**.
- Recovery: DISPATCHED orphans → UNKNOWN (slot held); expired RESERVED → EXPIRED.

There is no DISPATCHED → RELEASED transition, and H04.1 adds none.

**Lifecycle of a Groq request before H04.1** (`CompletionService._execute` and `_execute_reserved`):

| Step | Where | Ledger state | Network I/O possible |
| --- | --- | --- | --- |
| 1. Request validation, policy, capabilities (`enforce_registry`, `enforce_adapter`, `enforce_capabilities`) | service | none | no |
| 2. Quota reservation | `manager.reserve` | RESERVED | no |
| 3. Recheck, cooldown check, credential resolution, recheck | service | RESERVED | no |
| 4. Durable DISPATCHED transition | `repository.dispatch` | **DISPATCHED** | no |
| 5. Recheck | service | DISPATCHED | no |
| 6. Provider request construction **and LiteLLM transformation** | inside `litellm.acompletion`, called by `LiteLLMProvider.complete` | DISPATCHED | no |
| 7. **Outbound authorization** (exact endpoint, headers and fields) | `SingleAttemptHandler.post` | DISPATCHED | no: refused **before** `http_client.post` |
| 8. Actual transport invocation | `http_client.post` → `BoundedTransport` | DISPATCHED | **yes** |
| 9. Response reconciliation | `repository.finish` | COMMITTED or UNKNOWN | — |

**Root cause.**
- For a Groq model that LiteLLM's bundled map does not list as supporting response schemas, step 6 rewrites `response_format: json_schema` into a forced tool call (section 6).
- Step 7 correctly refuses the rewritten request, so no byte is sent. But the refusal happens **after** the durable step 4.
- The refusal surfaced as `RuntimeError("Provider request denied")`, wrapped by LiteLLM. The adapter mapped it to `ProviderUnavailableError`, and the service then called `finish(unknown=True, inflight=True)`.
- The reservation became UNKNOWN with its concurrency slot held indefinitely.

The accounting was conservative (no cost, no fallback), but capacity was blocked although **no provider request was attempted**.

**Correction.** Deterministic request construction and outbound authorization moved before the durable transition:
1. **Preflight while RESERVED** (new step 3b). `LiteLLMProvider.authorize_outbound` runs the same LiteLLM transformation with a handler that has **no HTTP client and no transport object** (`PreflightHandler`, which deliberately does not initialize its base class).
   - The handler captures the first send attempt and applies the same outbound check, `_outbound_authorized`, extracted unchanged from the old handler.
   - It returns `AuthorizedOutbound`: the URL and SHA-256 digests of the exact body and headers. No body, header or key is retained.
2. **Refusal.** On a refusal, a second send attempt, or no capture, the preflight raises `ZeroCostPolicyError("outbound_request_denied")`.
   - The service's existing pre-dispatch `except BaseException` path calls `repository.release`: **RESERVED → RELEASED**, slot freed, audit event `reservation_released` / `released_before_dispatch`.
   - The client receives 403 `zero_cost_policy`.
   - In virtual routing, an undispatched `ZeroCostPolicyError` already moves to the next candidate, so nothing new is introduced there.
3. **Final check at the actual dispatch boundary** (step 7, kept).
   - `complete` re-runs LiteLLM and the full outbound check.
   - It also requires the URL, body bytes and headers to be **byte-identical** to the preflight authorization.
   - Any difference refuses the send. Because DISPATCHED is already durable at that point, such a refusal stays UNKNOWN: there is no valid transition to release it, and none is added.
   - This path is reachable only if LiteLLM's transformation were non-deterministic. Tests show it is deterministic for identical inputs.
4. **No time-of-check/time-of-use gap.**
   - The request fingerprint is rechecked after dispatch (existing).
   - The bytes sent must equal the authorized digest.
   - The credential is part of the header digest.

**Why the preflight's refusal is authoritative proof that nothing was sent.** No transport, client or socket object exists during the preflight. The handler is a new object without `client` or `http_client`, so any send path would fail before reaching a socket.

The proof is structural. It is never inferred from an exception type, an HTTP status, a timeout or a missing response. Every refusal after DISPATCHED, every transport error and every timeout stays UNKNOWN, exactly as before.

**What was not changed:**
- no generic UNKNOWN refund;
- no automatic slot release;
- no new state or transition;
- no schema change;
- historical reservations untouched.

The other adapters (HTTPX for Gemini and OpenRouter, Gemini native, streaming) build their bodies directly from the validated request. None of them has an outbound refusal after dispatch, so none needs a preflight.

## 3. Actual production changes

`git diff --stat` for `src/`: 3 files, +242 / −115 lines, most of them a move of the existing code into helpers.

- **`litellm_adapter.py`:**
  - `_load_litellm()`: the existing LiteLLM hardening (environment, callbacks, telemetry, loggers) moved into one helper used by both phases. Unchanged.
  - `_kwargs()`: the existing call arguments, moved. Unchanged.
  - `_outbound_authorized()`: the existing check, moved. Unchanged: endpoint, header allowlist, bearer, field allowlist, model, messages, `max_tokens`, `stream`, sampling, tools, `tool_choice`, `parallel_tool_calls`, `response_format`, and the fixed reasoning controls.
  - New: `authorize_outbound()`, `AuthorizedOutbound` (digests only) and `_PreflightComplete` (internal sentinel).
  - `complete(..., authorized=None)`: the old behaviour plus the byte-identity check when an authorization is given.
- **`service.py`:** the preflight between the second recheck and the deadline check that precedes `dispatch`; `complete` receives the authorization. 15 lines.
- **`errors.py`:** one allowed reason.

No production default, limit, timeout, retry setting or dependency changed. LiteLLM still runs with `num_retries=0` and `max_retries=0`, and no unrestricted parameter forwarding was enabled.

## 4. Proof of zero transport invocations for safely released reservations

Every test below counts the synthetic transport's actual invocations: the scripted model's `bodies` list, or a counting `MockTransport`. OFFLINE, all PASS.

| Test | Transport invocations | Ledger |
| --- | --- | --- |
| Original failure reproduced (preflight disabled by patching the service's adapter check): 2 rewritten requests, then a text request | **0** | 2 UNKNOWN, 2 slots held; the 3rd request is refused 429 `local_quota_exhausted` (the H04 observation) |
| Rewritten request refused before dispatch | **0** | 1 RELEASED, 0 slots held; slot and request capacity fully available again |
| Two rejections under a concurrency cap of 2, then an authorized request | **1** (the authorized one) | 2 RELEASED, 1 COMMITTED, 0 slots |
| Preflight called directly, with a transport that fails the test if touched (supported and unsupported model) | **0** | — |
| Authorization reused with a changed request or a changed credential | **0** (refused at the dispatch boundary) | — |
| Cancellation during the preflight | **0** | 1 RELEASED, 0 slots |
| Virtual alias `[unsupported, supported]` | **1** (second candidate only) | `g-one` RELEASED, `g-two` COMMITTED |
| Documented public model `groq/llama-3.1-8b-instant` with `json_schema` | **0** | 1 RELEASED |
| Process killed after the preflight, before DISPATCHED (real child process, SIGKILL) | **0** | RESERVED; after restart still RESERVED (expires with its lease, never charged as usage); the new request is the only send |

## 5. Accounting, audit and concurrency results

**Ambiguous outcomes keep conservative accounting** (OFFLINE, all PASS):

| Case | Transport invocations | Result | Ledger |
| --- | --- | --- | --- |
| Provider timeout after dispatch | 1 | 504 `provider_timeout` | UNKNOWN, slot held |
| HTTP 500 | 1 | 503 `provider_unavailable` | UNKNOWN, slot held |
| Malformed upstream response | 1 | 502 `provider_response` | UNKNOWN, slot released (response received: existing rule) |
| Transport `RemoteProtocolError` | 1 | 503 | UNKNOWN, slot held |
| Transport `ConnectError` (**not** treated as proof of no send) | 1 | 503 | UNKNOWN, slot held |
| Cancellation during dispatch (hanging upstream) | 1 | cancelled | UNKNOWN, slot held |

**Process interruption around the durable DISPATCHED boundary.** A real child gateway process with the real LiteLLM adapter was killed with SIGKILL. A new service in the parent then admitted one request, which runs recovery.

| Kill point | Sent | After kill | After restart |
| --- | --- | --- | --- |
| After the preflight, before `dispatch` | 0 | RESERVED | RESERVED (lease expiry) |
| After `dispatch` committed, before sending | 0 | DISPATCHED | **UNKNOWN, slot held** (no proof once durable: conservative) |
| Inside the transport | 1 | DISPATCHED | UNKNOWN, slot held |

In every case, the request after the restart was the only new send: nothing was retried. The existing M08.4 crash-recovery tests also pass unchanged.

**Concurrency.** 6 rewritten and 4 text requests ran together under a cap of 2:
- every rewritten request was refused or quota-limited, and none was sent;
- RELEASED equals the number of 403 responses;
- COMMITTED equals the number of 200 responses, which equals the transport invocations;
- 0 slots held, and a later request succeeds.

**Audit (ledger v5, synthetic).** The refused request's delivered history is exactly:
1. `reservation_created` (→ RESERVED, `admitted`);
2. `reservation_released` (RESERVED → RELEASED, `released_before_dispatch`).

The release is written in the ledger transaction that releases the reservation (existing outbox mechanism). The authorized request shows created → dispatched → committed.

**Metrics** (process-local) agree with the ledger:
- `zerocost_quota_reservations_total` 3;
- transitions RELEASED 2, DISPATCHED 1, COMMITTED 1, UNKNOWN none;
- `zerocost_provider_attempts_total` exactly 1 (groq, success). A refused preflight is not a provider attempt.

**Existing suites:** security, accounting and recovery suites all pass — 249 tests across:
- `test_security_m05`, `test_litellm_adapter`, `test_security_audit_m09`;
- `test_unknown_lifecycle`, `test_reliability_m08`, `test_audit_m08`, `test_metrics_m08`, `test_quota_api`.

## 6. F3 exact-model compatibility findings

**Inputs:**
- LiteLLM 1.111.1 (locked), bundled model map (`LITELLM_LOCAL_MODEL_COST_MAP=True`, as the gateway sets it).
- Public model IDs only: the two Groq IDs in the repository documentation, plus the H04 synthetic placeholder.
- Bodies captured offline by an intercepting handler; nothing sent. The A1 check also ran inside the new image with the same results.

| Model | `supports_response_schema` | `json_schema` body sent by LiteLLM | `json_object` |
| --- | --- | --- | --- |
| `groq/openai/gpt-oss-20b` | True | **Unchanged**: `response_format` forwarded, `strict: true` kept | unchanged |
| `groq/llama-3.1-8b-instant` | False | **Rewritten** | unchanged |
| any ID absent from the map (for example `groq/synthetic-h04-model`) | False | **Rewritten** | unchanged |

**What the rewrite does** (LiteLLM 1.111.1):
- `response_format` is removed.
- A forced tool is added: `tools: [{type: function, function: {name: "json_tool_call", parameters: <schema>}}]` and `tool_choice: {type: function, function: {name: "json_tool_call"}}`.
- **Nested schemas:** the schema is copied verbatim into `parameters`, with `$defs`, `$ref` and `anyOf` preserved. The gateway already inlines local `$defs` before LiteLLM (H02), so what LiteLLM receives has no `$defs`.
- **Strictness is not preserved:** the forced tool carries no `strict` field.
- **The outgoing request differs from the authorized one:** `response_format` is missing, and `tools` and `tool_choice` are added.
- **This triggered F1:** the outbound check refused the rewrite after DISPATCHED. Since H04.1 it is refused before dispatch, released, and never sent.

**Disposition:**
- **No LiteLLM configuration change was made.**
- The only switches that would stop the rewrite are global changes to LiteLLM's model map (`register_model`) or parameter-forwarding modes. They would assert a capability the gateway has not verified for that model, or forward unchecked parameters. Both are excluded by the H04.1 restrictions.
- For a model the map marks False, `json_schema` is effectively disabled: refused before dispatch, not charged.
- It stays disabled until the exact model's structured-output support is verified **and** the locked LiteLLM map agrees. This is H05 stage 0, check 3.
- The fresh-request workaround (AGENT_GUIDE section 7.3) remains available only where `json_schema_output` is asserted for that model.

Tests (OFFLINE, PASS):
- the map values for the three IDs;
- the exact rewrite (tool name, forced choice, nested schema preserved, `strict` absent);
- `json_object` never rewritten;
- the documented unsupported model refused before dispatch with 0 sends;
- the supported model sends the gateway-authorized strict schema unchanged (no `tools`, no `tool_choice`).

## 7. F2 disposition

**Finding (confirmed).** `zerocost_gateway.main` builds `app = create_app()` at import. `python -m zerocost_gateway.local_server` imports `main` and then builds the app it serves. That is two `build_service` calls per process start, from the same environment.

**Effects examined:**

| Effect | Result |
| --- | --- |
| Duplicate recovery | Runs twice. The second run finds nothing: the first already turned the orphan into UNKNOWN |
| Duplicate quota pruning (cleanup) | Runs twice; the second prunes nothing |
| Limit pinning | Same configuration both times: no change, no `active_limit_modified` |
| Duplicate audit delivery | The audit database is opened and drained twice. The second drain delivers nothing: the delivered history is identical |
| Duplicate background work | None: no thread or task is started at build time |
| Unexpected database changes | One: the ledger's clock high-water mark (`metadata.last_time`) advances on every open. It only moves forward (M08.4 clock-rollback protection) |
| Inconsistent application state | The first service (its metrics, Gemini continuation store and routing statistics) is never served and is discarded. Uvicorn serves only the second |
| Protected store | Opened twice only when the cache or RECORD/REPLAY is enabled; not in H05 |

**Test.** [`test_startup_idempotence_h041.py`](../../tests/integration/test_startup_idempotence_h041.py) starts from a synthetic ledger with an orphaned DISPATCHED reservation and auditing enabled:
1. The first `create_app` migrates to v5 and recovers the orphan to UNKNOWN.
2. The second changes no ledger row, no audit outbox or delivered history, and no file, apart from the forward-only clock mark.
3. A third ledger open is also a no-op.

PASS.

**Disposition: deferred** (harmless and idempotent). The H04 `active_limit_modified` symptom came only from the test-only server, which loaded a different registry between the two builds; production builds both from the same environment. Removing the import-time app would be a startup refactor, which H04.1 excludes.

## 8. Gemini guard regression results

- The F1 correction applies only to `LiteLLMProvider` (Groq). Gemini (HTTPX, native continuation) and OpenRouter are unchanged: no preflight, no change to reservation, continuation slot or guard accounting.
- The H04 corrections are kept unchanged in [`config/agent.example.yaml`](../../config/agent.example.yaml):
  - provider-wide guard scope `agent-gemini-guard-scope`;
  - rolling window 1860 s;
  - capacity 240;
  - continuation TTL 1800 s;
  - 256 entries.
- The documented limitations still hold: wall-clock jumps and laptop sleep, configuration drift, more than 16 simultaneous requests. No saturation guarantee is claimed beyond the H04 conditions.
- Tests: `test_gemini_guard_h04.py`, `test_gemini_continuation.py` and `test_gemini_continuation_h01.py`, 48 passed.
- A refusal before dispatch on any provider is RELEASED, so it no longer counts in rolling windows. For Gemini nothing changes, because no Gemini adapter refuses after reservation through this path.

## 9. Final runtime image identity

The production code changed, so the image was rebuilt and every container result below comes from the new image. No H04 image result is reused.

| Item | Value |
| --- | --- |
| Image ID | `sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934` (tag `zcgw-h041:rehearsal`; the image `validate_docker.sh` built and validated, kept with `KEEP_IMAGE=1`) |
| Registry digest | None (local only) |
| Architecture | `linux/arm64` |
| Created | 2026-12-08T10:37:35Z, from this working tree on top of `151f7a2` |
| User | `gateway`, uid 10001, gid 999 |
| Python | 3.12.16; `ssl`: **OpenSSL 3.5.10** 1 Dec 2026; `runtime_supported()` True |
| `cryptography` | 51.0.1, bundled OpenSSL 4.1.1 |
| SQLite | 3.46.1 |
| Distributions | 69 (68 third-party, identical to H04 and to `uv.lock`); LiteLLM 1.111.1 |
| H04.1 code present | `LiteLLMProvider.authorize_outbound` present |

The image ID differs between validation runs because `validate_docker.sh` labels each build with its run ID. The layers come from the same cache.

**Vulnerability evidence, rechecked on this image.**
- **Trivy 0.77.0**, offline on a `docker save` archive. Database `UpdatedAt` 2026-12-07T13:03:22Z, downloaded 2026-12-08T10:44:01Z.
  - Debian 13.8: 0 CRITICAL, 47 HIGH, 64 MEDIUM, 72 LOW, 12 UNKNOWN.
  - HIGH: the same 11 advisories as H04 (ncurses, sqlite, systemd, libacl, util-linux, perl), none with a fixed version.
  - OpenSSL: CVE-2026-95690 (MEDIUM, DTLS) and CVE-2026-121481 (LOW), both `fix_deferred` and assessed non-applicable in H04.
  - Python packages: 0.
- **pip-audit 2.10.1** on the image's 68 third-party packages: "No known vulnerabilities found" (OSV and PyPI).
- No new blocking advisory.

## 10. Full verification results

All checks ran on 2026-12-08, offline except the Trivy database download.

| Check | Command | Result |
| --- | --- | --- |
| Full suite, complete locked groups | `env -i PATH=/usr/bin:/bin <venv>/bin/pytest -q -p no:cacheprovider -rs` | **1,506 passed** (1,482 + 24 new) |
| Full suite, unmodified `.venv-local` | same | 1,497 passed, 9 skipped (LangGraph not installed, as before) |
| Linux, locked, non-root (uid 1000, `python:3.12-slim@sha256:5b5f…`, uv 0.9.26, `--network none`) | `uv lock --check`, `uv sync --locked --all-groups`, `uv run --locked --all-groups pytest -q` | Lock **PASS** ("Resolved 96 packages"); **1,499 passed, 7 skipped** (`test_protected_storage.py:898`, git unavailable in the image) |
| H01–H04 agent compatibility tests | `pytest -q tests/integration/*_h01.py *_h02.py *_h03.py *_h04.py` | 308 passed |
| New H04.1 tests | `pytest -q tests/integration/*_h041.py` | 24 passed |
| Security and accounting regression suites | the 8 suites of section 5 | 249 passed |
| Gemini guard and continuation | section 8 | 48 passed |
| Example smoke tests | `pytest -q tests/integration/test_agent_examples_h03.py` | 26 passed |
| The six agent examples, run directly | `python examples/agents/<name>.py` | exit 0 for all six |
| Docker validation | `sh scripts/validate_docker.sh` (twice; the second with `KEEP_IMAGE=1`) | **PASS**, 15/15 both times |
| Container rehearsal on the new image | `IMAGE=zcgw-h041:rehearsal sh tests/container_rehearsal/run_rehearsal.sh <dir>` | **PASS** (see below) |
| Image vulnerability assessment | Trivy, pip-audit | section 9 |
| Ruff | `ruff check .`, `ruff format --check .` | PASS (208 files) |
| `docker compose config --quiet` | — | PASS |
| `git diff --check` | — | PASS |
| Documentation links | link checker | PASS: 13 files, 127 links, 0 broken |
| Privacy scan (working tree) | scratch script, exits 1 on a match | PASS: 0 matches |
| Credential scan, gitleaks (scratch copy of tracked and new files) | — | 1 finding: the known `curl-auth-header` in `docs/milestones/M07_1_VALIDATION_REPORT.md:183`. Nothing new |

**Container rehearsal on the new image.**
- All production, instrumented and after-restart client checks: PASS.
- 47 upstream requests, all with the right credential.
- Ledger: 0 → 47 COMMITTED → 47 COMMITTED + 1 DISPATCHED after SIGKILL → 48 COMMITTED + 1 UNKNOWN (slot held) after replacement. Integrity ok and WAL mode at every snapshot.
- Unauthorized containers and the published-port route: refused.
- Sentinel scans: 0 in images, history, outputs and tracked files.
- No labelled resource left behind.

**Rehearsal harness fix.** The first run on the new image failed only its last check, reporting "sentinel tracked: 2 files".
- The cause was the test, not a leak. The scan searched tracked files for the sentinel **prefix** `h04sentinel`, which appears literally in `run_rehearsal.sh` and in the H04 report. Both were untracked during H04 and are tracked since `151f7a2`.
- The scan now searches for the run's exact random sentinel values; images and outputs are still scanned for the prefix, which is stricter.
- The rerun passed.

**Not run:**
- live inference;
- any command on owner data;
- an x86-64 build;
- hosted CI;
- a container-level F1 scenario: the instrumented rehearsal uses a supported Groq model. F1 is covered by the in-process tests and by the same tests in the Linux locked suite.

## 11. Remaining H05 blockers

**No blocker from F1, F2 or F3.** Before stage 1, the owner-operated stage 0 must pass ([H05_CANARY_PLAN section 2.1](H05_CANARY_PLAN.md#21-stage-0-readiness-without-inference), 0 requests). The 48-request hard cap is unchanged.

| Item | Status |
| --- | --- |
| Exact runtime image rebuilt from the authorized commit, re-validated and re-scanned | Required at stage 0; this report's image is the reference |
| Internet-connected namespace isolation (bridge address refused) | **NOT VERIFIED**: stage 0 |
| Exact Groq model check (`supports_response_schema`) | Required for stages 3–4; skip them if False |
| Provider documentation, availability and capabilities on the day | Owner, stage 0 |
| Fresh pricing and billing evidence | Owner, stage 0 |
| One authoritative ledger (H04 section 10 migration, owner-operated) | Owner decision, separately approved |
| Residual Debian HIGH advisories (unfixed) | Accepted (M09.1); re-scan at stage 0 |
| F2 double initialization | Deferred, harmless (section 7) |
| A refusal after DISPATCHED from a non-identical LiteLLM retransformation | Stays UNKNOWN by design; not observed; it would be a stop condition |

**New H05 stop condition:** a 403 `zero_cost_policy` outbound refusal before dispatch. Nothing is charged, but the model's request does not match what the gateway authorized.

**Status: VALIDATED** (owner, 2026-12-08, within the documented scope; H04.1 ended READY_FOR_REVIEW).
- H04.1 was committed locally at closure, as authorized by the owner. Nothing was pushed, merged, tagged or released.
- `main` and `v0.1.0` are unchanged.
- The owner's ledger, private configuration and credentials were not accessed.
