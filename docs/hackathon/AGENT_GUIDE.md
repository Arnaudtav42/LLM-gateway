# Agent integration guide (hackathon)

How to run bounded tool-using agents through the gateway on free-tier providers. Written in H03; applies to the `hackathon-readiness` branch (v0.1.0 plus the H02 changes).

**Status words used here:**
- **LIVE (owner-reported):** validated against the real provider by the owner;
- **OFFLINE:** implemented and tested against synthetic providers only;
- **NOT VERIFIED:** not tested live; do not rely on it;
- **UNSUPPORTED:** refused by the gateway by design.

Synthetic tests prove the gateway side only. They say nothing about whether a provider model supports a feature, or about its prices, quotas or availability.

## 1. Rules that never change

- The gateway never executes tools. Your application runs them, validates their arguments and bounds their results.
- There is no paid fallback.
- There is no fallback after an ambiguous failure or after streamed output.
- A conversation with tool history never moves to another provider: tool history is refused on virtual aliases.
- An UNKNOWN reservation stays charged in full.
- Nothing resets, raises or bypasses a quota.
- Clients use `max_retries=0`. Retrying is an explicit application decision, never automatic.

## 2. Provider profiles

| Capability | A: primary agent (Groq) | B: secondary agent (Gemini native) | C: complementary text (OpenRouter) |
| --- | --- | --- | --- |
| Text | LIVE | LIVE | LIVE (one free endpoint) |
| 2-turn non-streaming tool loop | LIVE | LIVE (signature policy `required`) | NOT VERIFIED (H00: endpoint 404 on one model; `invalid_tool_call` on another) |
| Loops of 5 to 20 turns | OFFLINE (H01) | OFFLINE (H01) | OFFLINE (H01) |
| Text streaming | LIVE | DEFERRED | DEFERRED |
| Streamed tool call | LIVE (one call); full streaming loop OFFLINE | UNSUPPORTED | NOT VERIFIED |
| `json_object` / `json_schema` (no tool history) | OFFLINE | UNSUPPORTED | OFFLINE |
| JSON answer after tool history (`json_after_tool_history`) | OFFLINE (H02) | UNSUPPORTED (registry refuses it) | OFFLINE (H02) |
| Nested schemas with local `$defs` and nullable `anyOf` | OFFLINE (H02) | UNSUPPORTED (no JSON output) | OFFLINE (H02) |
| `parallel_tool_calls` | OFFLINE (H02) | UNSUPPORTED (registry refuses it) | OFFLINE (H02) |
| Message `name`, text content blocks | OFFLINE (H02) | `name` UNSUPPORTED; text blocks OFFLINE | OFFLINE (H02) |
| Named or required `tool_choice` | OFFLINE | UNSUPPORTED | OFFLINE |
| Vision, audio, server-side tools | UNSUPPORTED | UNSUPPORTED | UNSUPPORTED |

The LIVE evidence covers specific models only (H00 report, section 2). For any other model, everything is NOT VERIFIED until you check it.

**Suggested roles:**
- **A:** multi-turn tool tasks and structured final answers, once H05 stage 3 passes.
- **B:** short native tool tasks. For structured output, use the fresh-request workaround in section 7.3.
- **C:** single-request text analysis only.

## 3. Configuration

| File | Purpose |
| --- | --- |
| [`config/agent.example.yaml`](../../config/agent.example.yaml) | Registry for the three profiles. Physical aliases are `agent-groq`, `agent-gemini` and `agent-openrouter`. The independent-task virtual aliases are `agent-task` (A or B) and `text-task` (A, B or C). One provider attempt, no 429 fallback, local quota caps. Declares only LIVE capabilities. Everything is disabled. |
| [`config/agent.h05-candidates.example.yaml`](../../config/agent.h05-candidates.example.yaml) | The H02 capability declarations, kept separate. Merge each one only after the H05 stage named in it passes. |
| [`config/agent.example.env`](../../config/agent.example.env) | Environment settings: output cap 1024, provider timeout 30 s, request and tool bounds, Gemini continuation at 1800 s and 256 entries. Live inference and paid fallback are off. |

**To use the configuration:**
1. Copy the files to Git-ignored `*.local.*` files. Never overwrite an existing owner configuration.
2. Replace each `VERIFY` value only with facts you checked that day.
3. Decide every quota limit before the first request: limits freeze on first use.

Production defaults are unchanged (`ZEROCOST_MAX_OUTPUT_TOKENS=256`, continuation 600 s and 128 entries). The example only sets explicit values.

