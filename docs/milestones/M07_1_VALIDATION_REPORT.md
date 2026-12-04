# M07.1 Validation Report: Execution Modes & Deterministic Mock

- **Status:** M07.1 **VALIDATED** (owner decision, 2026-12-04, after the §14 corrections and the §15 owner-operated smoke tests); M07 IN_PROGRESS.
- **Date:** 2026-12-04
- **Branch:** `m07-offline-execution`; consolidated in a local commit authorized by the owner (not pushed, not merged into `main`).
- **Evidence class:** implemented, offline verified, and owner-operated offline smoke tests (§15). Nothing in M07.1 involves live inference, and none was run. No provider credential, private registry, `.env.local` file or owner database was read.

## 1. Baseline

The baseline commit is `2bf217c5423214dbf754bf92c3c86f7134403077` ("feat(m06): close M06 live validation with scoped v0.1.0 acceptance"). `main` was fast-forwarded to it (`9a58e28..2bf217c`); `m06-consolidation` is kept, and `m07-offline-execution` was created from it. The tree was clean before M07.1. Baseline suite: 555 passed.

## 2. Architecture summary

- **Mode policy:** `security/modes.py` (new) is the single policy point. `validate_mode_configuration` refuses contradictory offline configurations at startup, and `require_live_dispatch` is a structural guard at the live entry points.
- **Mock engine:** `core/mock.py` (new) is the pure, deterministic engine with a fixed, read-only scenario catalog.
- **Service** (`core/service.py`):
  - `complete` refuses REPLAY and RECORD first. It validates the request, then routes MOCK to `_mock_complete` before any live code.
  - `_registry_complete` and `_execute` call `require_live_dispatch`.
  - The result post-check moved unchanged into `_post_check`, shared by LIVE and MOCK.
  - `build_service` builds no provider, registry or quota manager in offline modes.
