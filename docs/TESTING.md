# Testing strategy

M00 regression tests cover settings validation, no-key startup, operational endpoints and network-free import. M01 tests validate authentication, bounded inputs, policy denials, credential resolution, normalized errors, an injected fake and an OpenAI SDK client against in-process ASGI. Run the commands in the README. No test requires provider credentials; automated CI must never invoke live inference.

Future milestones should add unit tests for domain rules, configuration, policy and normalization; integration tests against isolated SQLite and deterministic mock providers; and end-to-end tests across the HTTP boundary without external providers. Test atomic reservations under concurrent requests and multiple shared scopes, expiration and reconciliation. Test fallback authorization and guard checks per attempt, exhausted quotas, invalid keys, rate limits, timeouts and unknown consumption. Verify a partially delivered stream is never retried or switched. Exercise security regressions for fail-closed billing, redaction, tenant isolation, payload handling and unauthorized credentials. Test tool calling and streaming against compatible client fixtures.

Live smoke tests are explicitly opt-in, outside automated CI, and require authorized credentials, explicit provider selection, currently verified free eligibility, pricing and quotas, and provider-side billing controls. They cannot establish a permanent zero-cost guarantee. Never put sensitive recordings in fixtures or version control.

M01 tests globally block socket connects and DNS, and use HTTP mock transports to exercise the real LiteLLM Groq path, including single-attempt failures and unavailable usage. The optional `examples/smoke_groq.py` calls an already configured local gateway and is never part of CI; it requires explicit operator confirmation and does not bypass the guard. No live smoke test had been run at M01 time; the owner later reported a successful Groq smoke (see the [M01-V.1 report](milestones/M01_VALIDATION_REPORT.md)).

M01-V.1 adds owner-attestation tests for local context, expiration, missing and contradictory evidence, paid fallback, authorization, target binding, and the normal application entry point. Loopback and forwarded-header behavior use an offline ASGI transport. The smoke-client test uses a stub opener to verify one bounded request, without proxy or redirect; it is not a live smoke test.

## M02 offline tests