**Bounds that apply to every request:**
- the whole request body is at most `ZEROCOST_MAX_REQUEST_BYTES` (default 64 KiB), and that **includes the full transcript**;
- at most 128 messages;
- at most 16 tools and 16 tool calls;
- each tool result is at most 64 KiB;
- `ZEROCOST_PROVIDER_TIMEOUT_SECONDS` limits each provider call, and the routing profile's `deadline_seconds` limits the whole request.

## 4. Output budgets

**How `max_tokens` is accepted.** A request's `max_tokens` (or `max_completion_tokens`) must be:
- at most 4096 (the contract limit);
- at most `ZEROCOST_MAX_OUTPUT_TOKENS` (default 256);
- at most the model's `maximum_output_tokens`.

Anything above these limits is refused before dispatch with 403 `zero_cost_policy` (`unsafe_request_bounds`).

**If the client omits `max_tokens`:** the gateway uses **128**. That is too small for most agent turns, and LangChain omits it unless you set it.

**Reasoning tokens use the same budget.** Reasoning models such as gpt-oss count their hidden reasoning against `max_tokens`. With a small budget they return `finish_reason: "length"` with little or no visible text. On Gemini, a `MAX_TOKENS` stop with no text returns `length` and stores nothing.

**What to do on `length`:** treat it as a failed step. Do not resend the same transcript in a loop.

| Task | Starting `max_tokens` | Notes |
| --- | --- | --- |
| Simple tool selection (non-reasoning model) | 512 | One or two calls with short arguments. |
| Tool selection on a reasoning model | 1024 | Reasoning comes first. Raise to 2048 only if `length` is observed. |
| Multi-turn investigation (each turn) | 1024 | The reservation is input + `max_tokens` on **every** turn: see section 6. |
| Structured final answer | 1024 to 2048 | Bound the schema (`maxItems`, `maxLength`) so the answer fits. |
| Independent text analysis (single request) | 2048 to 4096 | Needs `ZEROCOST_MAX_OUTPUT_TOKENS` at least as high, and a model limit at least as high. |

**Setting the cap.** Set `ZEROCOST_MAX_OUTPUT_TOKENS` to the largest budget you will actually use, not to 4096 by default. Every reservation holds `max_tokens` until reconciliation.

## 5. Gemini continuation capacity

**Why the store exists.** Gemini tool turns need the provider's signed native parts sent back. The gateway keeps them in an in-memory store, keyed by an HMAC of the exact transcript.

**Behaviour, measured in `tests/integration/test_agent_examples_h03.py` and `test_agent_compat_h02.py`:**

| Fact | Consequence |
| --- | --- |
| Every successful **non-streaming** Gemini answer stores **one entry**, including text-only answers without tools. Nothing is stored for a `length` stop with no text, or for a failed request. | Entries ≈ successful Gemini responses within the lifetime. |
| Every later turn re-reads the entries of **all** earlier assistant turns. | The turn-1 entry must still exist at the last turn: **task duration must stay below the lifetime.** A task that outlives it is refused mid-task with 400 `continuation_unavailable`, before dispatch. |
| The lifetime counts from each write. Reads never extend it, and there is no eviction. | Entries are **not released when a conversation finishes.** They only expire. |
| A full store refuses new turns, including the next turn of an **active** task, with `continuation_unavailable`. In-flight requests also reserve a slot. | Concurrency and the request rate must be bounded (see the guard below). |
| A repeated task never reuses entries: the gateway issues new tool-call IDs on every answer. | Plan with no sharing. |
| The store is in memory. | A restart loses every entry, and active Gemini tasks cannot continue. Start a new task. |
| Each entry is at most 64 KiB. All entries together are at most 16 MiB (256 × 64 KiB). | A valid answer whose native parts exceed 64 KiB is refused with 400 `continuation_unavailable` **after** the provider answered. The reservation is COMMITTED and charged, and the client receives nothing. Separately, answer content over 65,536 characters gives 502 with UNKNOWN accounting. |
| The entries hold the model's text, the tool-call arguments and the thought signatures. | A longer lifetime means more sensitive data held longer in process memory (1800 s is three times the default). |

**Entries used:**

| Workload | 5 turns | 10 turns | 20 turns |
| --- | --- | --- | --- |
| One agent | 5 | 10 | 20 |
| 2 concurrent agents | 10 | 20 | 40 |
| 4 concurrent agents | 20 | 40 | 80 |
| 8 concurrent agents | 40 | 80 | 160 |

**Repeated independent tasks** add up until each entry expires. The store holds at most `max_entries` successful Gemini answers per lifetime:
- 1800 s and 256 entries: at most 25 ten-turn tasks every 30 minutes;
- 600 s and 128 entries: at most 12 ten-turn tasks every 10 minutes.