- **Shared limits:** `security/dispatch.py` gains `enforce_request_limits`, the mode-independent schema and tool bounds that were previously inline in `enforce_capabilities`. LIVE calls it from the same function.
- **Marking:** `main.py` adds the `SyntheticMarker` ASGI middleware, installed only in MOCK mode.
- **Errors:** `domain/errors.py` gains `ExecutionModeUnavailableError` (501, `execution_mode_unavailable`).
- **Layering:** the domain still imports neither FastAPI nor provider SDKs. `core/mock.py` imports only the pure `normalize_response` function, which does not load LiteLLM; a fresh-interpreter test checks this.
- **Recorded decisions:** the M07 release scope and the future storage decisions are recorded in [ROADMAP](../ROADMAP.md#m07---cache-record-replay--mock) and [ARCHITECTURE](../ARCHITECTURE.md#m071-execution-modes-and-deterministic-mock). None of the storage decisions is implemented.

## 3. Mode matrix

| Mode | Startup | `/v1/models` | Completions | Credentials / dispatch / quota DB |
| --- | --- | --- | --- | --- |
| `mock` (default) | no provider, registry or quota manager; refuses contradictions | the 8 mock aliases, synthetic header | synthetic; live alias → 403 `dispatch_denied`; unknown → 404; stream → 400 | never |
| `replay` | as for `mock` | 501 `execution_mode_unavailable` | 501, including stream requests | never, and no fallback |
| `record` | as for `mock` | 501 | 501 | never, and no fallback |
| `live` | unchanged (M06) | unchanged | unchanged; mock aliases are unknown (404); no synthetic marking | unchanged |

Contradictions refused at startup in every offline mode:

- `LIVE_INFERENCE_ENABLED=true`;
- `PAID_FALLBACK_ENABLED=true`;
- `REGISTRY_FILE` set;
- `QUOTA_POLICY_FILE` set.

The error message names no value. No request header, body field (rejected by `extra="forbid"`), prompt, tool argument or alias can change the mode.

## 4. Scenario matrix

| Alias | Scenario | Accepts | Result |
| --- | --- | --- | --- |
| `mock-text` | text-success | text only | fixed text; cut to the budget → `length` |
| `mock-agent` | tool-success | exactly 1 function; turn 1 not `none`; final turn `auto` or `none` | turn 1: one `call_mock_<digest16>` with schema-valid arguments; after the tool result: fixed text |
| `mock-json` | structured-output | `json_object` or `json_schema` (subset) | schema-valid JSON; unsupported schema or budget too small → 400 |
| `mock-rate-limit` | rate-limit | any valid request | 429 `provider_rate_limit`, `Retry-After: 1`; no cooldown |
| `mock-unavailable` | provider-unavailable | any | 503 `provider_unavailable` |
| `mock-timeout` | timeout | any | 504 `provider_timeout`, immediate |
| `mock-invalid` | invalid-response | any | malformed payload → live `normalize_response` → 502 `provider_response` (`unsupported_response_schema`) |
| `mock-truncated` | truncated-response | text only | exactly `max_tokens × 4` bytes, `finish_reason=length` |

- **Determinism:** the response ID is SHA-256 of the canonical request, and `created` is 0. `usage` is `null`, which is documented as synthetic: there is no consumption.
- **No hidden inputs:** no clock, randomness, eval, filesystem access or tool execution, and prompts and tool results are never echoed.
- **Same checks as LIVE:** success payloads pass the live shape validator and the shared post-check.

## 5. Network isolation

| Layer | Mechanism | Verified by |
| --- | --- | --- |
| Composition | `build_service` offline: `CompletionService(settings, None)`; no LiteLLM or provider adapter construction | `test_default_mode_is_mock_and_starts_offline`, `test_unavailable_modes_start_without_live_dependencies` |
| Request path | MOCK returns before any live code; the engine performs no I/O | `no_live_path` fixture: the adapter, `httpx.AsyncClient`/`AsyncHTTPTransport` and `manager_for` constructors and `resolve_secret` all raise if called |
| Structural guard | `require_live_dispatch` in `complete`, `_registry_complete` and `_execute` (deny-equivalent; no socket patching in production) | `test_dispatch_boundaries_refuse_every_offline_mode` |
| Existing guard | `_authorize_common` still denies non-LIVE modes | unchanged tests |
| Process | Module-level `app` in a fresh `-I` interpreter with an audit hook refusing `socket.connect`/`getaddrinfo`/`gethostbyname`/`gethostbyaddr`/`sendto`; LiteLLM is never imported; nothing is written to the working directory | `test_default_app_serves_mock_in_a_fresh_interpreter_with_network_audited` |
| Suite | `tests/conftest.py` blocks socket connects and DNS for every test | all tests |
| Container | `--network none`, read-only root, all capabilities dropped; egress probe blocked | `scripts/validate_docker.sh` step 6/8 |

## 6. Offline authorization

- **Shared with LIVE:**
  - Bearer authentication (constant-time comparison);
  - the request body limit (413);
  - `CompletionRequest` validation;
  - `enforce_request_limits` (schema bytes and depth, tool count, definition, arguments and result sizes);
  - `_post_check`.
- **Mode-specific:**
  - the alias must be in the fixed mock catalog;
  - per-scenario capability checks (400 `unsupported_capability`);
  - `max_tokens` ≤ `ZEROCOST_MAX_OUTPUT_TOKENS` (400 `invalid_request` in MOCK; LIVE keeps 403 `unsafe_request_bounds`).
- **Not required and never read in MOCK:** provider keys, pricing, billing or evidence attestations, quota scopes, registry.
- **What MOCK never grants:** live access. A configured live alias (legacy, registry physical or virtual) returns `dispatch_denied` without dispatch.
- **No client control:** clients cannot register scenarios or authorize aliases.
- **Authentication still required:** a gateway without `ZEROCOST_GATEWAY_API_KEY` answers 401 to everything, in MOCK too.

## 7. Tests

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 672 passed (555 baseline + 81 M07.1 + 36 namespace review tests; 2 baseline cases replaced, see §10) |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS: all checks passed |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS: 112 files already formatted |
| `docker compose config --quiet` | PASS |
| `git diff --check` | PASS |

The new test files:

- `tests/integration/test_execution_modes_m07.py` (38 tests): mode isolation, startup refusals, authentication, alias authorization, override attempts, streaming refusal, the body limit, MOCK inside live-capable legacy and registry services (no provider call, credential, quota DB or routing statistic), dispatch-boundary guards, REPLAY and RECORD without fallback, LIVE unchanged, the fresh-interpreter audit, and the offline example with the OpenAI SDK and LangChain (including refusal of a non-mock gateway and of non-local URLs).
- `tests/unit/test_mock_engine.py` (43 tests): determinism (clock and seed perturbed), OpenAI SDK parsing, every scenario, budgets, the two-turn tools flow, named tool choice, the schema subset and its refusals, never cutting JSON, shared limits, and error scenarios without `asyncio.sleep`.

## 8. Docker

`sh scripts/validate_docker.sh` (Docker 20.10.22): **PASS**.

```text
[validate_docker] 5/8 runtime, endpoint and authentication checks
runtime: uid=10001 health=200 version=200 auth-deny=401 egress=blocked license=shipped
[validate_docker] 6/8 default MOCK mode over HTTP (offline, synthetic gateway key only)
mock: catalog, deterministic text, two-turn tools, json, 429/503/504/502/404, stream=400, auth=401, synthetic header, no quota database, network none
[validate_docker] 7/8 bound reservation through the completion service (synthetic, fake provider)
reserve: one bound COMMITTED reservation <id>
[validate_docker] 8/8 replace container and verify persistence
verify: reservation persisted across replacement; persisted usage enforced the synthetic limit with zero provider calls on denial
[validate_docker] PASS
```

Step 6/8 is new. It runs against the image's default configuration (MOCK, with only a per-run synthetic gateway key) in the existing `--network none` container. It also confirms that the quota database does not exist afterwards, which the existing reservation steps then rely on. Steps 7 and 8 keep their explicit in-process LIVE settings with the injected fake provider.

## 9. Files changed

**New files:**

- `src/zerocost_gateway/security/modes.py`
- `src/zerocost_gateway/core/mock.py`
- `examples/mock_offline.py`
- `tests/integration/test_execution_modes_m07.py`
- `tests/unit/test_mock_engine.py`
- `tests/integration/test_mock_namespace_m07.py` (§14)
- `docs/milestones/M07_1_VALIDATION_REPORT.md`

**Modified files:**

- `src/zerocost_gateway/core/service.py`: the mode gate, the mock path, dispatch guards, `_post_check` extraction, offline `build_service`.
- `src/zerocost_gateway/domain/errors.py`: `ExecutionModeUnavailableError`.
- `src/zerocost_gateway/main.py`: `SyntheticMarker`, installed in MOCK mode only.
- `src/zerocost_gateway/security/dispatch.py`: `enforce_request_limits` extraction; same exceptions.
- `scripts/docker_probe.py` and `scripts/validate_docker.sh`: the mock step; steps renumbered 1–8.
- `tests/unit/test_gateway.py`: see §10.
- `src/zerocost_gateway/domain/contracts.py` and `src/zerocost_gateway/config/registry.py`: the reserved `mock-` namespace (§14).
- `CLAUDE.md`: the latest report and the current milestone (§14).
- Documentation: `.env.example`, `README.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`.

## 10. Modified assertions

The only change is in `tests/unit/test_gateway.py::test_guard_rejections_do_not_call_provider`.

- **What changed:** the `{"execution_mode": "replay"}` and `{"execution_mode": "record"}` cases expected `ZeroCostPolicyError`. They now raise the explicit `ExecutionModeUnavailableError` that M07.1 requires.
- **Where they went:** they moved to the new `test_unavailable_modes_never_call_provider`. It keeps the original safety assertion (`fake.calls == 0`) and adds that the resolver is never called.
- **What stayed:** the `mock` case stays in the original test unchanged and still raises `ZeroCostPolicyError` (`dispatch_denied`), because the legacy live alias is refused in MOCK.
- **What was not touched:** no other assertion was changed or weakened.

## 11. Limitations

1. **Streaming:** synthetic streaming is not implemented; `stream: true` returns 400 in MOCK.
2. **Synthetic token unit:** the unit is 4 UTF-8 bytes, not a tokenizer. `usage` is `null` by design, so LangChain's `usage_metadata` is absent for mock responses.
3. **Schema subset:** the subset is intentionally small. Schemas outside it are refused (400), never approximated.
4. **Alias namespace:** resolved in §14; the `mock-` prefix is now reserved. Because the owner's private registry was not read, an owner registry that used a `mock-` alias would now be refused at startup with a sanitized error. Renaming it would be an owner action.
5. **Header scope:** `X-ZeroCost-Synthetic: mock` is added to every response of a MOCK-mode process, including `/health` and 401 responses. It describes the process mode, not only the completion body.
6. **Runbook interaction** (accepted by the owner): offline modes now refuse `ZEROCOST_REGISTRY_FILE` and `ZEROCOST_QUOTA_POLICY_FILE` at startup. The documented live shutdown steps (`export ZEROCOST_EXECUTION_MODE=mock ...` then `exit`) are unaffected. Restarting a gateway in MOCK mode in a shell that still exports a registry file now fails with a clear startup error instead of starting.
7. **Local launcher** (accepted by the owner): `zerocost_gateway.local_server` still requires `owner_attested` evidence (a live-preparation launcher). Run MOCK with `uvicorn zerocost_gateway.main:app --host 127.0.0.1`.
8. **Not implemented:** REPLAY, RECORD, persistent storage, encryption, exact or semantic cache. The storage decisions are recorded only.
9. **Request log:** request log lines for mock requests keep the M06 fields; `model` is logged only for the legacy public model, as before.

## 12. Offline smoke commands (owner-operated, no provider key)

Terminal 1 starts the gateway (MOCK is the default; do not export live settings):

```zsh
env -i PATH=/usr/bin:/bin HOME="$HOME" ZEROCOST_GATEWAY_API_KEY=local-mock-key \
  .venv-local/bin/uvicorn zerocost_gateway.main:app --host 127.0.0.1 --port 8000
```

Terminal 2 runs the clients:

```zsh
env -i PATH=/usr/bin:/bin ZEROCOST_GATEWAY_API_KEY=local-mock-key .venv-local/bin/python examples/mock_offline.py
env -i PATH=/usr/bin:/bin ZEROCOST_GATEWAY_API_KEY=local-mock-key .venv-local/bin/python examples/mock_offline.py --client langchain
curl -si -H 'Authorization: Bearer local-mock-key' http://127.0.0.1:8000/v1/models | grep -i x-zerocost-synthetic
sh scripts/validate_docker.sh
```

Expected results:

- Each example prints `mock_offline: PASS (synthetic, offline, no provider key)`.
- The `curl` output shows `X-ZeroCost-Synthetic: mock`.
- The Docker script ends with `[validate_docker] PASS`.

The example stops before any completion if the gateway does not mark responses as synthetic.

## 13. M07.2 dependencies and open owner decisions

- **Scope:** the order is approved (owner, 2026-12-04): M07.2 Protected Storage, M07.3 Record & Replay, M07.4 Exact Cache. M07.2 is not started.
- **Storage:** a dedicated SQLite database separate from quotas, with authenticated encryption and explicit key management (key source, rotation and loss behaviour).
- **Identity binding:** the principal binding is defined over the existing `client_identity` HMAC. Today it uses a per-process random key, so a persistent, protected key is required before anything outlives a restart.
- **Persisted forms:** what is stored without plaintext prompts (digests or encrypted payloads only), and the exclusion of Gemini thought signatures and tool calls.
- **Limits:** enforcement of the 1-hour TTL, 7-day retention and 100 MiB budget, including pruning and the behaviour when the budget is full (fail closed).
- **Configuration:** RECORD opt-in switches, which remain disabled by default.
- **Interfaces kept for M07.3:** the `UNAVAILABLE_MODES` gate, `ExecutionModeUnavailableError` and `validate_mode_configuration` are the integration points. REPLAY must keep the no-fallback and no-dispatch guarantees tested here.

## 14. Owner review corrections (2026-12-04)

### 14.1 Reserved `mock-` namespace

- **Rule:** `domain/contracts.py` adds `RESERVED_MOCK_ALIAS_PREFIX = "mock-"` and `is_reserved_mock_alias`.
  - Matching ignores case, so no live alias can imitate a mock alias.
  - Aliases are otherwise matched exactly, as before; no alias is normalized or renamed.
  - All eight scenario aliases satisfy the rule, and aliases that only contain `mock` (`smoke-mock`, `mockery`, `mock_text`, `mock.text`) do not.
- **Registry validation:** `Registry.__init__`, which every load goes through, refuses any physical alias (enabled or disabled) or virtual alias in the namespace. The error is the sanitized `ConfigError("Public alias uses the reserved mock- namespace")`, with no alias value. `load_config` keeps its generic wrapper message, and the file is never rewritten.
- **Legacy configuration:** `validate_mode_configuration`, called from `build_service`, refuses a reserved `ZEROCOST_PUBLIC_MODEL` in every mode with a message that does not name the value.
- **Live request path:** `complete` returns 404 `model_not_found` for any reserved alias before routing, credential resolution, quota reservation or dispatch. LIVE `/v1/models` never lists a reserved legacy alias.
- **Dispatch boundaries:** `require_live_dispatch(settings, alias)` refuses a reserved alias with `dispatch_denied`. It runs in:
  - `complete` (requested alias);
  - `_registry_complete` (requested and resolved alias);
  - `_execute` (requested and routed alias), which covers the legacy, physical and virtual paths.

  These guards hold even when `CompletionService` is built without `build_service`.
- **MOCK:** unchanged. Only the fixed catalog is served, and any other `mock-` alias returns 404.

### 14.2 Regression tests

`tests/integration/test_mock_namespace_m07.py` has 36 tests:

| Required case | Tests |
| --- | --- |
| Reserved physical live alias | `test_reserved_physical_live_alias_is_refused` (4 aliases × enabled/disabled); `test_registry_file_is_refused_at_live_startup_without_renaming` |
| Reserved virtual live alias | `test_reserved_virtual_live_alias_is_refused` (4 aliases) |
| Reserved legacy live alias | `test_reserved_legacy_alias_is_refused_at_startup` (4 modes × 2 aliases); `test_reserved_legacy_alias_never_dispatches_even_if_startup_is_bypassed` |
| Unknown `mock-` alias | `test_mock_prefixed_requests_never_reach_a_live_provider` (4); `test_unknown_mock_prefixed_alias_over_http_in_both_modes` |
| Valid synthetic aliases usable | `test_namespace_rule`; `test_unknown_mock_prefixed_alias_over_http_in_both_modes` |
| Existing live aliases unaffected | `test_existing_valid_live_aliases_are_unaffected` (6); `test_configured_physical_and_virtual_aliases_still_work` |
| Zero upstream calls on rejection | asserted in each rejection test (`calls == []`, `fake.calls == 0`, empty ledger, no quota manager); `test_registry_dispatch_boundary_refuses_reserved_alias` |

Mutation check: with `is_reserved_mock_alias` temporarily forced to `False`, 24 of the 36 tests failed. The 12 that still passed are the allowed-alias and unaffected-routing cases, as expected. The rule was then restored.

### 14.3 Documentation and decisions

- **Documentation:**
  - `CLAUDE.md` now points to this report and the current milestone.
  - The reserved namespace and its fail-closed behaviour are documented in ARCHITECTURE, SECURITY, REQUIREMENTS (SEC-M07-03), TESTING and README.
  - ROADMAP records the approved sub-milestone order and the accepted behaviours.
- **Owner decisions:**
  - accepted: strict refusal of stale live environment settings in offline modes;
  - accepted: the separate uvicorn launcher for MOCK;
  - approved: the order M07.1 → M07.2 Protected Storage → M07.3 Record & Replay → M07.4 Exact Cache.

### 14.4 Verification

| Command | Result |
| --- | --- |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q` | PASS: 672 passed |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` | PASS |
| `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .` | PASS |
| `git diff --check` | PASS |

| `sh scripts/validate_docker.sh` (re-run after §14) | PASS: 8/8 |

The Docker run was not required for this correction, but it was re-run to confirm the default image is unchanged: MOCK step 6/8 and the LIVE in-process reservation steps 7–8 pass. Step 7 builds a registry, so it also exercises the new registry check with a non-reserved alias.

## 15. Owner-reported offline smoke results (2026-12-04)

The owner ran these tests on macOS against a local MOCK gateway. They are owner-reported, not observed by the assistant. No provider credential was used, and no live inference was run.

| Client | Scenario | Result |
| --- | --- | --- |
| OpenAI SDK | Synthetic text completion | PASS |
| OpenAI SDK | Tool call and continuation | PASS |
| OpenAI SDK | Structured JSON output | PASS |
| OpenAI SDK | HTTP 429 simulation | PASS, no retry |
| OpenAI SDK | HTTP 503 simulation | PASS, no retry |
| OpenAI SDK | `examples/mock_offline.py` | PASS |
| LangChain | All equivalent scenarios | PASS |
| LangChain | Repeated execution | PASS |

Observed details:

- The deterministic tool identifier was `call_mock_0b487c40c93d3f94`, the same value the offline test suite produced.
- The HTTP response marker was `X-ZeroCost-Synthetic: mock`.
- An unknown alias returned HTTP 404 `model_not_found`, with the synthetic marker present.

**Decision:** the owner marked M07.1 VALIDATED. M07 remains IN_PROGRESS.
