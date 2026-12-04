# M06 — Agent Compatibility report

> **Final owner decision (2026-12-04):** M06 and M06.1 are **VALIDATED (scoped)** and M06.2 is **VALIDATED**, within the v0.1.0 capability matrix of [M06_VALIDATION_REPORT §27.10–§28](M06_VALIDATION_REPORT.md). The original live criterion (zero `UNKNOWN` reservations) was **not met**; the owner explicitly accepted the narrower scope with documented limitations.
>
> Earlier decision (2026-12-03, superseded): M06 remained READY_FOR_REVIEW until owner-operated live validation was complete ([procedure](../LIVE_VALIDATION.md)).

## 1. Executive summary

**Status: READY_FOR_REVIEW** for the locally tested implementation, subject to owner review; not VALIDATED. M06 adds bounded function-tool conversations, capability-aware routing, constrained JSON output, OpenAI-compatible SSE, quota-safe cancellation handling, and offline OpenAI SDK and LangChain workflows. M06.1 adds opt-in Gemini native non-streaming continuation with bounded, target/client/history-bound preservation of original signed parts. Gemini tool streaming remains disabled. No M06 live inference was performed. Only the owner may mark a milestone VALIDATED; previous milestones and the proposed license retain their existing status.

## 2. M05 baseline validation

Before changes: clean-environment `.venv-local/bin/pytest -q`: **245 passed**; Ruff lint and format passed; `docker compose config --quiet` passed. The repository has no baseline commit: project files appeared untracked. No private owner environment file was opened and no actual API key was accessed.

## 3. Files created

- `src/zerocost_gateway/providers/streaming.py`, `src/zerocost_gateway/core/streams.py`.
- `tests/unit/test_agent_contracts_m06.py`, `tests/integration/test_agent_m06.py`, `tests/integration/test_stream_m06.py`.
- `examples/openai_tool_agent.py`, `examples/langchain_tool_agent.py`, `examples/openai_stream.py`.
- `docs/M06_AGENT_COMPATIBILITY.md`, `docs/milestones/M06_REPORT.md`.

M06.1 adds `src/zerocost_gateway/providers/gemini_native.py`, `providers/gemini_continuation.py`, `tests/integration/test_gemini_continuation.py`, `tests/unit/test_gemini_continuation_store.py`, and `docs/decisions/010-gemini-continuation.md`.

## 4. Files modified