**Recommended limits for 1800 s and 256 entries:**
- at most **4 concurrent Gemini tasks**;
- at most **20 turns** per task;
- each task finished within **20 minutes**, which leaves a 10-minute margin;
- tool results of at most **2 KiB** each, and at most **2048** output tokens per Gemini turn, to keep the per-entry size low.

**Continuation guard.** Add a rolling `REQUESTS` limit (`agent-gemini-continuation-guard` in the example):
- on a **`provider`-type scope** that every Gemini target lists. The store is shared by all Gemini targets, accounts, credentials and aliases of one gateway process; an `account` scope covers only that account's targets;
- window = the store lifetime **plus** the routing deadline (1860 s for 1800 s): the ledger finalizes a request just before its entry is written;
- capacity ≤ `max_entries` − 16 (for example 240 for 256), leaving room for continuation slots taken by requests that have not reserved quota yet;
- the quota then refuses the request with 429 `local_quota_exhausted` **before** dispatch.

**What the guard does not cover** (tested in H04):
- a forward jump of the wall clock (for example after a laptop sleep with Docker Desktop) releases the guard before the entries expire. Restart the gateway after a host sleep: a restart empties the store and active Gemini tasks must start again;
- nothing checks that the guard still matches the continuation settings. Re-derive it whenever `ZEROCOST_GEMINI_CONTINUATION_*` changes, and remember that a used limit cannot be modified (add a new, stricter one instead);
- more than 16 Gemini requests arriving at the same moment can still exhaust continuation slots transiently (refused before dispatch, not charged).

Size every other Gemini limit from your own quota, not from this guide.

## 6. Quota planning

**Reservations.** Before dispatch, every enabled limit of every scope of the target must have room for the request. They are checked together in one transaction.
- The **input estimate** is about one token per byte of the serialized messages, tools and `response_format`, plus per-message framing and a 25 % margin.
- Measured, that is **1.31 to 1.42 tokens per byte** of the outbound body. Real tokenizers produce about one token per 3–4 bytes.
- The input estimate is therefore about **5 times** the likely usage. That is intended, and the estimator is unchanged.
- The reservation is the input estimate **plus the full `max_tokens`**. Each request also takes 1 request unit and, if configured, 1 concurrent slot.

**Confirmed usage.**

| `accounting_basis` | After a successful answer | When usage is missing or the outcome is ambiguous (timeout, malformed answer, crash) |
| --- | --- | --- |
| `actual` | COMMITTED: charged the provider-reported usage | **UNKNOWN**: the whole reservation stays charged until the window passes |
| `estimated`, `reserved_maximum`, `provider_admission` | The reserved amount stays charged | The reserved amount stays charged |

Consequences:
- A refused request (`local_quota_exhausted`) is never dispatched and charges nothing.
- An UNKNOWN **concurrent** slot may stay held indefinitely. Recovery is owner-operated, with evidence (see [M03_QUOTAS](../M03_QUOTAS.md)).

**Windows.**

| Window | Behaviour |
| --- | --- |
| `rolling` | Counts the last `duration_seconds`. Usage leaves the window gradually. |
| `fixed` | Resets at `anchor` + n × `duration_seconds`. |
| `calendar_day` | Resets at local midnight in `timezone`. |
| `concurrent` | Counts in-flight requests. It never resets. |

**Illustrative budget.** These are synthetic H01 measurements, not real consumption:
- profile A path, `lookup_record` results of about 60 bytes;
- 2 tool declarations (1,246 bytes);
- `max_tokens` 512;
- synthetic usage at 4 bytes per token.

| Task (requests) | Largest single reservation | Sum of reservations | Synthetic usage, sum | Gemini largest reservation |
| --- | --- | --- | --- | --- |
| 2 | 2,755 | 5,072 | 872 | 2,822 |
| 5 | 4,061 | 15,941 | 2,748 | 4,331 |
| 10 | 6,232 | 42,754 | 7,389 | 6,840 |
| 20 | 10,586 | 129,011 | 22,353 | 11,869 |

**How capacity stops long tasks.** A request is dispatched only if its whole reservation fits in the remaining capacity of every limit at that moment.

*Example.* Take a 6,000-token per-minute local limit:
- it lets a 5-turn task finish;
- it refuses turn 10 of a 10-turn task (6,232 > 6,000) with `local_quota_exhausted`, even though the whole task uses far less;
- with 2 concurrent agents, the in-flight reservations of both count at once.

Size each per-minute token limit above:
- your largest single reservation × your concurrency cap;
- plus margin for the reservations still in flight.

