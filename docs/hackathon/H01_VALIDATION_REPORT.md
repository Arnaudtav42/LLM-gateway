# H01 — Agent Compatibility Baseline

| Item | Value |
| --- | --- |
| Status | **VALIDATED** (owner, 2026-12-07, within the documented offline synthetic integration scope; see section 13) |
| Branch | `hackathon-readiness`, on top of `4e58946` (`docs(h00): assess hackathon agent readiness`) |
| Date | 2026-12-07 |
| Scope | Offline, synthetic agent harness and tests; `langgraph` added to the `examples` dependency group |
| Production code | **Unchanged.** Only these files change: `pyproject.toml` (examples group), `uv.lock`, `tests/conftest.py`, the new `tests/agent_harness/`, six `tests/integration/*_h01.py` files and documentation |
| Live inference | None. Every provider is a scripted `httpx.MockTransport`; sockets and DNS stay blocked by the test suite |
| Commit | `test(h01): establish multi-provider agent compatibility baseline` on `hackathon-readiness` (local consolidation commit authorized by the owner at H01 closure; not pushed) |

**Labels used in this report:**
- **PASS:** the behaviour matches the expected safe behaviour.
- **UNSUPPORTED:** a refusal that the gateway does today. It is pinned by a test marked `baseline_refusal` so that any H02 change is a deliberate, reviewed change. An UNSUPPORTED item is never counted as compatibility.
- **NOT VERIFIED:** no evidence in H01.

All token figures labelled *synthetic* come from the fake provider, which reports `ceil(body bytes / 4)` prompt tokens plus 12 completion tokens. They are **not** provider truth.

## 1. Framework matrix

The harness (`tests/agent_harness/`) is generic: four fictional, deterministic tools over 32 synthetic records and 32 events. Tool arguments are validated with JSON Schema, results are size-bounded, and no code is executed. It has no link to any hackathon submission.

Every client below talks to the real gateway application (`create_app`, ASGI) with its own request-building code. Only the upstream provider is scripted.

| Framework (locked version) | Physical alias, multi-turn tool loop | Streaming loop | Virtual alias, multi-turn | Task-level pinning workaround | Structured output |
| --- | --- | --- | --- | --- | --- |
| Direct HTTP (`httpx`) | PASS on 3 paths (Groq, Gemini native, OpenRouter) | PASS (Groq, OpenRouter) | UNSUPPORTED (refused at turn 2, by design) | PASS | PASS for `json_object` and flat `json_schema` in a fresh request; UNSUPPORTED after tool history |
| OpenAI SDK (`openai`) | PASS on 3 paths, 2/5/10/20 turns | PASS (Groq, OpenRouter) | UNSUPPORTED (same rule) | PASS | `parse()`: PASS for flat and `dict[str,int]` models; UNSUPPORTED for optional, nested and recursive models |
| LangChain (`langchain-openai` 1.8.5) | PASS on 3 paths | PASS (Groq, OpenRouter) | **UNSUPPORTED, reproduced**: `400 unsupported_capability` at turn 2 | PASS (`PinnedModel`) | Default and `json_mode`: PASS for flat models; `function_calling`: UNSUPPORTED |
| LangGraph (`langgraph` 1.2.25) | PASS on 3 paths (`StateGraph` + `ToolNode`; `create_react_agent`) | NOT VERIFIED (not needed for H05) | **UNSUPPORTED, reproduced**: refused at turn 2, after the tool ran once | PASS (`PinnedModel`) | `create_react_agent(response_format=…)`: UNSUPPORTED (structured call after tool history) |

Gemini tool **streaming** is UNSUPPORTED on every framework: it is refused before dispatch (400), as documented.

### 1.1 Aliases

- **Physical alias:** PASS in all four frameworks.
- **Virtual alias:** **reproduced** with LangChain (`test_virtual_alias_langchain_loop_is_refused_at_the_second_turn`) and LangGraph (`test_virtual_alias_langgraph_agent_is_refused_at_the_second_turn`). The second request carries tool history, so `core/service.py` refuses it with `400 unsupported_capability` (F01). In LangGraph the tool has already run once when the refusal arrives; the agent stops with an error and nothing else is sent. **The guard is kept**: it is what prevents one conversation from moving between providers.

### 1.2 Task-level selection and pinning (no new router)

`PinnedModel` (`tests/agent_harness/frameworks.py`) is a 40-line client-side wrapper:
1. It sends the first request of a task to the virtual alias.
2. It reads the physical alias that the gateway returns in `model`.
3. It checks that alias against an allow-list.
4. It sends every later request of that task to that alias.
5. It raises an error if the alias ever changes.

Measured (`test_task_level_pinning_*`): the models sent are `["auto-agent", "g-one", "g-one"]`, and every reservation is on the same target.

Independent tasks may land on different providers (`test_independent_tasks_may_use_different_providers_but_never_switch_mid_task`):

| Task | Provider capacity at start | Result |
| --- | --- | --- |
| 1 | Groq: 3 requests left | Ran on `g-one` |
| 2 | Groq: 1 request left | Pinned to `g-one`; its second request gets `429 local_quota_exhausted`. The task **fails and never switches** |
| 3 | Groq exhausted | The virtual alias selects `o-one`; the task runs there |

