# H00 — Hackathon Readiness Review

Date: 2026-12-07. **Status: VALIDATED** (owner, 2026-12-07, within the documented scope: a review and plan only; no live result). H01 is IN_PROGRESS. Target event: Agent Stack 48 hackathon, 2026-12-11.

Scope: a review, an offline analysis and a plan for a limited development cycle on the branch `hackathon-readiness`. The cycle starts from `main` at `51a9df1` (the released `v0.1.0` plus its publication records). This is **not** a v0.2.0 release.

What was done:
- `main` was confirmed clean and identical to the public `main` (`51a9df1`). The public `v0.1.0` tag is the unchanged tag object `36f8259` on `6f7ce84`.
- The branch `hackathon-readiness` was created from `main`. Nothing was merged or pushed.
- The M06 validation report, the live runbook, the capability matrix, the agent-compatibility guide, ADR 010, the routing guide, the relevant adapters and their tests were read.
- Offline probes were run (section 4.1): the OpenAI SDK 3.61.0 and LangChain (`langchain-openai` 1.8.5) against the real gateway application in-process, with mock provider transports, synthetic keys and temporary databases. The probe files stay in the session scratch area and are not part of the repository. H01 proposes turning them into tests.
- The runtime versions were inspected without network access (section 6).

What was not done:
- no production code, test, configuration, schema or dependency change; this report is the only new file;
- no provider request, credential access or owner database access;
- no system environment change;
- no commit, push, merge, tag or release;
- no change to `v0.1.0`.

Evidence labels used below:
- **LIVE (owner-reported):** M06 live results, as recorded in [M06_VALIDATION_REPORT](../milestones/M06_VALIDATION_REPORT.md).
- **OFFLINE (suite):** the committed test suite.
- **OFFLINE (H00 probe):** observed in this review against the gateway application, with synthetic transports.
- **NOT VERIFIED:** no evidence.

## 1. Executive summary

**Ready today:**
- **Non-streaming tool calling.** Live-verified for two turns on Groq and on Gemini (native continuation). The gateway logic for longer loops is provider-independent and works offline, but loops of 5 to 20 turns have **not** been run live.
- **Agent frameworks.** The OpenAI SDK and LangChain work offline for the common paths:
  - sequential tool calls;
  - two parallel calls answered in any order;
  - LangChain `ToolMessage`;
  - flat structured output through `json_schema`.

**Main risks for the hackathon.** None of them needs a large change, and several need no code at all.

1. **Virtual aliases cannot carry an agent conversation** (F01, P0).
   - The gateway refuses tool history on a virtual alias, by design.
   - A framework that keeps sending the same model name fails at the second turn.
   - Fix: configure agents with a **physical** alias. This is configuration and documentation only.
2. **Output budgets** (F04, P1).
   - SDKs and LangChain send no `max_tokens` by default, so the gateway uses 128.
   - The gateway-wide cap is 256. GPT-OSS reasoning can consume the whole budget.
   - Fix: explicit budgets and configuration; no code.
3. **Conservative reservations in long loops** (F05, P1).
   - The estimator reserves 1.25 tokens per request byte.
   - For a 20-turn loop, this is roughly four to five times the real prompt size (section 8).
   - This can exhaust local token limits that were sized from provider limits.
   - Fix: measure during the campaign before changing anything.
4. **Gemini continuation window** (F12, P1).
   - Every earlier assistant turn must still be in the in-memory store. Entries expire 600 s after they are written, and reading them does not extend that.
   - A Gemini agent conversation must therefore finish within about 10 minutes of its first model turn.
   - The store holds at most 128 entries per process.
5. **Request shapes the gateway refuses with `400` today** (F02, F03, F07):
   - `parallel_tool_calls`, used by LangChain `with_structured_output(method="function_calling")`;
   - optional and nested Pydantic models in structured output (`anyOf`, `$ref`);
   - message `name`, used by LangGraph multi-agent patterns;
   - list content parts.

   Narrow fixes are possible. Each touches a validation boundary, so each needs an owner decision.

**Recommendation for the hackathon:**
- Use **Groq** for tool loops and structured output.
- Use **Gemini** for short native tool continuations only.
- Keep **OpenRouter** text-only unless a newly verified endpoint passes a diagnostic run.
- Run streaming agent loops only on Groq, after the non-streaming path passes.

## 2. Current capability inventory (v0.1.0)

| Provider and tested model | Capability | Status | Evidence |
| --- | --- | --- | --- |
| Groq `openai/gpt-oss-20b` (LiteLLM) | Text | LIVE (owner-reported) | M06 §17–§20 |
| | Two-turn non-streaming tool agent | LIVE (owner-reported) | M06 §20.1, §27.1 (D2) |
| | Agent loops of 5 to 20 turns | NOT VERIFIED live; OFFLINE (H00 probe) through the shared gateway path | §4.1 |
| | Text streaming | LIVE (owner-reported) | M06 §23.1 |
| | Streamed tool-call reconstruction (one call, `{}` arguments) | LIVE (owner-reported) | M06 §26.1 |
| | Complete streaming agent loop | NOT VERIFIED live; OFFLINE (suite) | `test_stream_m06.py` |
| | `json_object` | OFFLINE (suite) | `test_groq_reasoning_suppression.py` |
| | `json_schema` | OFFLINE only through the shared body path; **no Groq-specific transport test** | M06 §17.3 |
| Gemini `gemini-3.5-flash-lite` (native `generateContent`) | Text | LIVE (owner-reported) | M06 §19 |
| | Two-turn native tool continuation with signatures (`required`) | LIVE (owner-reported) | M06 §23.1 |
| | More than two turns, and parallel calls | NOT VERIFIED live; OFFLINE (suite) | `test_gemini_continuation.py` |
| | Text streaming | DEFERRED: usage arrives before the finish event | M06 §25–§26 |
| | Tool streaming, named or required `tool_choice`, structured output | UNSUPPORTED by design | `security/dispatch.py:127-147` |
| OpenRouter (Flint free endpoint) | Text | LIVE (owner-reported) | M06 §20.1 |
| | Tools | DEFERRED: upstream 404; the endpoint does not list `tool_choice` | M06 §21 |
| | Streaming | DEFERRED: reasoning delta fields | M06 §26.1 |
| OpenRouter (Nemotron free endpoint, reasoning excluded) | Tools | DEFERRED: `invalid_tool_call`, root cause not established | M06 §23.1 |
| Routing | Capability-aware virtual selection, physical pinning, pre-dispatch quota exhaustion | LIVE (owner-reported) | M06 §27.1 |
| | Fallback after an upstream 429 | OFFLINE only | `test_routing.py` |