Under `actual`, a daily limit only needs to cover the confirmed usage plus every UNKNOWN reservation. Plan as if each UNKNOWN keeps a whole reservation.

Use your own measured ratios before raising anything. Section 9 of the H01 report and H05 give the measurement plan.

## 7. Agent task lifecycle

### 7.1 Steps

1. **Select a target (client).** Send the first request of a **new, independent** task to a virtual alias (`agent-task`). The gateway picks an eligible physical target within quota, authorization and capability rules (gateway feature).
2. **Pin it (client).** Read `model` from the response: it is the physical alias. Check it against the aliases the task accepts. Send every later turn to that alias only (example: [`pinned_task.py`](../../examples/agents/pinned_task.py)).
3. **Run bounded tool calls (client).** Execute only allowlisted tools. Validate the arguments against your schema and cap each result size. Never execute anything the model invents.
4. **Track budgets (client).**
   - Set a maximum number of requests and of tool calls per task.
   - Stop on `finish_reason: "length"`, on any 4xx or 5xx, or when a budget is reached.
   - The gateway separately enforces its request, tool and quota bounds.
5. **Produce the final result (client).**
   - On A or C: a structured answer with the history, only once `json_after_tool_history` is verified.
   - Otherwise: the fresh request of section 7.3.
6. **Terminate explicitly (client).** Record the result in your application. Do not keep the conversation open, because Gemini entries stay held until they expire anyway.

### 7.2 Frameworks

| Client | How to apply the lifecycle |
| --- | --- |
| OpenAI SDK | An explicit loop with `max_retries=0` and a request counter ([`openai_agent_loop.py`](../../examples/agents/openai_agent_loop.py)). Append `message.model_dump(exclude_none=True)` so the tool-call IDs round-trip. |
| LangChain | `ChatOpenAI(model=<physical alias>, max_retries=0, max_tokens=...)`, `bind_tools` and `ToolMessage`, with `max_turns` ([`langchain_tool_loop.py`](../../examples/agents/langchain_tool_loop.py)). For structured output, call `with_structured_output(schema, method="json_schema", strict=True)`. **`strict=True` is required:** LangChain sends `strict: false` by default, and the gateway refuses that. |
| LangGraph | A model node and a `ToolNode`, with `recursion_limit` as the step budget ([`langgraph_structured.py`](../../examples/agents/langgraph_structured.py)). Bind the model to a **physical** alias. A graph on a virtual alias is refused at its second turn. |

### 7.3 Structured output after tool history on Gemini (or any target without the capability)

The gateway refuses JSON output after tool history unless the target declares `json_after_tool_history` (Groq and OpenRouter models only). The bounded workaround ([`fresh_request_workaround.py`](../../examples/agents/fresh_request_workaround.py)):

1. **Finish the tool loop.** End it explicitly on its physical alias.
2. **Keep only application-owned findings.** These are the validated tool results your code produced. Never keep provider messages, tool-call IDs or thought signatures.
3. **Restate the findings in one fresh request.** Cap the restated findings (4 KiB in the example). Send no tool history and no `tools`, with `response_format` set to a strict schema, to any target that declares `json_schema_output`.

The fresh request is a new task with its own budget, not a migration of the conversation.

### 7.4 Quota exhaustion and failures mid-task

Example: [`quota_exhaustion.py`](../../examples/agents/quota_exhaustion.py).

On 429 (`local_quota_exhausted` or `provider_rate_limit`), on `continuation_unavailable`, or on an ambiguous failure:
1. **Stop the conversation.** Do not retry in a loop, and do not switch provider within it.
2. **Keep your application-owned results.**
3. **Start a new task only if separately authorized.** It is a new task, on any eligible target, with a fresh request that restates those results. No signature or provider-native state is ever transferred.

There is no silent migration: a conversation is never moved behind your back. Moving one yourself is refused because tool history is refused on virtual aliases.

## 8. Offline examples

All examples are in [`examples/agents/`](../../examples/agents/). They use synthetic providers and fictional tools only. Each one blocks the network and refuses to run if any `ZEROCOST_*` variable is set.

Run from the repository root:

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/openai_agent_loop.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/langchain_tool_loop.py
env -i PATH=/usr/bin:/bin .venv-agents/bin/python examples/agents/langgraph_structured.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/fresh_request_workaround.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/pinned_task.py
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/quota_exhaustion.py
```

Each prints `<name>: PASS (...)`. `langgraph_structured.py` needs the `examples` group (`.venv-agents`, H01 report section 13.1). The smoke tests are in `tests/integration/test_agent_examples_h03.py`.