Reservation targets in order: `g, g, g, o, o`. This is the recommended hackathon pattern: one provider per task, chosen once.

## 2. Scenario results (H00 S01–S17)

Files: `tests/integration/test_agent_harness_h01.py` (H), `test_agent_frameworks_h01.py` (F), `test_output_budgets_h01.py` (B), `test_agent_reservations_h01.py` (R), `test_gemini_continuation_h01.py` (G), `test_openrouter_diagnostics_h01.py` (O).

| ID | Scenario | Result | Evidence |
| --- | --- | --- | --- |
| S01 | 2-turn tool call | PASS on Groq, Gemini and OpenRouter | H `test_s01_s04_tool_loops[*-2]`: 2 COMMITTED; history forwarded in order; call IDs kept; Gemini signatures go back to the provider unchanged and never reach the client |
| S02 | 5-turn sequential tools | PASS | H (OpenAI SDK and direct HTTP drivers) |
| S03 | 10-turn | PASS | H, R |
| S04 | 20-turn | PASS | H, R: 39 messages and 7,083 bytes at turn 20, below the limits; Gemini finishes inside the lifetime (G) |
| S05 | Several sequential tools | PASS | H: all 4 tools over 4 turns; `tool_choice: auto` forwarded unchanged |
| S06 | Parallel calls | PASS with `multiple_tool_calls`; refused (502) without it | H: results answered out of order are accepted; Gemini native order kept. **Deviation from H00:** without the capability, the refusal comes **after** dispatch (one request, 502), because only the provider decides to return 2 calls. Groq and OpenRouter: `post_check_tool_calls`, COMMITTED (valid usage is charged). Gemini native: UNKNOWN, diagnostic reason `unspecified` (**finding N4**). This is correct fail-closed behaviour |
| S07 | Structured final answer | PASS in a fresh request; **UNSUPPORTED** after tool history | H: `json_object` and flat `json_schema` on Groq and OpenRouter; invalid JSON gives 502, COMMITTED, no repair call. A structured request that carries tool history gets `400 invalid_request` ("combined JSON and tool calling unsupported"): **new finding N1** |
| S08 | Streaming agent loop | PASS on Groq and OpenRouter, 3 turns; UNSUPPORTED on Gemini (400 before dispatch) | H: each stream ends with `[DONE]`; split arguments reassembled; one dispatch per turn; COMMITTED |
| S09 | Quota exhausted mid-task | PASS | H: `request_capacity=3`; turn 4 gets `429 local_quota_exhausted` before dispatch; 3 COMMITTED; no fallback |
| S10 | Provider timeout | PASS | H, R: `504 provider_timeout`; one dispatch; UNKNOWN keeps the full reservation charged (`consumed` is empty) |
| S11 | Cancellation | PASS (non-streaming, **was NOT VERIFIED in H00**) | H: a hanging request cancelled by the client was dispatched once and stays UNKNOWN. Streaming cancellation remains covered by the existing M06/M08 tests |
| S12 | Invalid tool arguments | PASS | H: non-JSON, `[1]`, `NaN` and `""` give `502 provider_response`, UNKNOWN, one sanitized line, never executed. Valid JSON that breaks the tool schema reaches the client; the harness refuses it (`invalid_arguments`) and never executes the tool |
| S13 | Malformed upstream response | PASS | H: bad JSON, `stop` with calls, reasoning next to calls and upstream 404 each give 502, UNKNOWN, and the exact sanitized reason |
| S14 | Context growth | PASS, but the refusal order differs from H00 | H: with 4 KiB tool results, `413 request_too_large` at turn 17 (16 COMMITTED). A 4,096-token context window gives `400 unsupported_capability`. 65 turns produce 129 messages, giving `400 invalid_request` (64 COMMITTED). All are refused before dispatch, with no reservation for the refused request |
| S15 | Gemini continuation lifetime and capacity | PASS | G: see section 5 |
| S16 | Framework request shapes | PASS, with UNSUPPORTED items pinned | F: see section 3 |
| S17 | Virtual alias agent | PASS (refusal reproduced; pinning works) | F: see section 1.1 |

**Harness budgets.** Each budget ends the run explicitly with its own status, and each is tested:
- `budget:max_turns`;
- `budget:max_requests`;
- `budget:max_request_bytes`;
- `budget:max_tool_calls_per_turn`;
- `budget:max_tool_result_bytes`;
- `budget:timeout`.

### 2.1 Test counts

| File | Tests |
| --- | --- |
| `test_agent_harness_h01.py` | 65 |
| `test_agent_frameworks_h01.py` | 42 (7 need `langgraph`) |
| `test_output_budgets_h01.py` | 23 |
| `test_agent_reservations_h01.py` | 14 |
| `test_openrouter_diagnostics_h01.py` | 16 |
| `test_gemini_continuation_h01.py` | 11 |
| **H01 total** | **171**, of which **19** pin a current refusal (`-m baseline_refusal`) |
| Full suite | **1,339 passed** (base 1,168 + 171) |