The capability gate is unchanged: a capability is used only when the model asserts it in **both** `upstream_capabilities` and `gateway_capabilities` ([CAPABILITIES.md](../CAPABILITIES.md)).

## 3. Outstanding provider issues

**Classification**
- **Gateway defect:** wrong gateway behaviour; it needs a code fix.
- **Gateway design limit:** the gateway behaves as designed, but the design restricts the use.
- **Upstream limitation:** caused by the provider, the endpoint or the model.
- **Unknown:** the cause has not been established.

### 3.1 Groq

| Issue | Classification | Finding |
| --- | --- | --- |
| Multi-turn tool calling | Fixed in M06 (gateway defect: LiteLLM omitted `content: null`) | `_canonical_messages` fix, M06 §17.2; two turns live PASS. No known open defect. Longer loops are NOT VERIFIED live. |
| Streamed tool-call reconstruction | No defect known | One call live PASS. Several interleaved calls are verified only offline (`test_interleaved_stream_tool_calls_and_usage`). |
| Complete streaming agent loop | No defect known; never run live | Needs `streaming`, `tool_call_streaming` and `tool_history` asserted. Lower priority than non-streaming (owner instruction). |
| Structured output | Test gap | `json_object` is tested on the Groq path. `json_schema` has no Groq-specific transport test. Before asserting `json_schema_output`, re-read Groq's current structured-output documentation for this model; H00 did not check it. |
| Long conversations | Gateway design limits plus a model limitation | Reasoning tokens count against `max_tokens` (M06 §17.7), and with the default budgets (F04) a turn can finish with no text or a truncated call. Long loops also hit the reservation estimate (F05) and the request size limit (F06). |
| Reasoning suppression | Partly verified | `include_reasoning: false` was live-confirmed for tool calls (M06 §20.1). It is not confirmed for JSON mode or streaming. If reasoning comes back anyway, the gateway still refuses it (fail closed). |
| Malformed generated tool calls | Upstream limitation, handled conservatively | An upstream 4xx becomes `502 provider_response` (`upstream_http_rejection`) with the reservation `UNKNOWN`. A 200 response with an invalid call becomes `invalid_tool_call`, also `UNKNOWN`. Clients must not retry automatically. |

### 3.2 Gemini

| Issue | Classification | Finding |
| --- | --- | --- |
| Native tool continuation | Works; live for two turns | ADR 010. Each turn needs the earlier assistant turns from the store (`providers/gemini_native.py:62`). |
| Thought-signature preservation | Works | Signatures are stored server-side, never sent to clients, and never synthesized. They are covered by roughly 20 offline tests. Signatures over several parallel calls are NOT VERIFIED live. |
| Streaming usage accounting | Upstream behaviour meets a strict gateway rule (DEFERRED) | Gemini sends `usage` before the finish event, and whether the value is cumulative is undocumented. The gateway refuses this (`usage_before_finish`, `providers/streaming.py:304`) rather than guess. Changing it needs live evidence and a documented rule for which value is final. |
| Streaming termination | Same root cause | The stream fails after text has been delivered, and the reservation stays `UNKNOWN`. |
| Structured output | Gateway design limit (not implemented) | JSON output is allowed only for Groq and OpenRouter (`security/dispatch.py:146`). Gemini's native `responseSchema` is not mapped. |
| Continuation expiry and capacity | Gateway design limit | Hard-coded limits (`providers/gemini_continuation.py:29`): 600 s from write with no refresh, 128 entries, 64 KiB per entry. Every model turn uses one entry, and a restart loses them all. See F12. |
| Virtual selection followed by native continuation | NOT VERIFIED live | OFFLINE (suite) `test_virtual_initial_request_pins_physical_gemini_for_continuation`. |

### 3.3 OpenRouter

| Issue | Classification | Finding |
| --- | --- | --- |
| Invalid tool calls (Nemotron) | **Unknown** | Upstream 200, then `invalid_tool_call`. Response bodies are never logged, and the reason code does not say which rule failed (`providers/litellm_adapter.py:347`). Candidates, none confirmed: an extra key on the call object (for example `index`), empty or non-object `arguments`, arguments that are not a string, a missing `id`, or a name outside the allowed pattern. The metadata check runs first and did **not** fire, which suggests reasoning exclusion was honoured on that response. |
| Tool declaration translation | No defect | Tools are forwarded exactly as supplied, and `tool_choice` is never rewritten (`test_openrouter_tool_choice_is_forwarded_exactly_with_require_parameters`). |
| Tool argument normalization | Gateway design limit | There is none. Arguments must be a JSON object string. Any normalization would change model output and is an owner decision. |
| Reasoning metadata | Handled | The response is refused if metadata comes next to tool calls. `openrouter_reasoning: exclude` is available per model (M06 §22). |
| Streaming | Upstream behaviour meets a strict gateway rule (DEFERRED) | Reasoning delta fields are refused. Streaming with exclusion is NOT VERIFIED. |
| Model-specific capabilities | Upstream limitation | Supported parameters differ per endpoint and change over time. Re-read the endpoint metadata on the day of any test. |
| Endpoint restrictions | Upstream limitation, probable | Flint: a 404 under `require_parameters: true` because the endpoint does not list `tool_choice` (M06 §21; probable, not confirmed). The `only` pinning, `allow_fallbacks: false` and zero `max_price` stay. |