`pytest` blocks socket connects and DNS for every test. Registry tests cover duplicates, cross-associations, shared scopes, secret isolation and per-target fail-closed evidence; mocked HTTP transports cover Gemini and OpenRouter endpoint, credential, model, error and one-attempt behavior, including concurrent requests, alongside the existing Groq handler and OpenAI SDK compatibility. These tests use synthetic credentials only. Live Gemini/OpenRouter remains unverified. Run `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, and `uv run --locked pytest -v`. Optional smoke testing is owner-invoked only as described in [M02 configuration](M02_CONFIGURATION.md); CI never invokes it.

## M03 quota tests

Use real temporary SQLite files and deterministic clocks for window, state, recovery, overrun and concurrency tests. The full suite blocks network/DNS. Multi-connection stress and ASGI tests verify shared quotas and zero provider calls on denial. Docker validation should confirm UID 10001 and database persistence across two isolated containers using the same volume; it does not require credentials or live inference.

## M04 routing tests

Use synthetic explicit targets and mocked providers with temporary SQLite databases. Tests exercise routing configuration, capability and security filtering, deterministic strategies, quota races, bounded attempts/deadlines, independent 429 fallback, ambiguous failures and read-only diagnostics. The suite blocks outbound sockets and does not perform live inference. Run concurrency and fallback scenarios repeatedly in addition to the complete suite; do not infer real-provider routing behavior from mocks.

## M05 adversarial security tests

`tests/unit/test_security_m05.py` covers bound reservation identity, invalid states, policy drift, request mutation, unsupported parameters, credential isolation and fixed endpoints. M00–M04 tests continue to cover forwarded headers, fallback, concurrent credentials and single-attempt transports. Consult the [M05 traceability matrix](M05_SECURITY.md#security-requirement-to-test-traceability). Tests use synthetic secrets and mocked transports; do not run live inference in CI.

## M06 offline tests

Install all locked groups with `uv sync --locked --all-groups`; then run `uv run --all-groups --locked pytest -v` and the Ruff commands. Agent tests cover history and schema bounds, capability routing, actual OpenAI SDK and optional LangChain workflows through in-process ASGI and mocked upstreams. Stream tests cover SDK parsing, interleaved calls, cancellation, quota concurrency and partial-stream failure. Tests deny external sockets and use synthetic credentials only. Live agent compatibility is not established by these tests.

M06.1 adds `tests/integration/test_gemini_continuation.py` and `tests/unit/test_gemini_continuation_store.py`: actual SDK and LangChain round trips, native ordered signed parts, repeated same-name calls, sequential turns, target/client/prefix binding, expiry before dispatch, quota and evidence denial, restart, capacity, and concurrent access. Mocked HTTPS transports and temporary SQLite databases are used; signatures and credentials are synthetic. Gemini tool streaming remains unsupported.

## M06-V operational validation

`sh scripts/validate_docker.sh` is the project-owned Docker check. It builds the production image, runs two `--network none`, read-only, capability-dropped containers on a fresh uniquely named volume with synthetic credentials, verifies UID 10001, health, version, 401 denial and blocked egress, drives one bound reservation through the real completion service with the injected fake provider, then replaces the container and verifies persistence and enforcement of the persisted usage. It removes only the resources it created, including after interruption. M06-V adds tests for concurrent clients sharing one gateway key, concurrent store lookups, and a test that keeps `config/live-validation.example.yaml` fail-closed as shipped while proving the documented routing-smoke snippet behaves as described. M06-V also adds `tests/integration/test_groq_reasoning_truncation.py` (a GPT-OSS response truncated during reasoning is returned and committed; per-failure `inflight`/cooldown triage signals) and sanitized smoke-client diagnostics tests. `tests/integration/test_groq_reasoning_suppression.py` covers the gateway-fixed Groq `include_reasoning: false` control (exact models, outbound bodies, client refusal, tools and continuation, JSON, streaming, other providers untouched). `tests/integration/test_quota_incremental_providers.py` enables providers one at a time on one SQLite database and proves existing accounting is unchanged while changes to used limits still fail atomically. `tests/integration/test_openrouter_tool_diagnostics.py` covers OpenRouter tool-call response variants, per-failure accounting and the sanitized `provider_response_rejected` diagnostics line; `tests/unit/test_example_budgets.py` covers the bounded example output budgets. `tests/integration/test_openrouter_reasoning_exclusion.py` covers the opt-in per-model OpenRouter `reasoning: {exclude: true}` policy, its binding in `enforce_adapter`, and that reasoning returned next to tool calls is still refused. `tests/integration/test_gemini_stream_diagnostics.py` covers Gemini stream terminal sequences (usage on the finish chunk or in a separate final chunk), exact SDK accounting, the no-usage `UNKNOWN` case, malformed, truncated and interrupted streams, and the sanitized `provider_stream_failed` diagnostics line. `tests/integration/test_gemini_stream_metadata.py` covers the Gemini text-stream `extra_content.google.thought_signature` normalization (accepted placements, refused structures, size and depth bounds, other providers, tool-call interaction, ordering, interruption and no leakage). `tests/integration/test_gemini_stream_usage.py` covers the gateway-requested Gemini stream usage: the exact outbound body, usage delivered to the client only when it asks, exact accounting, absent usage staying `UNKNOWN`, invalid usage still rejected, and unchanged Groq and OpenRouter bodies. `tests/integration/test_virtual_client_compat.py` covers the virtual-alias response contract (the selected physical public alias is returned) and the example clients' `--allow-resolved` validation: strict physical matching, the explicit allowlist, refusal of provider IDs, and the virtual agent pinned to the validated physical alias. It also covers the same contract for `examples/langchain_tool_agent.py` (M06.2). `tests/integration/test_quota_evidence_renewal.py` covers schema v4 renewable quota evidence: renewal without accounting changes, frozen enforcement identity, refusal of regressed or unverified evidence, the v3→v4 migration (preservation, idempotence, atomic rollback, concurrency, fail-closed legacy mismatch) and service-level dispatch gating. `tests/integration/test_unknown_lifecycle.py` audits the `UNKNOWN` reservation lifecycle: windows, restart, bounded retention by pruning, and the documented manual marker clear.

## M07.1 execution modes and offline mock

### Tests

- **`tests/integration/test_execution_modes_m07.py`:**
  - The default mode and offline startup, and the refusal of contradictory configurations.
  - Every scenario served over HTTP with the synthetic marking, sanitized errors, and mandatory gateway authentication.
  - Unknown and live aliases, and the impossibility of selecting the mode or scenario from headers, body fields or prompts. Streaming refusal and the body limit.
  - MOCK inside a fully live-capable legacy or registry service: no provider call, credential, quota database or routing statistic.
  - Dispatch-boundary guards, the REPLAY and RECORD refusals without fallback, and LIVE being unchanged.
  - A fresh-interpreter run of the module-level app with a socket and DNS audit hook: no LiteLLM import and no files written.
  - `examples/mock_offline.py` with the OpenAI SDK and LangChain, including refusal of a gateway that is not in mock mode.
- **`tests/unit/test_mock_engine.py`:** determinism (no clock, no randomness), every scenario, budgets, the two-turn tool flow, the structured-output schema subset and its refusals, the shared request limits, and error scenarios without sleeping.
- **`tests/integration/test_mock_namespace_m07.py`** (owner review): the reserved `mock-` namespace. It covers:
  - reserved physical, virtual and legacy live aliases, in any case and whether enabled or disabled, with sanitized errors and no renaming;
  - unknown `mock-` aliases in LIVE and MOCK;
  - the dispatch-boundary refusals even when startup is bypassed, with zero upstream calls and no ledger rows;
  - valid synthetic aliases still served;
  - unaffected live aliases (`smoke-mock`, `mockery` and similar) and existing physical and virtual routing.
- **Modified assertion:** in `tests/unit/test_gateway.py::test_guard_rejections_do_not_call_provider`, the `replay` and `record` cases moved to `test_unavailable_modes_never_call_provider`, which expects the explicit `ExecutionModeUnavailableError` instead of `ZeroCostPolicyError`.

### Docker validation

`scripts/validate_docker.sh` step 6/8 drives the default MOCK image over HTTP inside the `--network none` container:

- the catalog, deterministic text, the two-turn tool flow and JSON;
- 429, 503, 504, 502 and 404 responses;
- 400 for streaming and 401 without a key;
- the synthetic header;
- no quota database created.