The 19 `baseline_refusal` tests (all UNSUPPORTED, none counted as compatibility):
- virtual alias: LangChain loop and LangGraph agent;
- LangChain structured output: optional (`anyOf`), nested (`$ref`) and recursive (`$ref`) models;
- LangChain `function_calling` structured output;
- `bind_tools(parallel_tool_calls=True)` and `bind_tools(parallel_tool_calls=False)`;
- LangGraph `response_format` after the tool loop;
- message shapes: AI `name`, human `name`, human text blocks, tool text blocks, image block;
- OpenAI SDK strict function tool;
- structured answer after tool history (Groq, OpenRouter);
- Gemini tool streaming;
- Gemini `MAX_TOKENS` without text.

Other refusals are asserted inside mixed parametrized tests:
- OpenAI SDK `parse()` of optional, nested and recursive models;
- OpenAI SDK history sent as a full `model_dump()`;
- parallel calls without `multiple_tool_calls`.

**Failures:** none.

## 3. Request-shape findings

Exact rule found by validating each client's real request body against `CompletionRequest` locally (`rejection()` helper). Every one is a `400` before any reservation or dispatch.

| Client shape | Sent by | Rule that refuses it | H02 direction |
| --- | --- | --- | --- |
| `parallel_tool_calls: true/false` | LangChain `bind_tools(parallel_tool_calls=…)`; `with_structured_output(method="function_calling")` (sends `false` with a named `tool_choice`) | `extra_forbidden` | **A** |
| Optional field (`anyOf` with `null`) | LangChain and OpenAI SDK structured output with `Optional[...]` | "unsupported complex schema" | **C** |
| Nested model (`$defs` + `$ref`) | Same, nested Pydantic model | "schema references unsupported" | **C** |
| Recursive model | Same, self-referencing model | "schema references unsupported" | C (stays refused) |
| Typed `additionalProperties` (`dict[str,int]`) | Same | **Accepted** | — |
| `name` on an assistant or user message | LangChain `AIMessage(name=…)`, `HumanMessage(name=…)` | `extra_forbidden` | **D** |
| `name` on a tool message | LangGraph `ToolNode` | Not sent by `langchain-openai`: no issue | — |
| List content with text blocks (user or tool) | LangChain content blocks | `string_type` on `content` | **E** |
| Image block | LangChain | `string_type` | stays refused (non-text) |
| Strict function tool (`strict: true`) | OpenAI SDK `pydantic_function_tool` | `literal_error` | follow-up, not in A–F |
| Full `model_dump()` of an SDK message (`audio`, `refusal`, `function_call`, `annotations` as `null`) | Hand-written OpenAI SDK loops | `extra_forbidden` | documentation only: append the message object, or `exclude_none`/`exclude_unset`, both PASS |
| Structured output plus tool history | LangGraph `create_react_agent(response_format=…)`; any "answer in JSON after tools" loop | "combined JSON and tool calling unsupported" | **N1 (new)** |

**Other observations:**
- **Output budget field.** LangChain sends `max_completion_tokens`, not `max_tokens`. The gateway accepts both; nothing is lost.
- **`stream_options`.** Streaming clients did not send it. The gateway reconciles usage without it.
- **`create_react_agent`** sends no `parallel_tool_calls` unless the caller binds the tools explicitly.

## 4. Reservation measurements (synthetic, offline)

`test_agent_reservations_h01.py`, run with `-s`, prints these tables.

**Setup:**
- 4 tool declarations (1,246 bytes);
- `lookup_record` results of about 60 bytes;
- `max_tokens` 512 (with `ZEROCOST_MAX_OUTPUT_TOKENS=512` in the test settings);
- token capacity 1,000,000 per day;
- estimation margin 25 %.

**Asserted by the tests:**
- `total reserved = estimated input + 512` (on the OpenAI-shaped paths);
- each COMMITTED reservation is charged exactly the provider-reported usage;
- remaining capacity drops by exactly that usage and by one request per turn;
- an UNKNOWN reservation stays charged in full.

### 4.1 Groq path, per task (OpenRouter identical within ±0.5 %)

| Requests | Request bytes, last turn | Messages, last turn | Tool decl. bytes | Tool result bytes, last turn (cumulative) | Estimated input, last turn | Reserved output each | Peak total reserved | Sum reserved | Synthetic usage, sum | Accounting | Remaining tokens after |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2 | 1,682 | 3 | 1,246 | 66 | 2,243 | 512 | 2,755 | 5,072 | 872 | 2 COMMITTED | 999,128 |
| 5 | 2,583 | 9 | 1,246 | 259 | 3,549 | 512 | 4,061 | 15,941 | 2,748 | 5 COMMITTED | 997,252 |
| 10 | 4,080 | 19 | 1,246 | 576 | 5,720 | 512 | 6,232 | 42,754 | 7,389 | 10 COMMITTED | 992,611 |
| 20 | 7,083 | 39 | 1,246 | 1,219 | 10,074 | 512 | 10,586 | 129,011 | 22,353 | 20 COMMITTED | 977,647 |
| 5, timeout at request 5 | 2,583 | 9 | 1,246 | 259 | 3,549 | 512 | 4,061 | 15,941 | 2,046 (4 turns) | 4 COMMITTED, **1 UNKNOWN (4,061 kept)** | 993,893 |

### 4.2 Gemini native path

| Requests | Peak total reserved | Sum reserved | Synthetic usage, sum | Accounting |
| --- | --- | --- | --- | --- |
| 2 | 2,822 | 5,139 | 785 | 2 COMMITTED |
| 5 | 4,331 | 16,616 | 2,626 | 5 COMMITTED |
| 10 | 6,840 | 45,793 | 7,463 | 10 COMMITTED |
| 20 | 11,869 | 141,839 | 23,818 | 20 COMMITTED |