### 3.4 Cross-cutting: finish reason

`normalize_response` requires `finish_reason: "tool_calls"` exactly when calls are present (`providers/litellm_adapter.py:332`). A provider that returns `stop` together with tool calls is refused (`finish_reason_mismatch`, `UNKNOWN`). It has not been seen live on the tested Groq and Gemini paths. It is a candidate cause for any new OpenRouter endpoint.

## 4. Agent framework compatibility

### 4.1 Offline probe results (H00)

**Setup**
- The gateway application ran in-process with an OpenRouter-path mock transport.
- The synthetic model asserted these capabilities: `tool_calling`, `tool_history`, `multiple_tool_calls`, `json_output`, `json_schema_output`.
- The request contract is provider-independent, so these results apply to every adapter.
- Each refusal below is an HTTP `400 invalid_request`, sent before any reservation or outbound request.

| Client pattern | Result |
| --- | --- |
| OpenAI SDK: append the returned `ChatCompletionMessage` object | Accepted |
| OpenAI SDK: append `message.model_dump()` | **400** (null `refusal`, `annotations`, `audio` and `function_call` keys) |
| OpenAI SDK: append `message.model_dump(exclude_none=True)` or `model_dump(exclude_unset=True)` | Accepted |
| Two parallel calls, results answered in the reverse order | Accepted |
| Assistant `content: ""` with `tool_calls` (LangChain) | Accepted |
| LangChain `bind_tools`, two parallel calls, two `ToolMessage` replies | Accepted. Body keys: `model`, `messages`, `tools`, `max_tokens`, `stream` (plus the gateway's OpenRouter `provider` block upstream) |
| LangChain `ToolMessage(name=...)` (as LangGraph's `ToolNode` sets it) | Accepted (`langchain-openai` does not send the name for tool messages) |
| LangChain `AIMessage(name=...)` (multi-agent patterns) | **400** (`name` field) |
| `ToolMessage` or user message with list content parts | **400** |
| `developer` role | **400** |
| `parallel_tool_calls` (true or false); LangChain `bind_tools(parallel_tool_calls=False)` | **400** |
| LangChain `with_structured_output(method="function_calling")` | **400**: it sends `parallel_tool_calls: false` with a named `tool_choice` |
| LangChain `with_structured_output()` (default `json_schema`) and `method="json_mode"`, flat model | Request accepted. Body: `strict: true`, `additionalProperties: false`. The mock answer was not JSON, so the gateway's post-check returned `502`, as designed. |
| OpenAI SDK `chat.completions.parse` with a flat Pydantic model | Accepted and parsed |
| `parse` with an `Optional[...]` field (`anyOf`), or a nested model (`$defs`/`$ref`) | **400** |
| OpenAI `pydantic_function_tool` (`strict: true` on the function) | **400** |
| `seed`, `user`, `n`, `metadata`, `store`, `presence_penalty`, `reasoning_effort` | **400** each. LangChain and the OpenAI SDK do not send them by default. |
| No `max_tokens` | Accepted; **128** is forwarded upstream |
| `max_tokens: 1024` with default settings | **403** (`unsafe_request_bounds`, above the 256 gateway cap) |
| LangChain `astream()` | Sends `stream: true` with no `stream_options`. With `stream_usage=True` it sends `include_usage`, which needs `stream_usage` asserted. |

**Sequential loop with 1.5 KiB tool results** (synthetic 4096-token context window): it fails at turn 3 with `unsupported_capability`, because the estimated context exceeds the window.

**Loops with a 131072-token context window:**

| Turns × result size | Outcome |
| --- | --- |
| 20 × 1.5 KiB | Passes; the last body is 33 KB |
| 40 × 200 B | Passes; 79 messages |
| 20 × 4 KiB | Fails at turn 17 with `413 request_too_large` (64 KiB default limit) |

### 4.2 Compatibility by area

| Area | Status | Notes |
| --- | --- | --- |
| Sequential tool calls | Works (offline; two turns live) | |
| Parallel calls and several calls per response | Works when `multiple_tool_calls` is asserted | Results may come back in any order. Gemini keeps the native order. The `parallel_tool_calls` control is refused (F02). |
| Tool call identifiers | Preserved unchanged | Unique within a conversation, at most 128 characters. The `gmc_` prefix is reserved for Gemini. |
| Assistant and tool message ordering | Enforced | Every call must be answered before the next non-tool message; missing or duplicate results are refused. |
| JSON arguments | Strict | Arguments must be a JSON object string of at most 16 KiB. `NaN` and `Infinity` are refused. Invalid arguments from a provider leave the reservation `UNKNOWN`. |
| Structured response parsing | Flat schemas only | `anyOf`, `$ref`, `pattern`, `format` and other constructs are refused. JSON output cannot be combined with tools or streaming (F03). |
| Streaming tool-call assembly | Works on Groq (one call live; several offline) | Gemini: unsupported. OpenRouter: deferred. |
| Agent cancellation | Streams: covered offline | A cancelled or interrupted stream ends with no `[DONE]`. The reservation stays `UNKNOWN`, and where completion is uncertain the **concurrency slot stays held** until the manual recovery step (F09). Non-streaming client cancellation is NOT VERIFIED offline. |
| Context growth over turns | Bounded | Limits: 128 messages (hard), 64 KiB request body by default (`ZEROCOST_MAX_REQUEST_BYTES`, up to 1 MiB), 64 KiB per tool result, and the model context window under the conservative estimate. |
| LangGraph | **NOT VERIFIED** | Not installed in the reviewed environment. It uses `langchain-openai` underneath, so the LangChain results apply. Its multi-agent patterns may set `AIMessage.name` (400 today), and some prebuilt agents may send `parallel_tool_calls`; neither is verified. |
| Direct HTTP clients | Works | Clients must send only the documented fields ([M06_AGENT_COMPATIBILITY.md](../M06_AGENT_COMPATIBILITY.md)). Unknown fields are refused rather than ignored. |

## 5. Routing and agent continuity

| Question | Answer | Evidence |
| --- | --- | --- |
| Requests that need tool calling, structured output or streaming | Handled. The planner runs `enforce_capabilities` on every candidate and excludes targets that lack a capability. Nothing is downgraded. | `routing/planner.py`; `test_virtual_tool_routing_excludes_higher_priority_text_target`; live D2 |
| Provider quota exhaustion | Handled before dispatch: the next eligible target is used, and no provider attempt is counted. | Live D3 (M06 §27.1) |
| Provider cooldown | A target cooldown from a 429 `retry-after` excludes the target at evaluation, and again at the final dispatch check. Fallback after a dispatched 429 needs `allow_rate_limit_fallback` and an explicitly verified independent pair. | `docs/M04_ROUTING.md`; offline only |
| Independent agent tasks | **Already supported.** Each new conversation (no tool history) on a virtual alias is evaluated independently, so it can land on any eligible provider. Ranking is deterministic, not round-robin: tasks go to the top-ranked target until it is excluded, for example when its quota is exhausted. | `core/service.py:971` |
| Existing multi-turn agent conversations | **Never migrated.** Tool history on a virtual alias is refused (`core/service.py:975`). Clients continue on the physical alias returned in `model`. Gemini continuation state is also bound to the target. | `test_gateway_still_refuses_tool_history_on_a_virtual_alias` |
| Physical pinning for native continuation | Preserved | ADR 010; `test_missing_native_signature_never_triggers_virtual_fallback` |

**Routing limitation that matters for the hackathon: F01.** Stock framework agents keep one `model` value for the whole loop. With a virtual alias, they fail at the second turn. The repository examples work around this by switching to the returned physical alias; LangGraph's prebuilt agents do not.

**Recommendation:** no routing feature for the hackathon. Use physical aliases for agents, and virtual aliases only for independent single-turn tasks. A gateway-side virtual conversation pin is possible: a bounded HMAC-keyed map from the conversation prefix to the target, without migration. It would add state and is listed as deferred work (P3).

## 6. Runtime security prerequisite

### 6.1 Runtimes found (inspected 2026-12-07, no network)

| Runtime | Python | `ssl` OpenSSL | `cryptography` (bundled OpenSSL) | Suitable for live use |
| --- | --- | --- | --- | --- |
| `.venv-local` (reviewed environment) | 3.12.16 | **3.5.9** (affected by the November 2026 advisories, M09.1-F13) | 51.0.1 (4.1.1) | **No** |
| System `/usr/bin/python3` | 3.9.6 | LibreSSL 2.8.3 | — | No (unsupported version) |
| Validated image `zerocost-gateway-validation:zcgw-validate-20261206184806-64304` (`4d01b47b…`, arm64, user `gateway`, label 0.1.0) | 3.12.16 | **3.5.10** | 51.0.1 | **Yes**, subject to section 6.2 |

### 6.2 Recommended environment

Run the gateway in the hardened Docker runtime, with the same flags as `scripts/validate_docker.sh`: read-only root, no capabilities, `no-new-privileges`. Build it from the `hackathon-readiness` commit and validate it 15/15 before use. This leaves the owner's interpreter untouched and puts the outbound TLS client on OpenSSL 3.5.10. The clients only talk plain HTTP to the gateway on the loopback interface, so they can stay in `.venv-local`.

**Constraint found in this review.** The owner's evidence is owner-attested. Owner-attested authorization is accepted only through `zerocost_gateway.local_server`:
- the server is bound to `127.0.0.1`;
- client and server addresses must both be loopback (`main.py:149`);
- forwarding headers are refused.

The image's default command (`uvicorn … --host 0.0.0.0`) behind a published port would see the Docker bridge address as the client, so owner-attested requests would be **denied**. That is the intended fail-closed behaviour. A working design that needs no code change:

1. **Gateway container.** Run `python -m zerocost_gateway.local_server` in the hardened container:
   - the runtime check accepts Python 3.12.16 with OpenSSL 3.5.10;
   - mount the private registry read-only, and mount the quota database volume;
   - pass the provider keys through the environment from the owner's shell (`-e NAME` without a value, never on the command line).
2. **Client container.** Run the test clients in a second, network-less container that shares the gateway's network namespace (`--network container:<gateway>`). Both ends are then genuine loopback, and nothing is published on the host.
3. **Offline rehearsal (H04) before any live use.** Run this design with a synthetic registry and no credentials, and confirm:
   - `/health` and `/v1/models` answer through the shared namespace;
   - a published-port request from the host is denied.

**Live-use prerequisites:**
- **Quota database.** Keep using the owner's existing campaign database, backed up first, rather than a fresh one. A new database would not know today's provider-side consumption, and the project rule against resetting quotas applies.
- **File permissions.** The container user (uid 10001) needs write access to that database file. This is owner-operated.
- **Fallback.** If the container route cannot be rehearsed in time, the alternative is an owner-installed Python 3.12.16 or later that links OpenSSL 3.5.10 or later. That changes the owner's environment and is not recommended here.

## 7. Proposed offline agent harness (H01)

**Design**
- Test-only code under `tests/`; no production module and no new mock alias.
- It reuses the existing pattern: the real `CompletionService` and the real adapters (`LiteLLMProvider`, `HTTPProvider`, Gemini native, `StreamingProvider`), with `httpx.MockTransport` scripts, synthetic keys, temporary SQLite databases and the socket-blocking fixture.
- **Clients:** the OpenAI SDK, and LangChain where installed (LangGraph only if the owner approves adding it to the `examples` dependency group).
- **Synthetic tools:** a fixed allowlist of pure functions over fixed in-memory data: `lookup_fact(key)` from a 32-entry table, and `add_numbers(a, b)` with bounded integers.
  - Arguments are validated against the declared schema before use.
  - Unknown names or invalid arguments produce a fixed error string and are never executed.
  - No code from a model response is ever executed: no `eval`, no shell, no filesystem, no network.
- **Each scenario asserts:**
  - the exact outbound bodies;
  - the number of upstream requests;
  - the public responses;
  - the reservation states and counts;
  - the absence of synthetic secret markers in logs and responses.

| ID | Scenario | Acceptance criteria |
| --- | --- | --- |
| S01 | 2-turn tool call (Groq, Gemini native, OpenRouter paths) | 2 upstream requests; one call, then a final text; 2 `COMMITTED`; call ID preserved; Gemini signature returned to the provider unchanged |
| S02 | 5-turn sequential tools | 5 requests, 5 `COMMITTED`; the history grows exactly by one assistant message and one tool message per turn; no reservation left `UNKNOWN` |
| S03 | 10-turn | as S02, with 10 requests |
| S04 | 20-turn | as S02, with 20 requests; message count and body size stay under the configured limits; Gemini finishes inside the store TTL with a controlled clock |
| S05 | Multiple sequential tools (2 tools over 3 turns) | the correct tool is used each turn; tool choice is forwarded exactly |
| S06 | Parallel calls (2 calls in one response) | needs `multiple_tool_calls`; results accepted in either order; Gemini native order kept; without the capability, refused before dispatch with no outbound request |
| S07 | Structured final answer (`json_object`, flat `json_schema`) | valid JSON → `COMMITTED` and returned; invalid JSON or a schema mismatch → `502` after reconciliation, one request, no repair call |
| S08 | Streaming agent loop (Groq, 3 turns) | each stream ends with `[DONE]`; calls reconstructed with their index and ID; one dispatch per turn; usage reconciled → `COMMITTED` |
| S09 | Quota exhaustion during a task | turn k is refused before dispatch with `429 local_quota_exhausted`; no outbound request; earlier turns stay `COMMITTED`; a physical alias never falls back |
| S10 | Provider timeout | `504`, reservation `UNKNOWN`, no retry, no fallback, one outbound request |
| S11 | Safe cancellation | a cancelled stream: no `[DONE]`, `UNKNOWN`, concurrency slot held as documented; non-streaming cancellation behaviour recorded (currently NOT VERIFIED) |
| S12 | Invalid tool arguments from the provider (non-JSON, non-object, wrong type, too large) | `502 provider_response`, `UNKNOWN`, one sanitized diagnostic line; the tool is never executed |
| S13 | Malformed upstream response (bad JSON, mismatched finish reason, extra call key, metadata with calls) | `502`, `UNKNOWN`, the exact sanitized reason; no fallback |
| S14 | Context growth | limits hit in a deterministic order (context estimate, 64 KiB body, 128 messages), each refused before dispatch with no reservation |
| S15 | Gemini continuation expiry and capacity | with a controlled clock, turn 3 after the TTL → `400 continuation_unavailable` before dispatch; capacity full → denial before dispatch; the store is never refreshed by reads |
| S16 | Framework request shapes (section 4.1) | each refusal stays a `400` before dispatch, or, after an approved H02 fix, its new behaviour is tested |
| S17 | Virtual alias agent (F01) | turn 1 on the virtual alias resolves to a physical alias; turn 2 on the virtual alias → `400 unsupported_capability`; turn 2 on the returned physical alias → `COMMITTED` on the same target |

**Harness-wide acceptance:** the full suite stays green (1168 tests plus the new ones), Ruff is clean, no socket is opened, and no new production dependency is added.

## 8. Proposed bounded live campaign (H05, owner-operated; not executed)

**Preconditions:**
- the H01–H04 offline gates have passed;
- the runtime is the container route of section 6.2;
- the free-tier, pricing and billing evidence for every provider has been renewed on the day (`verified_at`, `expires_at`, `pricing_verified_at`);
- the endpoint metadata has been re-read (OpenRouter);
- the database backup has been taken.

**Rules:**
- no paid fallback;
- no quota reset, no new database to gain headroom, no credential rotation;
- no automatic retries (SDK `max_retries=0`);
- prompts are fixed and synthetic;
- one scenario at a time, with an accounting check after each.

**Assumptions and labels:**
- Reservation figures come from the gateway's own estimator (H00 probe), using 2 tool definitions, 200-byte tool results and a system prompt plus a 120-byte task.
- Real prompt tokens are a rough 4-bytes-per-token approximation and are **not** provider truth. Templates and tool definitions add provider-side overhead.
- Output budgets per request: Groq 512, Gemini 256, OpenRouter 512. These need `ZEROCOST_MAX_OUTPUT_TOKENS` ≥ 512 and the model's `maximum_output_tokens` ≥ 512.

| ID | Provider | Scenario | Requests | Reserved input estimate, total (peak per request) | Approx. real prompt tokens | Output budget, max | Required capabilities | Expected accounting |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| L-G1 | Groq | 2-turn tools | 2 | 2,373 (1,475) | ~500 | 1,024 | `tool_calling`, `tool_history` | 2 `COMMITTED` |
| L-G2 | Groq | 5-turn | 5 | 10,264 (3,208) | ~2,000 | 2,560 | same | 5 `COMMITTED` |
| L-G3 | Groq | 10-turn | 10 | 34,965 (6,095) | ~6,700 | 5,120 | same | 10 `COMMITTED` |
| L-G4 | Groq | 20-turn (only if L-G3 passes) | 20 | 127,680 (11,870) | ~24,300 | 10,240 | same | 20 `COMMITTED` |
| L-G5 | Groq | 2 tools, 3 turns | 3 | ~6,000 | ~1,200 | 1,536 | same | 3 `COMMITTED` |
| L-G6 | Groq | parallel calls | 2 | ~2,500 | ~600 | 1,024 | + `multiple_tool_calls` | 2 `COMMITTED` |
| L-G7 | Groq | `json_object`, then flat `json_schema` | 2 | ~1,000 | ~200 | 1,024 | `json_output`, `json_schema_output` | 2 `COMMITTED` |
| L-G8 | Groq | streaming agent loop, 3 turns | 3 | ~6,000 | ~1,200 | 1,536 | + `streaming`, `tool_call_streaming` | 3 `COMMITTED` |
| L-G9 | Groq | LangChain 3-turn loop | 3 | ~6,000 | ~1,200 | 1,536 | `tool_calling`, `tool_history` | 3 `COMMITTED` |
| L-M1 | Gemini | 2-turn native | 2 | ~2,400 | ~500 | 512 | + `gemini_signature_policy` | 2 `COMMITTED` |
| L-M2 | Gemini | 5-turn native (within 10 min) | 5 | ~10,300 | ~2,000 | 1,280 | same | 5 `COMMITTED` |
| L-M3 | Gemini | 10-turn native (only if L-M2 passes; within 10 min) | 10 | ~35,000 | ~6,700 | 2,560 | same | 10 `COMMITTED` |
| L-M4 | Gemini | parallel calls | 2 | ~2,500 | ~600 | 512 | + `multiple_tool_calls` | 2 `COMMITTED` |
| L-M5 | Gemini | LangChain 3-turn | 3 | ~6,000 | ~1,200 | 768 | same | 3 `COMMITTED` |
| L-O1 | OpenRouter (only after a newly verified endpoint lists `tools`, `tool_choice` and `reasoning`) | 2-turn tools, reasoning excluded | 2 | ~2,400 | ~500 | 1,024 | + `openrouter_reasoning: exclude` | 2 `COMMITTED`; on failure, 1 `UNKNOWN` and stop |
| L-R1 | Routing | 3 independent single-turn tasks on a virtual alias | 3 | ~600 | ~150 | 768 | text | 3 `COMMITTED` on the predicted targets |
| L-R2 | Routing | virtual first turn, then physical pin, 3 turns | 3 | ~6,000 | ~1,200 | 1,536 | tools | 3 `COMMITTED`, same target |

**Totals:**

| Provider | Maximum requests | Reserved input estimate | Approx. real prompt tokens | Output budget |
| --- | --- | --- | --- | --- |
| Groq | 50 | ≈197,000 | ≈38,000 | ≤25,600 |
| Gemini | 22 | ≈56,000 | ≈11,000 | ≤5,600 |
| OpenRouter | 2 | ≈2,400 | ≈500 | ≤1,024 |
| Routing | 6 | — | — | — |
| **Hard cap** | **80** | | | |

**Local limits.** The largest single reservation is L-G4 at about 12,400 tokens: 11,870 of input plus 512 of output.
- **Groq:** if a local per-minute token limit is below that, L-G4 is expected to be refused before dispatch with `local_quota_exhausted`. That records the F05 measurement; it is not a failure of the gateway. Local daily token limits must cover the reserved totals above, because reservations are released only at reconciliation.
- **Gemini and OpenRouter:** apply the same rule to their peak and total reservations.
- **Limit changes:** limits freeze on first use. Decide them before the first request; never edit a used limit.

**Stop conditions** (stop the provider, report, do not retry):
- an unexpected `4xx` or `5xx`;
- any new `UNKNOWN` reservation;
- an upstream `429`;
- `local_quota_exhausted`, except where it is the expected L-G4 measurement;
- `continuation_unavailable`;
- an evidence or operator limit about to expire;
- any provider dashboard sign of a charge;
- more than 2 failures overall: stop the whole campaign.

**Data to collect per request** (sanitized, no prompts or bodies):
- alias;
- HTTP status;
- `finish_reason`;
- provider usage, including the estimated-versus-actual ratio, from the reconciled reservation;
- latency;
- reservation state;
- any diagnostic line.

## 9. Findings matrix

**Priority scale:**
- **P0:** blocks reliable agent execution.
- **P1:** important for hackathon reliability.
- **P2:** optional improvement.
- **P3:** defer until after the hackathon.

"Live" says whether live verification is needed.

| ID | Provider | Capability | Root cause | Code | Existing coverage | Proposed narrow correction | Regression tests required | Priority | Live |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| F01 | All | Multi-turn agents on a virtual alias | Established, by design: tool history refused on virtual aliases | `core/service.py:975` | `test_gateway_still_refuses_tool_history_on_a_virtual_alias`; example clients | **No gateway change.** Document "physical alias for agents"; add a hackathon configuration example; harness S17 | S17 | P0 (configuration and documentation) | No |
| F02 | All | `parallel_tool_calls` control | Established: unknown field refused | `domain/contracts.py:195` (`extra="forbid"`) | none for this field | Owner decision. Accept a boolean only. `true` requires `multiple_tool_calls`. `false` is forwarded only when the model lists `parallel_tool_calls` in `supported_parameters`, otherwise refused as today, and is also enforced locally (more than one returned call → `502`, `COMMITTED`). | Contract, forwarding per adapter, OpenRouter `require_parameters` body, local enforcement, LangChain `function_calling` path | P1 | Yes (Groq) |
| F03 | Groq, OpenRouter | Structured output from Pydantic models | Established: the bounded schema subset refuses `anyOf` and `$ref`/`$defs` | `domain/contracts.py:21,100` | `test_schema_output_enforced_without_retry` | For the hackathon, document flat schemas (no code). Optional, owner decision: allow only the nullable pair `anyOf: [{X}, {"type": "null"}]` and local `#/$defs/` references (no cycles, bounded depth and size, never external) | Validator unit tests including hostile schemas; OpenAI `parse` and LangChain probes | P1 (documentation), P2 (code) | Yes, if the code changes |
| F04 | All (mainly Groq GPT-OSS) | Output budget | Established: default `max_tokens` 128; gateway cap 256 → `403` above it; reasoning consumes the budget | `domain/contracts.py:203`; `security/guard.py:62`; `settings.py:50` | `test_example_budgets.py`, M06 §17 | Configuration and documentation: set `ZEROCOST_MAX_OUTPUT_TOKENS` and the model's `maximum_output_tokens` (for example 1024), and have clients send `max_tokens` explicitly. Optional P2: a per-model Groq `reasoning_effort` allowlist (M06 §17.4 design) | Configuration validation; outbound body test if P2 | P1 | Yes |
| F05 | All | Long-loop reservations | Established: 1.25 tokens per byte, about 4–5× the real prompt (§8) | `quotas/estimator.py:20`; `settings.py:65` | `test_quotas.py`; `test_agent_m06.py` (tool bytes raise the estimate) | No code before measurement. Record the estimated/actual ratio in H05, then decide on limit sizing or the margin (0–500%; never below 1 token per byte without evidence) | — (measurement) | P1 | Yes |
| F06 | All | Context growth | Established: 64 KiB body limit (configurable up to 1 MiB), 128 messages (hard), 64 KiB per tool result | `settings.py:52`; `domain/contracts.py:200` | `test_api.py`, `test_execution_modes_m07.py` (request size) | Configuration and documentation (`ZEROCOST_MAX_REQUEST_BYTES`); clients trim history and keep tool results small | S14 | P2 | No |
| F07 | All | Message shapes (`name`, list content, `developer`, full `model_dump()`) | Established: strict contract | `domain/contracts.py:169` | `test_agent_contracts_m06.py` | Document the accepted shapes. Optional, owner decision: flatten text-only content parts to a string (lossless) and accept `name` by forwarding it unchanged (OpenAI field), or refuse it as today | Contract, estimator and continuation-binding tests (Gemini canonicalization) | P2 | No |
| F08 | All | Other OpenAI parameters (`seed`, `user`, …) and `strict` function tools | Established: refused by design | `domain/contracts.py:46,195` | partly | Documentation only | — | P3 | No |
| F09 | All | Cancelled streams | Established, by design: `UNKNOWN` plus a held concurrency slot | `core/service.py` (streams) | `test_active_stream_holds_concurrency_and_cancellation_is_unknown` | Documentation: avoid tight concurrency limits during demos, and know the M05 recovery step. Add a non-streaming cancellation test (S11) | S11 | P1 (documentation and test) | No |
| F10 | Groq | `json_schema` transport | Test gap | `providers/litellm_adapter.py` | `json_object` only | Add a Groq `json_schema` outbound-body test (test only) | S07 | P1 | Yes (L-G7) |
| F11 | Groq | Streaming agent loop | Never run live | `providers/streaming.py` | `test_stream_m06.py` | None; harness S08, then L-G8 | S08 | P2 | Yes |
| F12 | Gemini | Continuation TTL and capacity | Established, by design: 600 s from write, no refresh, 128 entries, process memory | `providers/gemini_continuation.py:29`; `providers/gemini_native.py:62` | `test_gemini_continuation_store.py`, `test_gemini_continuation.py` | Hackathon: keep Gemini agent tasks short (under 10 minutes, 10 turns or fewer). Optional, owner decision: bounded settings for TTL (≤ 3600 s) and entries (≤ 1024, about 64 MiB at most) with the same HMAC binding; this means longer retention of sensitive parts in memory | S15 with a controlled clock; settings bounds | P1 (documentation), P2 (settings) | Yes (L-M2, L-M3) |
| F13 | Gemini | Streaming usage and termination | Upstream behaviour meets a strict rule | `providers/streaming.py:304` | `test_gemini_stream_usage.py` | None for the hackathon | — | P3 | Yes |
| F14 | Gemini | Structured output | Not implemented | `security/dispatch.py:146` | refusal tested | None; use Groq for structured output | — | P3 | — |
| F15 | OpenRouter | `invalid_tool_call` | **Unknown** | `providers/litellm_adapter.py:347` | `test_openrouter_tool_diagnostics.py` | Diagnostics only: a sanitized sub-reason from a fixed allowlist (`extra_key:<allowlisted name or other>`, `arguments_not_string`, `arguments_not_json`, `arguments_not_object`, `missing_id`, `invalid_name`), with no change to what is accepted. Any normalization afterwards is an owner decision. | Per sub-reason, with no content in logs | P2 (P1 only if OpenRouter tools are needed) | Yes (one diagnostic request) |
| F16 | OpenRouter | Tools on endpoints lacking `tool_choice` | Upstream limitation, probable | `providers/http_adapter.py` | `test_openrouter_tool_choice_is_forwarded_exactly_with_require_parameters` | None. Choose an endpoint whose metadata lists `tools` and `tool_choice`. | — | P3 | Yes |
| F17 | OpenRouter | Streaming | Reasoning deltas refused; untested with exclusion | `providers/streaming.py` | `test_openrouter_reasoning_exclusion.py` | None | — | P3 | Yes |
| F18 | All | `finish_reason: stop` with tool calls | Strict rule; not seen live on tested paths | `providers/litellm_adapter.py:332` | `test_openrouter_tool_diagnostics.py` (mismatch case) | None unless observed live | — | P3 | — |
| F19 | Runtime | Local OpenSSL 3.5.9 | Established (M09.1-F13) | `local_server.py:12` | `test_local_owner.py` | Use the container route (§6.2) with the offline rehearsal. No code change; the runtime floor stays as the owner decided. | Rehearsal checklist (H04) | P0 (before any live use) | No |
| F20 | All | LangGraph compatibility | Not verified | — | none | Optional: add `langgraph` to the `examples` group (owner approval; lockfile change) and a prebuilt-agent probe | S16 variant | P2 | No |

## 10. Prioritized H01–H05 plan

Each step needs explicit owner authorization; it stops, reports and waits for review. Nothing is merged into `main` or released.

| Step | Content | Production code | Acceptance criteria | Proposed date |
| --- | --- | --- | --- | --- |
| **H01: offline agent harness and test gaps** | S01–S17 as tests; Groq `json_schema` transport test (F10); framework-shape tests that pin today's refusals (F02, F03, F07); non-streaming cancellation probe (F09) | **None** | All scenarios pass, or pin the current documented behaviour; full suite green; Ruff clean; no sockets; no new production dependency | 2026-12-07/08 |
| **H02: narrow compatibility fixes (owner-selected)** | Candidates: F02 `parallel_tool_calls`; F15 diagnostic sub-reasons; optionally F07 text-part flattening and `name`; optionally F03 nullable `anyOf`/local `$defs` | Small, in contracts, adapters and diagnostics | Each fix has regression tests, including the refusal cases; no validation weakened outside the approved form; accounting and diagnostics unchanged otherwise; security suite green | 2026-12-08 |
| **H03: hackathon configuration and documentation** | A disabled-by-default hackathon registry example; an agent guide (physical aliases, budgets, flat schemas, Gemini window, stream cancellation, context limits); optional F12 bounded settings (owner decision) | None, or settings only (F12) | Example validates offline; links check; docs match the H01 behaviour | 2026-12-09 |
| **H04: runtime rehearsal (offline)** | Build and validate the image from the branch (15/15); rehearse the §6.2 container route with a synthetic registry and no credentials; write the owner live runbook for the campaign | None | Image validation 15/15; shared-namespace loopback request accepted; published-port request denied; runbook reviewed | 2026-12-09 |
| **H05: bounded live campaign (owner-operated)** | Section 8, after evidence renewal | None | Per-scenario criteria in §8; no paid usage; every `UNKNOWN` explained; F05 ratio recorded; capability matrix updated only from observed results | 2026-12-10 |

If time runs short, the minimum path is **H01 (S01–S04, S07, S17) → H03 (documentation only) → H04 → H05 Groq rows L-G1 to L-G3 and L-G7**. Everything else is optional.

## 11. Explicit acceptance criteria for the readiness cycle

1. `main` and the `v0.1.0` tag are unchanged; all work stays on `hackathon-readiness` until the owner decides otherwise.
2. The full offline suite stays green at every step (1168 plus the new tests), with Ruff and format clean, and Docker validation 15/15 before any live use.
3. **Security invariants unchanged:**
   - fail-closed authorization;
   - no paid fallback;
   - bound reservations per attempt;
   - no fallback after ambiguous failures or streamed output;
   - the gateway never executes tools;
   - strict response validation;
   - no client-settable provider controls.
4. Every relaxed request rule is opt-in or exactly scoped, approved by the owner, and covered by tests for both the accepted and the still-refused forms.
5. Live claims come only from owner-run H05 results, labelled owner-reported, with sanitized evidence.
6. Agent reliability target for the hackathon:
   - Groq non-streaming loops of 10 turns or fewer complete with every reservation `COMMITTED`;
   - Groq flat structured output works;
   - Gemini two- to five-turn native loops complete within the store window;
   - every failure maps to a documented, sanitized error with no unexplained `UNKNOWN`.

## 12. Known risks

- Free-tier terms, model availability and limits can change before or during the event, so evidence must be renewed on the day. An expired attestation denies all traffic, which is fail-closed but blocks the demo.
- Local counters are not provider truth. Conservative reservations (F05) can block long loops locally, while provider-side limits can still produce a `429` that the gateway does not retry.
- The model can fail on its own: malformed or empty tool calls, or reasoning that consumes the budget. These produce `502` or completed responses with no text, and `UNKNOWN` reservations stay charged.
- Gemini continuation state is lost on restart or expiry, and the conversation cannot then be resumed. Gemini metadata is never reconstructed.
- One gateway key is one trust domain: all hackathon clients sharing it can use each other's Gemini continuations and share quotas.
- The container route (§6.2) is a new operating mode until H04 has rehearsed it.
- LangGraph behaviour is not verified (F20).
- Time: four days, with evidence renewal and owner availability on the critical path.

## 13. Deferred work (after the hackathon; not v0.2.0 unless authorized)

- A gateway-side virtual conversation pin (F01 alternative).
- Gemini streaming usage semantics (F13), Gemini tool streaming and Gemini structured output (F14).
- OpenRouter tools and streaming on verified endpoints (F15–F17).
- Native reasoning replay for models that require it (M06 §22 option B).
- A calibrated token estimator (F05), only with measured evidence.
- Strict function tools and the wider OpenAI parameter set (F08).
- Live upstream 429 fallback; RECORD and exact cache against real providers.
- Multi-tenant authentication.
- Every capability already deferred in [ROADMAP.md](../ROADMAP.md#deferred-beyond-v010).
