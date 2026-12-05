# M08.1 Validation Report: Observability & Metrics

- **Status:** M08.1 **VALIDATED** by the owner on 2026-12-05 (offline only; owner-reported results in §16). M08 is IN_PROGRESS.
- **Date:** 2026-12-05
- **Branch:** `m08-observability`. Its baseline is the consolidated M07 commit `af460d5ce20342f3db62b19534a937f16adca51f` (§1). M08.1 is consolidated in one local commit on `m08-observability` (its hash is recorded in the M08.2 report, because a commit cannot contain its own hash).
- **Evidence class:** implemented and offline verified with synthetic keys, in-process providers or `httpx.MockTransport`, and temporary databases. Nothing was live verified.
- **Not accessed:** no live inference was run. No provider credential, private registry, owner database or owner storage key was read. Nothing was transmitted externally, no persistent audit storage was added, and no M08.2 work was done.

## 1. M07 consolidation commit

- **Owner validation:** the owner validated M07.4 and the whole of M07 within the offline integration scope, with owner-reported results (939 passed in 26.81 s; `exact_cache_offline` PASS on every step). The accepted limitations are recorded in [M07_4_VALIDATION_REPORT §17](M07_4_VALIDATION_REPORT.md), and ROADMAP and CLAUDE.md were updated. README needed no status change.
- **Example display fix:** the duplicate "ok 11" display line in `examples/exact_cache_offline.py` now prints once, after every deletion has been checked. The assertions are unchanged.
- **Commit:** `af460d5ce20342f3db62b19534a937f16adca51f` `feat(m07.4): add exact cache and protected storage administration`. Its parent is `99aca0fc77be8ccf9c476409514e2751ca9a262f`, as expected.
- **Checks:** one `set -eu` script ran:
  1. branch and parent checks;
  2. nothing staged, and the changed set equal to the 25 listed files;
  3. credential scan;
  4. exactly `939 passed` (26.11 s);
  5. Ruff check and format;
  6. `git diff --check` and untracked whitespace;
  7. staging by name;
  8. `git diff --cached --check`;
  9. private-file filter and staged count.

  Every check passed. After the commit the working tree was clean.

## 2. Branch and merge verification

The same script then ran:
1. `git merge-base --is-ancestor main <commit>`;
2. `git switch main`;
3. `git merge --ff-only m07-offline-execution`.

It verified that `main` equals `af460d5`, then created and switched to `m08-observability`, also at `af460d5`. The branches `m06-consolidation` and `m07-offline-execution` are kept. There was no force, rebase, amend, reset or push.

## 3. Metrics architecture

- **`observability/metrics.py`** (new): the `Metrics` collector. It holds:
  - a fixed `INVENTORY` of 23 metrics, each with closed label sets;
  - counters, gauges and fixed-bucket histograms;
  - one lock for concurrency;
  - failure isolation: `zerocost_metrics_errors_total`, catching `Exception` only;
  - Prometheus text rendering of one consistent snapshot.
- **`main.py`:**
  - `RequestMetrics`, the outermost middleware, on `/v1/chat/completions` only: the whole HTTP lifecycle, with in-flight counting in `finally`;
  - authentication-failure counting in the existing shared-key check;
  - error-code hand-off from the existing exception handlers;
  - the stream terminal wrapper;
  - `GET /metrics`.
- **`core/service.py`:** observation calls at the existing boundaries:
  - `_quota`, a thin wrapper that runs each ledger call unchanged and records only its reported result;
  - the upstream attempt around `provider.complete`;
  - the fallback start;
  - mock, replay, recording and cache outcomes.
- No new dependency, background worker, disk or network I/O, or external telemetry. Quota schema v4 and the protected-storage schema are unchanged.

## 4. Metric inventory and semantics