Gemini reserves 3–10 % more than the other paths. The estimate takes the larger of the OpenAI-shaped size and the native body size (`_native_input_bytes`), and the native body carries the stored signed parts.

### 4.3 The 1.25 estimate (investigated, not changed)

`quotas/estimator.py` counts:
- **one token per byte** of each serialized message (`json.dumps` with default separators);
- plus 16 bytes per message and 8 bytes overall;
- plus the tool declarations, `response_format` and `tool_choice`;
- then adds the 25 % margin (`ZEROCOST_QUOTA_ESTIMATION_MARGIN_PERCENT`).

Hence "1.25 tokens per byte". Measured against the outbound body, the result is **1.31 tokens per byte at turn 1, rising to 1.42 at turn 20**, because the per-message overhead grows with the message count.

Real tokenizers produce roughly one token per 3–4 bytes of English JSON. That is an assumption, which the synthetic provider encodes as 4 bytes per token. On that assumption, input reservations are about **5 times** the likely usage.

**Consequences:**
- **Daily totals are not affected.** A COMMITTED reservation is charged its reported usage, and the remaining capacity in the table drops only by that usage.
- **Per-request peaks are affected.** A 20-turn task needs about 10.6k tokens (Groq) or 11.9k (Gemini) **free at once**. Any local per-minute token limit below that peak refuses the request before dispatch with `local_quota_exhausted`. This is the F05 risk; the measurement plan is in section 9.
- **UNKNOWN is charged in full.** An UNKNOWN reservation keeps the full 4,061 tokens, about 5 times the likely usage. That is intended and is **not** reduced.

## 5. Gemini continuation findings

From `test_gemini_continuation_h01.py`, with an injected clock. Production defaults are unchanged: lifetime 600 s, 128 entries, 65,536 bytes per entry.

| Property | Result |
| --- | --- |
| Lifetime counts from the write of turn 1's continuation; reads never extend it | t+590 s: turn 2 PASS. t+601 s: `400 continuation_unavailable` before dispatch, with no reservation for turn 2 |
| One entry per assistant turn | A 10-turn conversation stores 10 entries and finishes within the lifetime |
| Capacity and eviction | **No eviction.** With 8 entries, a full store refuses the next turn of an *active* conversation. After expiry, the old task cannot resume; a new task works |
| Default capacity | The 129th conversation is refused |
| Restart | Every continuation is lost (memory only, no persistence); the next turn gets `continuation_unavailable` |
| Binding | A continuation is bound to principal, target and conversation prefix. Replaying it on `m-two` is refused |
| Per-entry limit | A 30,000-character answer is stored and COMMITTED. A 70,000-character answer (over 64 KiB) gives `502 provider_response`; the reservation stays **UNKNOWN**; nothing is stored; no content leaks |
| Worst-case memory | 128 × 64 KiB = 8 MiB at the default bounds; 256 × 64 KiB = 16 MiB at the candidate bounds |
| Candidate bounds (direction F) | Store-level tests for 600 s/128 and 1800 s/256 entries are ready. Production settings are untouched |

**Practical limits today:**
- A Gemini agent task must finish within 10 minutes of its first tool answer.
- The store holds 128 assistant turns across *all* concurrent Gemini tasks, for example 12 concurrent 10-turn tasks. A full store refuses new turns instead of evicting.
- A restart ends every open Gemini task.

**Finding N3.** The over-64 KiB answer produces an UNKNOWN reservation even though the provider answered. This is conservative (fully charged) and acceptable, but it should be documented in H03.

## 6. OpenRouter findings

From `test_openrouter_diagnostics_h01.py`. Each malformed shape returns 502 and writes one diagnostic event with `upstream_status` 200, accounting UNKNOWN and no `detail`. No argument text appears in the log or the response.

| Upstream shape | Gateway reason | Exact `ToolCall` rule (candidate H02-B sub-reason) |
| --- | --- | --- |
| Extra `index` key on a call | `invalid_tool_call` | `extra_forbidden` at `index` |
| Extra key in `function` (e.g. `parsed`) | `invalid_tool_call` | `extra_forbidden` at `function.parsed` |
| `arguments` as an object | `invalid_tool_call` | `string_type` |
| Empty, non-JSON or array `arguments` | `invalid_tool_call` | `value_error` at `function` |
| `arguments` above the length limit | `invalid_tool_call` | `string_too_long` |
| Missing / empty / too-long `id` | `invalid_tool_call` | `missing` / `string_too_short` / `string_too_long` |
| `type` other than `function` | `invalid_tool_call` | `literal_error` |
| Function name with a dot | `invalid_tool_call` | `string_pattern_mismatch` |
| `tool_calls` not a list | `invalid_tool_call` | (structural) |
| Duplicate call IDs | `duplicate_tool_call_id` | — |
| 17 calls | `too_many_tool_calls` | — |
| Call to an undeclared tool | `post_check_tool_calls` | COMMITTED (usage known) |

**What this means:**
- Today, one opaque `invalid_tool_call` reason covers 11 distinct rules.
- The most likely real-world causes are an `index` key on non-streamed calls, and extra function keys.
- The owner's earlier live `invalid_tool_call` cannot be attributed to a rule without H02-B.
- No production change in H01.