Application: `src/zerocost_gateway/domain/contracts.py`, `config/registry.py`, `core/service.py`, `main.py`, `security/dispatch.py`, `quotas/estimator.py`, `providers/http_adapter.py`, `providers/litellm_adapter.py`, `settings.py`. Existing regression: `tests/unit/test_gateway.py` updates the old domain-level assertion that all streaming is invalid to reject non-boolean streaming values; the existing API assertion that unconfigured legacy streaming fails remains intact. Configuration/dependencies: `.env.example`, `config/gateway.example.yaml`, `pyproject.toml`, `uv.lock`. Documentation: `README.md`, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`, `docs/DEPENDENCY_SECURITY_REVIEW.md`.

M06.1 additionally modifies `domain/errors.py`, `examples/openai_tool_agent.py`, `docs/M06_AGENT_COMPATIBILITY.md`, and this report. Recovery additionally changed the Gemini continuation store, its unit and integration tests, the compatibility and M02 configuration guides, and the roadmap. Existing M06 files listed above were extended without adding dependencies or editing owner-local configuration.

## 5. Agent compatibility architecture

The API validates bounded agent requests and invokes the existing completion service, registry, fail-closed guard and target-bound quota dispatch. Tools are data only; the gateway never executes them. Each provider attempt has a unique bound reservation. A bounded SSE bridge streams normalized chunks from one approved upstream request and signals successful completion only after upstream termination and accounting.

## 6. Public request contracts

The API supports system/user/assistant/tool messages, assistant function calls, tool results, `tools`, named or standard `tool_choice`, `stream`, optional supported `stream_options.include_usage`, and text/JSON response formats. `max_completion_tokens` is accepted as an alternative to `max_tokens`; sending both is rejected. Unknown fields, multimodal content, provider-supplied URLs or credentials, built-in tools and unsupported combinations fail explicitly. `parallel_tool_calls` and strict function schemas are not implemented.

## 7. Tool calling implementation

Typed function definitions and tool calls preserve function names, IDs and JSON-string arguments. Limits exist for tool count, definition bytes, schema size/depth, call count, arguments, result size and total request size. External schema references are rejected. Generated arguments are not executed or interpreted as authorization. Required and named choices, multiple calls and histories each require explicit model-specific capabilities.

## 8. Multi-turn history validation

Tool result IDs must refer to pending calls; duplicate calls/results, missing results, invalid roles and malformed arguments are rejected. Multiple calls and successive complete turns are supported. Assistant content may be null with tool calls. No artificial user/assistant alternation is imposed.

## 9. Provider capability matrix

The detailed [matrix](../M06_AGENT_COMPATIBILITY.md#status-and-capability-matrix) separates provider adapters from configured upstream and gateway model assertions. Groq and OpenRouter have offline-verified tool and streaming implementations gated per model/route. Gemini non-streaming native tool continuation and text streaming are offline verified; tool streaming is disabled. No M06 feature is live verified, and no model-specific free eligibility is assumed.

## 10. Provider-specific translations

Non-streaming Groq uses the existing LiteLLM handler with an expanded exact body allowlist; Groq streaming uses a direct, fixed-endpoint single-attempt HTTPX adapter. OpenRouter uses explicit model/upstream selection, no fallback, `require_parameters`, and zero input/output/per-request ceilings. Both normalize OpenAI-compatible tool messages. For an explicitly configured Gemini signature policy, non-streaming Gemini requests use the official fixed native `generateContent` endpoint; the existing OpenAI-compatible adapter remains for models without that opt-in. The native adapter preserves ordered signed parts and maps results back to native call names and optional native IDs. Reviewed 2026-12-02: [Gemini generateContent API](https://ai.google.dev/api/generate-content), [Gemini function calling](https://ai.google.dev/gemini-api/docs/function-calling), [Gemini thought signatures](https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures), [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), [Groq tool calling](https://console.groq.com/docs/tool-use/local-tool-calling), and [OpenRouter client tools](https://openrouter.ai/docs/guides/features/tool-calling).

## 11. Conversation continuity policy

Virtual aliases return the selected physical alias. Tool histories on virtual aliases are denied; clients must pin subsequent turns to that physical alias. Gemini's process-local store binds original native parts to the exact target fingerprint, gateway authentication principal, conversation prefix and assistant message; a reserved public ID namespace prevents unmodified Gemini call histories from being routed to other providers. Missing, changed, expired or cross-target state is denied. A client can retype content as unrelated input, but cannot reuse hidden native state for another binding. Identical repeated native responses reuse their existing entry without extending its expiry; identical public responses with different hidden metadata are rejected to avoid ambiguous restoration. A single gateway key is one principal; people sharing it are not isolated. State expires after 600 seconds or process restart and requires the same worker. See [ADR 010](../decisions/010-gemini-continuation.md).

## 12. Agent-aware routing

Mandatory capability checks exclude incompatible candidates before ranking, with separate upstream and gateway model assertions. A disabled illustrative `agent-free` alias was added. A test gives a text-only target higher priority and confirms that a tool request selects the lower-priority compatible target, with no call to the text-only provider.

## 13. Token estimation changes

The approximate estimator includes complete serialized message history, tool-call arguments and results, tool definitions and schemas, tool choice, structured response formats and the full prepared Gemini native body including signatures, plus framing and safety margin. Integration tests exercise tool-heavy quota denial and native metadata demand. Estimates remain local approximations, not provider-authoritative accounting.

## 14. Structured output support

`text`, `json_object`, and a bounded `json_schema` subset are supported for explicitly asserted Groq/OpenRouter models. Regex, references, schema composition and other costly features are rejected; structured output combined with tools or streaming is unsupported. Completed JSON must be an object; schema validation occurs after usage reconciliation and causes a safe error without repair inference on mismatch.

## 15. Streaming architecture

The SSE bridge has a bounded queue and finite total provider timeout. It validates stable upstream identifiers, chunk roles and types, rewrites the physical public model alias, and preserves actual usage when supplied. Explicit `stream_usage` capability is required when requesting `include_usage`. The parser implements a bounded single-data-line subset and fails closed for unsupported encodings. Fixed endpoints, TLS, no environment proxy, no redirect and no transport retry remain enforced.

## 16. Streaming tool-call handling

The bridge forwards indexed, interleaved function-call fragments and validates assembled IDs, names and JSON-object arguments before successful termination. The actual OpenAI SDK reconstructs two interleaved synthetic calls in an offline integration test. Tool-call streaming and multiple calls require explicit model-specific assertions. Clients must treat all received fragments as untrusted until complete.

## 17. Streaming quota reconciliation

The normal M05 reservation and one-time durable dispatch precede streaming, without an open SQLite transaction for the lifetime of the response. Actual final provider usage is reconciled when available. Missing usage remains conservative; active concurrency slots remain reserved while the provider is running and are released only when completion is established. UNKNOWN accounting and recovery follow [M05](../M05_SECURITY.md#manual-recovery-of-uncertain-concurrent-slots).

## 18. Cancellation and failure semantics

Cancellation, timeout, malformed chunks and upstream disconnect do not cause a second dispatch. Ambiguous active requests remain UNKNOWN with the concurrency marker held. A permitted independent 429 fallback can occur before streaming starts; tests check distinct bound reservations. After streamed output, errors are sanitized SSE events and the connection ends without a successful `[DONE]`; the HTTP status cannot be changed after headers. No automatic stream restart or paid fallback exists.

## 19. Security regression results

M00–M05 tests continue to pass. Synthetic tests cover capability and evidence denial with zero calls, tool-schema/reference rejection, bounded input, quota exhaustion, exact Groq/OpenRouter endpoints, explicit credentials and pricing restrictions, no post-partial fallback, held concurrency, cancellation and timeout. Tool content and secrets are excluded from gateway operational logs. The OSV query found no matches in 87 locked PyPI package/version entries on 2026-12-02; this is not certification, and previous Debian/runtime risks remain documented.

M06.1 adds target, client, prefix and modified-argument binding checks; metadata payload integrity, expiration, capacity, restart and concurrent-access tests; signature bypass rejection; exact native part ordering; quota/evidence denials with zero subsequent calls; and expiry after quota dispatch but before network execution. Native assistant parts may contain sensitive response content in memory; no credentials or user-message histories are stored, and metadata is not logged or returned publicly.

## 20. OpenAI SDK compatibility

`openai 3.61.0` was exercised against the in-process ASGI gateway: a two-turn function-tool interaction with two distinct SQLite reservations, text SSE, interleaved tool deltas and final usage. The SDK used synthetic gateway credentials and `max_retries=0`. The owner-operated standalone example permits at most two bounded requests and executes only a validated local lookup.

M06.1 separately exercises an actual OpenAI SDK two-turn Gemini native workflow, with two distinct quota reservations and exact signature restoration, against the gateway ASGI interface and mocked native HTTPS transport.

## 21. LangChain compatibility

`langchain-openai 1.8.5` and `langchain-core 1.8.5` were exercised with `ChatOpenAI`, tool binding, a parsed function call, `ToolMessage` and a follow-up through the local ASGI gateway and mocked OpenRouter transport. The test disables LangSmith tracing and blocks real sockets. This is coverage of that workflow and these versions, not a claim of all LangChain/LangGraph features. The standalone example uses the same restricted pattern.

M06.1 also verifies the actual LangChain two-turn Gemini workflow through ASGI and mocked native HTTPS, including normalized SDK argument formatting and exact stored native signature restoration.

## 22. Examples created

`examples/openai_tool_agent.py`, `examples/langchain_tool_agent.py` and `examples/openai_stream.py` are explicit `--live` local-gateway examples, never CI live tests. The two-turn examples use a harmless allowlisted client-side lookup; the streaming example reconstructs calls but does not execute them. The OpenAI tool example prints model, call ID, local result, final text, request durations and available usage.

## 23. Dependencies changed

`jsonschema>=4.26,<5` is now an explicit runtime dependency, previously present transitively; `langchain-openai==1.8.5` is in the optional `examples` group. `uv.lock` resolves 88 packages including the project. LiteLLM remains pinned at 1.111.1. LangChain is absent from the production `--no-dev` image. See [dependency review](../DEPENDENCY_SECURITY_REVIEW.md#m06-dependency-update--2026-12-02).

## 24. Recovery and commands executed

The project has no baseline commit: `git status --short` shows project files as untracked. Consequently the previously reported 19 changed files cannot be independently reconstructed as a Git diff. Sections 3–23 summarize the implementation recovered from code, tests and existing documents; historical baseline and OSV statements are prior-session reports, not rerun by this recovery. No credential files were opened and no live inference was performed.

The prior report simultaneously said continuation existed and was absent, and gave conflicting readiness statuses. Those stale claims are corrected below. Recovery found that repeated identical Gemini text responses were rejected after inference because their continuation index already existed. The store now reuses an integrity-checked, byte-identical entry, releases its reserved slot, and keeps the original expiry. Different hidden metadata for the same public transcript remains rejected. Unit and ASGI integration tests cover the behavior and two committed reservations.

Commands run in this recovery:

- `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q`
- `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_gemini_continuation.py tests/unit/test_gemini_continuation_store.py`
- `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q tests/integration/test_agent_m06.py::test_openai_two_turn_tool_workflow tests/integration/test_agent_m06.py::test_langchain_tool_workflow_local_only tests/integration/test_gemini_continuation.py::test_openai_gemini_two_turn_signature_roundtrip tests/integration/test_gemini_continuation.py::test_langchain_gemini_tool_workflow tests/integration/test_stream_m06.py::test_openai_sdk_stream_one_dispatch`.
- `.venv-local/bin/ruff check .` and `.venv-local/bin/ruff format --check .`.
- `docker compose config --quiet`, `docker compose build`, `sh -n /private/tmp/m061-docker-validation.sh`, and `sh /private/tmp/m061-docker-validation.sh`. The daemon required sandbox escalation; build dependencies were downloaded from package/image registries, not providers.

## 25. Actual recovery test results

- Full offline suite: **315 passed in 6.06 seconds**. The baseline cited by the owner was 284; the full recovery run after the fix is the evidence for the current tree. Pytest blocks outbound sockets and DNS and uses mocked provider transports.
- Focused Gemini continuation: **31 passed in 1.32 seconds**, including binding, signature, expiration, capacity, accounting and denial cases.
- Five selected actual OpenAI SDK and LangChain workflow/streaming tests: **5 passed in 0.75 seconds** using ASGI and mocked upstreams. These versions and workflows are the scope of the compatibility claim.
- Ruff lint: **passed**. Format: **87 files already formatted**.

## 26. Docker validation

Compose configuration and the final post-fix image build passed. The temporary script passed `sh -n` and was independently inspected: both containers use `/app/data/quotas.sqlite3`, the uvicorn invocation has one `-m`, and urllib responses use `response.status`. None of the three alleged errors was present; the script was not changed. Two `--network none` containers and a temporary volume verified UID 10001, a persisted synthetic target-bound reservation, schema version 3, absence of optional LangChain, unauthorized model-list rejection, and health/version over container loopback. The script removes its volume on exit. No real credentials or inference were used.

## 27. Specification deviations and limitations

- Gemini continuation is implemented only for explicitly configured `required`/`optional` signature policies and non-streaming native requests. Without a policy, tool history is denied. Gemini tool streaming and named/required tool selection remain disabled; live behavior is unverified.
- Gemini state is sensitive process-local memory, limited to 128 entries, 64 KiB each and 600 seconds. Expiry, restart, a different worker, ambiguous hidden metadata or a changed binding can prevent continuation. Use a single process or sticky instance. Clients sharing one gateway key share one principal.
- Groq streaming uses direct HTTPX; JSON Schema is a conservative subset, combined tools/structured output and structured streaming are rejected, and virtual-alias tool histories require physical pinning. SSE accepts the tested bounded subset.
- Local estimates and configured evidence do not establish free eligibility, actual remaining provider quota or billing protection. Provider-side controls and fresh owner verification are necessary. Prior M05 and earlier reports remain READY_FOR_REVIEW, not owner VALIDATED; their historical statuses were not changed.

## 28. Acceptance criteria matrix

| Criterion | Status | Evidence / limitation |
| --- | --- | --- |
| Full offline regression, lint and format | PASS | 315 tests; Ruff lint and format pass |
| Function calling, histories, capability routing and physical pinning | PASS | Offline contracts and integration tests |
| Gemini native non-streaming continuity | PASS | 31 focused offline tests; explicit model policy required; streaming tools disabled |
| OpenAI SDK and LangChain compatibility | PASS | Five selected ASGI/mocked-transport tests; covered versions and workflows only |
| Structured output and supported streaming | PASS | Offline bounded subset; interrupted streams do not retry |
| Security and quota accounting | PASS | Offline guard, reservation, usage, denial and cancellation tests; not an external billing guarantee |
| Docker and documentation | PASS | Rebuilt image, isolated two-container validation and this report |
| Live provider behavior and billing controls | NOT VERIFIED | Owner-operated smoke and independent provider-side verification required |
| M06 ready for review | PASS | Implementation and requested local checks completed; owner validation outstanding |
| M07–M09 remain TODO | PASS | No next milestone work begun |

## 29. Exact owner-operated live smoke instructions

**Not executed by the assistant.** Credentials alone do not authorize a target or establish free eligibility. Before running any provider, independently verify its current account/model authorization, free eligibility, provider-side no-charge controls, actual rate-limit scopes, quota evidence, pricing, context and tool capabilities. For owner-attested use the existing guard requires no registered payment method, explicit local authorization and evidence no older than 24 hours. OpenRouter additionally requires the exact approved upstream, disabled BYOK/fallback and zero pricing assertions. Configure each target separately as described in [M02](../M02_CONFIGURATION.md), [M03](../M03_QUOTAS.md), [M05](../M05_SECURITY.md) and [M06](../M06_AGENT_COMPATIBILITY.md); do not copy evidence between providers. Gemini requires the verified `gemini_signature_policy` plus tool/history assertions. Use a private `config/gateway.local.yaml`; the example registry is disabled. Install the locked example group with `UV_PROJECT_ENVIRONMENT=.venv-local uv sync --locked --all-groups` before the smoke and use a Python/OpenSSL combination accepted by the local launcher.

The following zsh example handles **one selected provider at a time**. Configure its credential `secret_reference` as `EXAMPLE_PROVIDER_KEY`, replace `YOUR_PHYSICAL_ALIAS` with its exact configured physical alias, and run in a trusted local terminal. The hidden prompt keeps the provider key out of command history. Never paste either key into chat. Do not source `.env.owner-local` or `.env.local` for this procedure; they are not automatically loaded.

```zsh
env -i PATH=/usr/bin:/bin TERM="${TERM:-dumb}" /bin/zsh -f
cd /path/to/zero-cost-llm-gateway   # your local clone
read -rs 'EXAMPLE_PROVIDER_KEY?Provider key (hidden): '
print
export EXAMPLE_PROVIDER_KEY
ZEROCOST_GATEWAY_API_KEY="$(.venv-local/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ZEROCOST_GATEWAY_API_KEY
export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml
export ZEROCOST_EXECUTION_MODE=live ZEROCOST_LIVE_INFERENCE_ENABLED=true
export ZEROCOST_PAID_FALLBACK_ENABLED=false ZEROCOST_VERIFICATION_SOURCE=owner_attested
.venv-local/bin/python -m zerocost_gateway.local_server &
GATEWAY_PID=$!
for attempt in {1..30}; do
  curl --noproxy '*' -fsS http://127.0.0.1:8000/health && break
  sleep 1
done
if curl --noproxy '*' -fsS http://127.0.0.1:8000/health; then
  .venv-local/bin/python examples/openai_tool_agent.py --model YOUR_PHYSICAL_ALIAS --tool-choice auto --live
else
  print 'Gateway health check failed; no smoke request sent.'
fi
kill "$GATEWAY_PID"
wait "$GATEWAY_PID" 2>/dev/null
unset EXAMPLE_PROVIDER_KEY ZEROCOST_GATEWAY_API_KEY GATEWAY_PID
exit
```

Run the smoke command only if the health check succeeds. It makes at most two bounded inference requests and executes one allowlisted synthetic local lookup; `auto` may return no call, in which case the example stops after the first request. The client uses no provider key and disables SDK retries. Repeat the entire clean-shell procedure only after separately verifying and configuring each of Groq, Gemini or OpenRouter. Stop and investigate any denial, unexpected billing or provider behavior; do not bypass the guard. Owner-side environment secrets can be visible to privileged or same-user processes.

## 30. Next action

The owner reviews M06 and previous milestone statuses. Do not start M07 until the owner validates the applicable milestone. Live smoke remains separately owner-operated and NOT VERIFIED.