The full table, with units and events, is in [ARCHITECTURE](../ARCHITECTURE.md#m081-observability-and-metrics). In summary:

- **Gateway:**
  - requests by mode and outcome (success, error, cancelled, interrupted), every completions request whether authenticated or not;
  - status class, sanitized error codes, in-flight gauge and duration histogram;
  - stream terminal outcomes;
  - authentication failures by endpoint. These are counted as gateway-level events: a refused completions request also counts as a request with code `authentication_error`.
- **Provider:**
  - actual upstream invocations, after the DISPATCHED transition, by provider family and outcome (success, rate_limited, timeout, invalid_response, authentication_error, error, cancelled);
  - attempt duration;
  - fallback attempts.
- **Quota:**
  - reservations created;
  - refusals (quota_exhausted from `reserve`, cooldown from `check_cooldowns`);
  - transitions reported by the ledger calls the gateway makes (DISPATCHED, COMMITTED, UNKNOWN, RELEASED).

  Internal ledger transitions (expiry, startup recovery, pruning) are not counted.
- **Usage:** confirmed provider tokens (prompt and completion) for COMMITTED completions only. It never includes estimates, UNKNOWN accounting, replayed history or synthetic usage, and no savings metric is derived.
- **Cache, replay, recording and mock:** outcome counters (see ARCHITECTURE), plus cache and replay lookup durations covering storage only.
- **Process:** a collector start time, and the collector error counter.

## 5. Endpoint and authentication

- `GET /metrics` returns the Prometheus text format 0.0.4 and requires the existing gateway bearer. Otherwise it returns 401 `authentication_error` with `WWW-Authenticate: Bearer`, and the failure is counted.
- It reads memory only. It does not derive a principal and touches no service, provider, credential, quota database or protected store. It is not counted as an LLM request.
- `/health`, `/version` and `/v1/models` are unchanged.
- **Trust boundary:** every holder of the single shared gateway key can read aggregate metrics for all clients (documented in SECURITY).

## 6. Cardinality and privacy protections

- **Closed label sets:** every label value comes from a declared set, and anything else becomes `other`. Error codes are limited to code-defined `GatewayError` codes plus three fixed extras. Values are numbers only.
- **What is never exposed:** request text, aliases, keys, bearers, credentials, signatures, bodies, fingerprints, provider messages, account or credential ids, paths and request ids.
- **Tests:**
  - 5,000 hostile label inputs give one series;
  - 200 hostile aliases and bearers grow the exposition by at most the fixed new series;
  - injection strings, exception text and prompt, answer, key, alias, account and path markers never appear.
- **Existing logs:** reviewed, and no change was needed (SECURITY, M08.1 section).

## 7. Mode isolation

| Mode | Recorded | Verified absent |
| --- | --- | --- |
| MOCK | gateway, `zerocost_mock_completions_total` (scenario errors as `scenario_error`) | provider and quota metrics, quota database, quota manager |
| REPLAY | gateway, replay outcomes and lookup duration | provider and quota metrics, quota database |
| LIVE | gateway, provider, quota, confirmed usage | – |
| RECORD | LIVE plus `zerocost_recordings_total` | – |
| Cache hit | gateway, cache outcomes and lookup duration | provider attempt and provider latency |
| Cache miss | ordinary live metrics plus the cache write outcome | – |

## 8. Streaming and cancellation handling

- **Request:** measured from receipt to the last body message, so streams are measured until they end. One terminal observation is made, in a `finally` block:
  - cancellation before a response is `cancelled`, and is re-raised;
  - a started but incomplete response is `interrupted`;
  - an unhandled exception is `error` with code `internal_error` and status class 5xx, and is re-raised unchanged.
- **Stream:** one terminal outcome per started stream: success after `[DONE]`, error after an in-stream error (its code is also recorded), or interrupted on an early close such as a client disconnect.
- **Upstream attempt:** cancellation is counted as `cancelled` before the existing UNKNOWN reconciliation, which still runs and re-raises.
- **Tests:** stream success with confirmed tokens; an upstream stream interruption (error, UNKNOWN); a client disconnect (interrupted, in-flight back to 0, one request); middleware cancellation, interruption and internal error, each terminal exactly once.

## 9. Concurrency and failure handling

- **Locking:** one lock covers every update, and rendering copies the data under it. Tested with 8 threads × 1,000 updates, and with 12 concurrent HTTP requests (in-flight back to 0, 12 COMMITTED). The in-flight gauge is 1 while a request is in progress.
- **Isolation:** a collector failure is counted and never raised. Only `Exception` is caught, so cancellation is not suppressed. Since the final targeted checks (§15), every public observation method is guarded as a whole, and the in-flight gauge is a plain integer outside the label machinery.
- **No interference:** instrumentation does not catch or alter any accounting, provider or security exception. `_quota` re-raises every error unchanged and records nothing for a raised ledger call. No retry or extra dispatch exists.

## 10. Test results

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | PASS, `973 passed in 26.94s` (final run) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_metrics_m08.py` | PASS, 34 tests (32 tests passed in 3 repeated runs, before the 2 example tests were added) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS (138 files, Markdown included) |
| `git diff --check`, plus untracked files | PASS |
| `docker compose config --quiet` | PASS |
| `sh scripts/validate_docker.sh` | PASS 12/12 (new step 7/12: metrics) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/metrics_offline.py` | PASS, 11/11 steps |
| `examples/exact_cache_offline.py`, `examples/record_replay_offline.py` | PASS (regression) |
| Credential-pattern scan over the 17 changed and new files | PASS |

973 = 939 earlier tests (none modified or removed) + 34 new.

Docker step 7 output:

```text
[validate_docker] 7/12 authenticated metrics of the MOCK server (M08.1; offline, synthetic key)
metrics: 401 without the key, Prometheus text with it; synthetic counters only, no provider or quota activity, in-flight 0, no key in the exposition
[validate_docker] PASS
```

## 11. Changed files

- **New:**
  - `src/zerocost_gateway/observability/__init__.py`
  - `src/zerocost_gateway/observability/metrics.py`
  - `tests/integration/test_metrics_m08.py`
  - `examples/metrics_offline.py`
  - `docs/milestones/M08_1_VALIDATION_REPORT.md`
- **Modified:**
  - `src/zerocost_gateway/core/service.py`
  - `src/zerocost_gateway/main.py`
  - `scripts/docker_probe.py`
  - `scripts/validate_docker.sh`
  - `docs/ARCHITECTURE.md`
  - `docs/SECURITY.md`
  - `docs/REQUIREMENTS.md`
  - `docs/TESTING.md`
  - `docs/ROADMAP.md`
  - `README.md`
  - `CLAUDE.md`
  - `.env.example` (comment only; no new setting)
- **Committed in af460d5 (M07 consolidation):** the §0 documentation and the example display fix.

## 12. Known limitations

1. **Process-local only:** counters reset on restart, each worker has its own collector, and nothing is durable or aggregated. Metrics are not usage, quota or billing evidence.
2. **Partial quota coverage:** only the ledger calls made by the gateway are counted. Internal ledger transitions (expiry of RESERVED rows, DISPATCHED→UNKNOWN recovery at startup, pruning) are not. A `release` of an already ended reservation is counted although it changes nothing.
3. **Planner exclusions not counted:** virtual-alias candidates excluded by the routing planner for quota reasons are not counted as quota refusals. Only `reserve` and `check_cooldowns` refusals are.
4. **Shared key:** every holder of the gateway key can read all aggregate metrics. There is no separate metrics credential.
5. **No streaming metrics in MOCK:** MOCK refuses streaming before a stream exists.
6. **Bounded lifecycle precision:** the duration ends when the last body message is handed to the server. Network delivery to the client is not measured.
7. **Fallback coverage:** fallback counting is tested through one rate-limit fallback scenario.
8. **No live verification.**

## 13. Owner-operated smoke commands

Offline, from the repository root, with no `ZEROCOST_*` variable set:

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_metrics_m08.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/metrics_offline.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet
sh scripts/validate_docker.sh
```

Expected results:
- `42 passed` (34 before the final targeted checks of §15);
- `metrics_offline: PASS` with steps 1–11;
- `981 passed` (973 before §15);
- Ruff clean;
- `[validate_docker] PASS`, with step 7/12 printing the `metrics:` line.

Optional, against a locally running default MOCK gateway: `curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" http://127.0.0.1:8000/metrics`, where the key comes from the owner's own environment.

## 14. Dependencies for M08.2 (Persistent Audit History)

- **Source of truth:** the audit history must be derived from the quota ledger's own transitions, not from these metrics. Metrics are process-local, are lost on restart, and do not see internal ledger transitions such as expiry, startup recovery and pruning.
- **UNKNOWN history:** preserving sanitized history beyond the operational retention window requires a hook before `cleanup` prunes finalized rows, or a separate append-only writer at the ledger transitions. This is the point where `UNKNOWN` reservations must be preserved.
- **Reusable fields:** the existing sanitized fields (reservation id, target id, binding fingerprint, states, timestamps, provider family) can be reused. M08.2 must decide whether reservation and request ids belong in an audit store, and how long to keep them.
- **Separate database:** a separate database from both the quota ledger and protected storage, per the M07.2 decision, with its own schema, retention and access model.
- **Hit counts:** cache-hit and replay counts are only process-local here. If they must be durable, M08.2 needs a separate sanitized counter table, never ledger rows.
- **M09 audit backlog:** unchanged (dependency audit, bundled OpenSSL review, risks accepted at M07.2).

## 15. Final targeted checks (2026-12-05, before the consolidation commit)

**Check 1: an upstream attempt that starts is counted, whatever its end.** `provider.complete` is the only place an attempt is observed, in both the `except BaseException` branch and the success branch, after the reservation is DISPATCHED. Routing candidates, planner exclusions and local refusals never reach it.

| Scenario | Test | Status |
| --- | --- | --- |
| Cancelled during the upstream call | `test_cancelled_upstream_attempt_is_counted_once` | existing |
| Gateway provider errors (unavailable, rate limit, timeout) | `test_failed_live_completion_counts_unknown_not_committed` | existing |
| Two candidates, the first fails | `test_multiple_provider_attempts_for_one_request` | existing |
| Local and policy refusals: no attempt | `test_locally_rejected_requests_make_no_provider_attempt`, `test_policy_refusal_reserves_nothing` | existing |
| Unexpected non-gateway exception (`RuntimeError`) | `test_unexpected_provider_exception_is_one_error_attempt` | new |
| Upstream stream interrupted after the first event | `test_interrupted_upstream_stream_is_one_failed_attempt` | new |
| A second routing candidate that is never tried | `test_unused_routing_candidate_is_not_an_attempt` | new |

Attempts (`zerocost_provider_attempts_total`) are distinct from successes: the outcome label is `success` only when `provider.complete` returned.

**Check 2: collector isolation. Defect found and corrected.** Before the correction, two paths were not isolated:

1. `provider_attempt` and `confirmed_usage` computed `provider_family(...)` (and read the usage attributes) outside the guard. In the provider-failure branch, the attempt observation runs **before** the mandatory `finish` reconciliation. A failure there would have skipped `finish`, leaving the reservation DISPATCHED until startup recovery, and replaced the response error.
2. The in-flight gauge went through the same label path as every other metric. An increment that failed while its decrement succeeded (or the reverse) left the gauge at -1 or +1 permanently.

Correction (no redesign): every public observation method (`request_finished`, `provider_attempt`, `quota_event`, `confirmed_usage`) is guarded as a whole. The in-flight gauge is a plain integer updated under the lock, so its increment and decrement cannot fail independently. Counting a failure is a plain integer update under the lock and never re-enters the guarded path, so one failure cannot trigger another.

| Behaviour | Test |
| --- | --- |
| Each failure is counted once; no recursion; no failure text exposed | `test_collector_failure_is_counted_once_and_never_recursive` |
| In-flight is 1 during and 0 after a request, even when every labelled update fails | `test_in_flight_gauge_cannot_drift_when_label_updates_fail` |
| Success, gateway error and unexpected error still reconcile to COMMITTED or UNKNOWN when the collector fails | `test_collector_failure_never_prevents_quota_reconciliation` (3 cases) |

The five collector-isolation tests were run against the pre-correction collector and failed (5 failed, 37 passed), then passed against the corrected one (42 passed).

**Results after the checks:**
- `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider`: PASS, `981 passed in 25.96s`. 981 = the 973 baseline (no assertion modified or removed) + 8 targeted tests (6 functions, one with 3 cases).
- Ruff check and format: PASS.

## 16. Owner validation (2026-12-05)

Owner-operated on macOS (owner-reported):
- 34 dedicated metrics integration tests passed in 2.00 seconds.
- `metrics_offline: PASS`, all 11 checks: MOCK opened no quota database; synthetic errors never counted as provider failures; correct simulated upstream attempt count; COMMITTED accounting and metric agree; a cache hit adds no provider attempt; replay adds no provider attempt or reservation; metrics authentication PASS; no sensitive content in the metrics; in-flight back to zero.
- Previously reported: 973 offline tests, Docker 12/12, Ruff and compose PASS.

The owner accepts these limitations: process-local metrics; counters reset on restart; independent per-worker collectors; metrics that do not represent every internal ledger transition; router candidate exclusions not counted as request refusals; shared-key access to aggregate metrics (§12).

**M08.1 is VALIDATED (offline only). M08 remains IN_PROGRESS.**