## 7. Structured-output findings

**Groq `json_schema` transport (F10).** The exact outbound body has the keys `model`, `messages`, `max_tokens`, `stream`, `response_format` and `include_reasoning: false`, and goes to `https://api.groq.com/openai/v1/chat/completions` through the mocked transport. This is **offline transport evidence only**. It does not show that Groq accepts the schema live: NOT VERIFIED live.

| Case | Result |
| --- | --- |
| Flat object, required fields, `additionalProperties: false` | PASS (Groq, OpenRouter; LangChain default and `json_mode`; OpenAI SDK `parse`) |
| Typed `additionalProperties` (`dict[str,int]`) | PASS |
| Optional or nullable field (`anyOf`) | UNSUPPORTED: "unsupported complex schema" |
| Nested object via `$defs`/`$ref` | UNSUPPORTED: "schema references unsupported" |
| Recursive schema | UNSUPPORTED (same rule) |
| Schema-invalid or truncated JSON answer | 502 `post_check_json_output`, COMMITTED, no repair call, no content leaked |
| `parallel_tool_calls: true` and `false` | UNSUPPORTED (`extra_forbidden`) |
| Message `name` | UNSUPPORTED (`extra_forbidden`) |
| Text content blocks | UNSUPPORTED (`string_type`) |
| Non-text content blocks | UNSUPPORTED (stays refused) |
| Structured answer in a request that carries tool history | UNSUPPORTED: N1 |

**Recommended hackathon pattern today:** run the tool loop as plain text, then send **one fresh request** with no tool history that restates the findings in a user message and asks for a flat `json_schema`. This is tested and PASS.

### 7.1 Output budgets

From `test_output_budgets_h01.py`.

| Case | Result |
| --- | --- |
| `max_tokens` omitted | 128 is forwarded (contract default) on all 3 paths; Gemini uses `generationConfig.maxOutputTokens` |
| Explicit 64 or 256 | Forwarded unchanged; the reservation covers input plus that budget |
| Above `ZEROCOST_MAX_OUTPUT_TOKENS` (256) or above the model's `maximum_output_tokens` | `403 zero_cost_policy` before any reservation |
| 1,024 with both limits raised to 1,024 | PASS |
| Reasoning exhausts the budget (empty or `null` content, `length`) on the OpenAI-compatible path | 200, `finish_reason: length`, COMMITTED |
| Gemini `MAX_TOKENS` with no text | UNSUPPORTED: 502, UNKNOWN (**finding N2**: inconsistent with the OpenAI-compatible path). With text: `length`, COMMITTED |
| Truncated tool call | 502, UNKNOWN: `finish_reason_mismatch` for `length` with calls; `invalid_tool_call` for partial argument JSON |
| Truncated structured output | 502, COMMITTED, `post_check_json_output` |

**Configuration needed for agent use (no default changes):**
- `ZEROCOST_MAX_OUTPUT_TOKENS` ≥ the largest budget a client sends. LangChain sends `max_completion_tokens` only when set; otherwise the contract default of 128 applies, which is usually too small for reasoning models.
- Each model's `maximum_output_tokens` in the registry ≥ that budget.
- Clients should always send an explicit budget, for example 512.

## 8. Prioritized H02 fixes (design only; not implemented)

Each direction is listed with its safety constraints and the tests that must exist. No code is written in H01.

| Priority | Direction | Design | Must not change | Tests to add in H02 |
| --- | --- | --- | --- | --- |
| P1 | **A: `parallel_tool_calls`** | Accept a boolean. `false`: forward it where the adapter supports it; where it cannot be forwarded, enforce it locally by refusing (502, existing reason) any response with more than one call. Never ignore it silently. `true`: allowed only with `multiple_tool_calls`; otherwise 400 before dispatch | Default behaviour when absent; the call-count limit (16) | Pinned refusals in F turn into: forwarded on each adapter; local enforcement; `true` without the capability gives 400 |
| P1 | **N1: structured answer after tool history** (new) | Allow `response_format` when the request has tool *history* but declares **no** `tools`. Keep refusing `tools` together with `response_format` | The post-check of JSON output; the refusal of tools plus JSON in one request | S07 refusal flips to PASS; tools plus `response_format` still 400; LangGraph `response_format` agent PASS |
| P1 | **B: OpenRouter diagnostic reason codes** | Map the first `ToolCall` validation error to a fixed sub-reason (table in section 6, closed enum); log it in the existing single diagnostic line | No argument values, names or IDs in logs; accounting UNKNOWN; status 502 | Section 6 cases assert the sub-reason; a fuzz case asserts the enum is closed |
| P2 | **C: bounded schemas** | Accept `anyOf` only as `[T, {"type":"null"}]`. Accept `$ref` only to local `#/$defs/…`, with no cycles, a depth of at most 4 and a capped expanded size | Recursion stays refused; remote refs refused; the post-check validates the expanded schema | `Optional` and `Nested` models PASS; `Tree` and remote `$ref` refused; size and depth limits enforced |
| P2 | **E: text-only list content** | Flatten lists made only of `{"type":"text"}` blocks into one string, joined with `\n`, before validation; size limits apply after flattening | Non-text blocks still refused (400) | Human and tool text blocks PASS; image still refused; byte limit counted after joining |
| P3 | **D: message `name`** | Accept `name` matching `^[A-Za-z0-9_-]{1,64}$` on user and assistant messages. Forward it where the provider supports it, otherwise drop it **with a documented rule**. It is never read by authentication, authorization, quota or routing code | Principal and gateway-key handling | AI and human `name` PASS; a test asserts `name` never reaches the principal or quota context; invalid names give 400 |
| P3 | **F: Gemini continuation settings** | Opt-in settings: lifetime 600–1800 s, entries 128–256, bytes per entry ≤ 64 KiB, and a total memory bound (≤ 16 MiB). Validated at startup; fail closed on bad values | Defaults (600/128/64 KiB); no persistence; no eviction of active entries | The store-level tests in G move to settings; invalid values refuse startup |
| P3 | **N4: Gemini diagnostic reason** (new) | When the Gemini native adapter refuses 2 calls for a model without `multiple_tool_calls`, it logs `unspecified`. Give it the same closed reason (`post_check_tool_calls` or a native equivalent) under direction B | Accounting stays UNKNOWN unless usage is validated | The S06 Gemini case asserts the reason |
| P3 | **N2: Gemini `MAX_TOKENS` without text** (new) | Align with the OpenAI-compatible path: `finish_reason: length`, empty content, COMMITTED when usage validates; keep 502 when usage is missing or invalid | Usage validation | The pinned refusal flips; missing usage still gives UNKNOWN |

**Not proposed:**
- strict function tools;
- image content;
- virtual-alias tool history (the guard stays; task pinning is the documented answer);
- any change to the estimator or to UNKNOWN charging.

## 9. Canary budget (owner-operated, not executed)

This replaces the H00 section 8 campaign with a small canary.

**Preconditions:**
- H02 (if authorized) and H04 have passed;
- the evidence is renewed on the day (no stale attestation);
- an OpenRouter endpoint is verified for stage 6;
- the ledger is backed up;
- no ledger reset, no fresh database, no account or key rotation;
- `max_retries=0`;
- fixed, synthetic prompts;
- `max_tokens` 512 (Groq, OpenRouter) or 256 (Gemini).

The reservation figures use the section 4 measurements plus a small allowance for longer tool results. Each stage runs only if the previous one passed.

| Stage | What | Max requests | Max reserved input (sum) | Peak reservation | Max output budget | Expected accounting | Stage-specific stop |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | Groq non-streaming tool loop, 2 then 5 turns (OpenAI SDK) | 7 | 18,000 | 4,100 | 3,584 | all COMMITTED | any UNKNOWN or non-200 |
| 2 | Gemini non-streaming tool loop, 2 then 5 turns, finishing within 10 minutes | 7 | 19,000 | 4,400 | 1,792 | all COMMITTED | `continuation_unavailable`; UNKNOWN |
| 3 | Structured output: Groq fresh-request flat `json_schema`, then `json_object` | 2 | 2,000 | 1,000 | 1,024 | 2 COMMITTED | 502 `post_check_json_output` once; stop, no repair |
| 4 | Real LangChain 3-turn loop on `g-one` (physical alias), then the LangGraph `StateGraph` 3-turn loop | 6 | 16,000 | 3,200 | 3,072 | all COMMITTED | any refusal not pinned in H01 |
| 5 | Longer loops: Groq 10 turns, then Groq 20 turns only if the local per-minute token limit is ≥ 11,000; Gemini 10 turns | 40 | 230,000 | 11,900 | 15,360 | all COMMITTED; or the documented F05 `local_quota_exhausted` before dispatch on Groq 20 | stop the provider at the first unexpected status |
| 6 | OpenRouter 2-turn tool loop, only on a newly verified endpoint listing `tools`, `tool_choice` and `reasoning` | 2 | 6,000 | 2,800 | 1,024 | 2 COMMITTED | any `invalid_tool_call`: record the H02-B sub-reason, stop |
| 7 | Streaming 3-turn loop on Groq (if time permits) | 3 | 9,000 | 3,200 | 1,536 | 3 COMMITTED | a stream without `[DONE]`; UNKNOWN |
| **Cap** | | **67** | **≈300,000** | **≤ 12,000** | **≤ 27,400** | | |

**Global stop conditions** (carried over from H00 section 8; stop, report, do not retry):
- any new UNKNOWN;
- an upstream 429;
- an unexpected 4xx or 5xx;
- an evidence expiry approaching;
- any sign of a charge;
- more than 2 failures in total.

**Record per request:** alias, status, `finish_reason`, reconciled usage against the estimate, latency, state, diagnostic line. Never record prompts or bodies.

## 10. Container rehearsal plan (H04, offline; no real files mounted)

Design from H00 section 6.2, reviewed against the code:

| Check | Design | How H04 proves it (synthetic only) |
| --- | --- | --- |
| Loopback integrity | The gateway container runs `python -m zerocost_gateway.local_server`, bound to `127.0.0.1:8000` (`local_server.py:29`). The client container uses `--network container:<gateway>`, so both ends are genuine loopback | `curl http://127.0.0.1:8000/health` from the client container: 200. Owner-attested access is accepted only from loopback (`main.py`) |
| Trusted clients only | The only process able to reach the port is one started in the shared namespace; forwarding headers are refused | A request with `X-Forwarded-For` is refused |
| No exposed port | No `-p`/`--publish`; `docker port <gateway>` is empty | A host `curl` to 8000 fails to connect |
| Patched runtime | Built from the branch; Python 3.12.16, OpenSSL ≥ 3.5.10; `local_server` refuses an unsupported runtime at startup | `python -c "import ssl; print(ssl.OPENSSL_VERSION)"` inside the image; `scripts/validate_docker.sh` 15/15 |
| Hardening | Same flags as `validate_docker.sh`: `--read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges`, user `gateway` (uid 10001) | `docker inspect` of the running container |
| Gateway key protection | Passed as `-e NAME` with no value from the owner's shell; never on the command line, in a file in the image, or in `docker inspect` output as a value | H04 uses a synthetic key; `docker history` and `docker inspect` show no value |
| Ledger mount | Mount the **directory** that holds the ledger at `/app/data`, not the file. SQLite needs `quotas.sqlite3-wal`, `-shm` and `quotas.sqlite3.init.lock` beside the database, and `/app` is read-only. `ZEROCOST_QUOTA_DATABASE=/app/data/quotas.sqlite3` (image default) | Rehearse with a temporary synthetic directory: start, run 2 synthetic requests, check that the 3 sidecar files appear |
| Permissions | The directory and files must be owned by, or writable for, uid 10001; mode 0700 on the directory, 0600 on the files; no world access | `stat` inside the container; a test that a read-only mount fails closed at startup (`QuotaPersistenceError`) |
| Preserved accounting across replacement | Stop the container with `docker stop` (graceful, so the WAL is checkpointed or kept with its database), keep the directory, start a new container on the same directory; never copy the `.sqlite3` file without its `-wal` | Rehearsal: N synthetic reservations, replace the container, check that the remaining capacity is unchanged and the states are identical |
| One writer | Never run two gateway containers on the same ledger directory | Documented in the runbook; the init lock serializes setup only |
| No private data in image layers | `.dockerignore` admits only `pyproject.toml`, `uv.lock`, `README.md`, `LICENSE`, `NOTICE`, `src/**/*.py` and two packaging files. The image is built with `uv sync --locked --no-dev`, so **LangGraph and the other example dependencies are not in the image** | `docker history --no-trunc`; list `/app` and the site-packages in the image; check that there is no `langgraph` package |

**H04 rehearsal outline (synthetic):**
1. Build the image from the branch.
2. Run `scripts/validate_docker.sh`.
3. Start the gateway container with a synthetic registry, a synthetic gateway key and a temporary ledger directory.
4. Start a client container in the shared network namespace and run the H01 direct-HTTP 2-turn script against a fake provider, or `/health` and `/v1/models` if no fake upstream is reachable without a network.
5. Replace the gateway container and compare the ledger states.
6. Remove all synthetic data.

## 11. Verification

All commands ran on 2026-12-07 on macOS (arm64).

| Check | Command | Result |
| --- | --- | --- |
| Full suite with LangGraph | `env -i PATH=/usr/bin:/bin PYTHONPATH=<scratch site with langgraph> .venv-local/bin/pytest -q -p no:cacheprovider` | PASS: 1,339 passed |
| Full suite in the unmodified `.venv-local` | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider -rs` | PASS: 1,332 passed, 7 skipped (`could not import 'langgraph'`). `.venv-local` was not modified |
| Dedicated agent tests | `pytest -q tests/integration/*_h01.py` (with LangGraph) | PASS: 171 passed |
| Pinned refusals | `pytest -q -m baseline_refusal` | 19 passed (all UNSUPPORTED) |
| Ruff | `.venv-local/bin/ruff check .` and `ruff format --check .` | PASS (after `ruff format` on the new test files only) |
| Lock | `uv lock --check` (uv 0.9.26, the version pinned in the Dockerfile; Linux container `python:3.12-slim@sha256:5b5f…`) | see section 11.1 |
| CI-equivalent run | `uv sync --locked --all-groups` and `uv run --locked --all-groups pytest -q` in the same container | see section 11.1 |
| Dependency audit | OSV `querybatch` for the exact added versions | PASS: no known advisory for `langgraph` 1.2.25, `langgraph-checkpoint` 4.3.2, `langgraph-prebuilt` 1.1.3, `langgraph-sdk` 0.4.14, `ormsgpack` 1.13.1, `xxhash` 4.1.0. Historical advisories (`langgraph-checkpoint` < 4.0.0 and < 4.1.1, `langgraph-sdk` < 0.4.6) are fixed in the locked versions |
| Licences | PyPI metadata | `langgraph`, `-checkpoint`, `-prebuilt`, `-sdk`: MIT; `ormsgpack`: Apache-2.0 OR MIT. All compatible with the project's Apache-2.0 licence |
| Lock change | `git diff uv.lock` | Exactly 5 added packages (the four `langgraph*` and `ormsgpack`) plus the `examples` specifier; no other version changed; 91 → 96 packages |
| Runtime unaffected | Dockerfile `uv sync --locked --no-dev` | `examples` is a dependency group, so the image and the runtime install exclude it |
| Whitespace | `git diff --check` | see section 11.1 |
| Secret scan | gitleaks (pinned image), working tree | see section 11.1 |

### 11.1 Results of the final checks

| Check | Result |
| --- | --- |
| `uv lock --check` (uv 0.9.26, Linux container, uid 1000) | PASS: "Resolved 96 packages" |
| `uv sync --locked --all-groups` and `uv run --locked --all-groups pytest -q` (uid 1000) | PASS: 1,332 passed, 7 skipped. The skips are `test_protected_storage.py:898` "git unavailable": the slim image has no `git` binary. All 171 H01 tests ran with `langgraph` installed |
| Same suite as **root** (uid 0) | 3 failures in `test_reliability_m08.py`: `recovery_committed_while_the_destination_is_down`, `unusable_ledgers_fail_closed[read_only_file]` and `offline_example_demonstrates_every_step`. **Pre-existing and environmental**: the same 3 fail on a clean `git archive HEAD` in the same container, because root ignores the file permissions those fault injections rely on. Not caused by H01; CI and `.venv-local` run as non-root |
| `git diff --check`; trailing-whitespace scan of the new files | PASS |
| Privacy scan of the changed and new files (personal name, home paths, e-mail patterns) | PASS: no match |
| gitleaks (pinned image) on a scratch copy of tracked and new non-ignored files, redacted | 1 finding, the known `curl-auth-header` at `docs/milestones/M07_1_VALIDATION_REPORT.md:183` (unchanged since M07.1). Nothing in H01 files |

## 12. Owner-operated offline commands

None of these needs credentials or network access to a provider. The LangGraph tests need `langgraph` in the environment.

```sh
# 1. Unmodified reviewed environment (LangGraph tests skip with a reason):
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -rs

# 2. CI-equivalent, all groups, inside the pinned base image (needs PyPI access for the sync):
docker run --rm -v "$PWD":/src:ro python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 \
  sh -ec 'pip install -q uv==0.9.26 && cp -r /src /w && cd /w && rm -rf .venv-local \
          && uv lock --check && uv sync --locked --all-groups \
          && uv run --locked --all-groups pytest -q tests/integration/ -k h01'

# 3. Where uv is available locally (as in CI):
uv sync --locked --all-groups
uv run --locked --all-groups pytest -q tests/integration/test_agent_harness_h01.py \
  tests/integration/test_agent_frameworks_h01.py tests/integration/test_output_budgets_h01.py \
  tests/integration/test_agent_reservations_h01.py tests/integration/test_gemini_continuation_h01.py \
  tests/integration/test_openrouter_diagnostics_h01.py
uv run --locked --all-groups pytest -q -s tests/integration/test_agent_reservations_h01.py  # print the tables
uv run --locked --all-groups pytest -q -m baseline_refusal                                 # pinned refusals
```

Never run these against the owner's ledger, store, audit database or private registry. The tests create temporary synthetic data only.

## 13. Owner validation and preserved limitations

**Validated by the owner on 2026-12-07**, within the offline synthetic integration scope. Accepted evidence:
- 1,339 passing tests with the complete locked dependencies, in an appropriate non-root environment;
- 171 new agent-compatibility tests;
- the OpenAI SDK, LangChain and LangGraph exercised against the real gateway;
- synthetic loops of 2, 5, 10 and 20 turns;
- 19 current unsupported behaviours documented;
- production source unchanged;
- LangGraph restricted to the `examples` group;
- the five new locked dependencies reviewed.

**Preserved limitations:**
- Long agent loops have **not** been tested live.
- Running as root invalidates three existing filesystem-permission tests (`test_reliability_m08.py`).
- Seven Git-dependent tests (`test_protected_storage.py`) skip where no `git` binary exists.
- Seven LangGraph tests skip when the `examples` dependencies are not installed, for example in the unmodified `.venv-local`.

### 13.1 Owner-side install of the complete locked dependencies (isolated)

This creates a **separate** environment, `.venv-agents/` (ignored by Git), from the reviewed interpreter. It installs every locked group (`dev` and `examples`) and never modifies `.venv-local`, the system Python or the global configuration.

uv is installed into a throw-away tool environment, pinned to the version the Dockerfile uses and verified by hash. Network access is needed for PyPI only.

```sh
PY=.runtime/python/cpython-3.12.16-macos-aarch64-none/bin/python3   # base interpreter of .venv-local
TOOLS="${TMPDIR:-/tmp}/zcgw-uv-0.9.26"
"$PY" -m venv "$TOOLS"
printf 'uv==0.9.26 --hash=sha256:1b012e6c4dfe767f818cbb6f47d02c207c9b0c82fee69a5de6d26ffb26a3ef3c\n' > "$TOOLS/uv-requirements.txt"
"$TOOLS/bin/pip" install --require-hashes --only-binary :all: -r "$TOOLS/uv-requirements.txt"
UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT="$PWD/.venv-agents" \
  "$TOOLS/bin/uv" sync --locked --all-groups --python "$PWD/$PY"
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q -rs
```

The hash is that of `uv-0.9.26-py3-none-macosx_11_0_arm64.whl` on PyPI.

Run on 2026-12-07 in a scratch directory, with the same commands: `uv sync --locked` installed the locked set unchanged, and the suite gave **1,339 passed, 0 skipped**.

To remove the environment, delete `.venv-agents/` and the tool directory. Both are disposable.
