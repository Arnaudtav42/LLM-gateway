# Integrating a hackathon application with the gateway

Practical guide for connecting the owner's hackathon application to the H05 gateway. Status words follow the [agent guide](AGENT_GUIDE.md):

| Feature | Status |
| --- | --- |
| Groq two-turn native tool loop | **LIVE** (H05.1, owner-reported) |
| LangGraph multi-turn tool loop (3 turns), LangChain explicit tool loop, strict `json_schema` output without tool history | **LIVE** (H05.2 stages A–C, owner-reported, 2026-12-11) |
| The reference worker | **NOT VERIFIED** live until H05.2 stage D passes ([plan](H05_2_PLAN.md) section 4.1); offline verified against the real gateway with synthetic providers |

## 1. Topology: where the application must run

**Network:**
- The gateway listens on `127.0.0.1:8000` **inside** its container (`zcgw-h05-gw`), with no published port.
- Free-tier evidence is honoured only for loopback requests.
- Consequence: **a process on the host cannot reach it.** The application's LLM-calling code must run in a container that shares the gateway's network namespace:

```sh
docker run --rm --network container:zcgw-h05-gw --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --cap-drop ALL --security-opt no-new-privileges --memory 1g --pids-limit 256 \
  -e GATEWAY_API_KEY -v "$APP_INPUT":/input:ro -v "$APP_OUTPUT":/output \
  <your-application-image> <your-analysis-command>
```

**What the application container must never receive:**
- a provider key (`ZC_*`) or any `ZEROCOST_*` variable;
- the ledger volume;
- the registry folder.

It gets only the gateway API key, under a name of your choice (here `GATEWAY_API_KEY`), typed at a hidden prompt (`read -rs GATEWAY_API_KEY && export GATEWAY_API_KEY`).

**A web interface cannot simply be published from this container.**
- A container that shares a namespace cannot publish ports, and the gateway container must keep publishing none.
- **Recommended:** run the LLM part as a batch or CLI worker that reads inputs from `/input` and writes results to `/output`. Serve any interface separately from those files.
- Any other arrangement changes the reviewed isolation and needs its own review.

## 2. Client settings

| Setting | Value |
| --- | --- |
| Base URL | `http://127.0.0.1:8000/v1` (OpenAI-compatible) |
| API key | The gateway key, **never** a provider key |
| `model` | `agent-groq` (physical alias). Keep the same alias for every turn of a conversation; tool history is refused on virtual aliases |
| `max_tokens` | 1024 at most (requests above the gateway cap are refused before dispatch); 512 to leave more room for input |
| Retries | `max_retries=0`. Retrying is your explicit decision, never automatic |
| Timeout | At least 30 s (observed: up to 5.3 s per turn) |
| Streaming | Off |
| `parallel_tool_calls`, `tool_choice` | Do not send them: not declared for this model |
| Tools | At most 16, run by **your** code. Validate the arguments against your schema and cap each result |

## 3. Size budget per request (the limit you will hit first)

A request reserves `ceil(1.25 × request bytes) + max_tokens` tokens against the 8,000 tokens per minute limit. Request bytes means every message so far plus the tool definitions.

| `max_tokens` | Largest request body that can ever be accepted |
| --- | --- |
| 1024 | about 5.5 KB |
| 512 | about 6 KB |

**Design for it:**
- Send short extracts and summaries, never whole files or logs.
- Keep tool results small: a few hundred bytes of structured findings each.
- Keep tool loops short: every turn resends the whole history.
- Begin a fresh request with restated findings rather than growing one conversation.

Several requests within one minute share the same 8,000-token budget. Completed requests count their actual usage; requests in flight count their full reservation.

## 4. Minimal examples (fictional data)

**OpenAI SDK tool loop:**

```python
import json, os
import openai

client = openai.OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key=os.environ["GATEWAY_API_KEY"],
    max_retries=0,
    timeout=60,
)
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_artifact",
            "description": "Return metadata for one fictional artifact id.",
            "parameters": {
                "type": "object",
                "properties": {"artifact_id": {"type": "string", "pattern": "^art-[0-9]{3}$"}},
                "required": ["artifact_id"],
                "additionalProperties": False,
            },
        },
    }
]


def run_tool(name, arguments):  # your code runs the tool; validate everything
    args = json.loads(arguments)
    if name != "lookup_artifact" or set(args) != {"artifact_id"}:
        raise ValueError("unexpected tool call")
    return json.dumps({"id": args["artifact_id"], "kind": "fictional-log", "events": 3})


messages = [
    {
        "role": "user",
        "content": "Use lookup_artifact on art-042, then summarise it in one sentence.",
    }
]
for turn in range(4):  # explicit request budget
    reply = client.chat.completions.create(
        model="agent-groq", messages=messages, tools=TOOLS, max_tokens=1024
    )
    choice = reply.choices[0]
    if choice.finish_reason != "tool_calls":
        break
    messages.append(choice.message.model_dump(exclude_none=True))
    for call in choice.message.tool_calls:
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call.id,
                "content": run_tool(call.function.name, call.function.arguments),
            }
        )
print(choice.finish_reason, choice.message.content)
```

**LangChain and LangGraph:**
- Use `ChatOpenAI(model="agent-groq", base_url=..., api_key=..., max_retries=0, max_tokens=1024)` with `bind_tools(...)`.
- With LangGraph, set a `recursion_limit` as the step budget.
- Examples: [`langchain_tool_loop.py`](../../examples/agents/langchain_tool_loop.py) and [`langgraph_structured.py`](../../examples/agents/langgraph_structured.py).

**Structured JSON output** (only once H05.2 stage C passes and the JSON-enabled registry is in use):
- Use `with_structured_output(schema, method="json_schema", strict=True)`, or `response_format` with a strict `json_schema`.
- Send it in a **fresh request with no tools and no tool history**, restating your validated findings ([agent guide section 7.3](AGENT_GUIDE.md)).
- `strict=True` is required.
- Until then, ask for plain text and parse it in your code.

## 5. Reference worker (copy its patterns)

[`examples/agents/triage_worker.py`](../../examples/agents/triage_worker.py) is a generic, live-capable application client. It needs only `openai` and the standard library, and is H05.2 stage D. It reads `.txt` extracts from a folder and prints one sanitized JSON line per task (redirect it to `/output`):

```sh
python triage_worker.py --input /input > /output/results.jsonl     # inside the worker container
```

| Need | How the worker does it |
| --- | --- |
| Bounded forensic extracts | `bound_extract` cuts each input to 1,500 UTF-8 bytes on a character boundary, before anything else. Extracts must already be synthetic or sanitized (section 7) |
| Size estimate before submission | `estimate_reservation` mirrors the gateway's reservation (`ceil(1.25 × bytes) + max_tokens`); `fits` refuses anything above 8,000 − 500 (safety margin). A refused task ends `too_large` and **nothing is sent** |
| Native tool calling | One allowlisted tool (`lookup_artifact`), arguments validated, results capped at 1,024 bytes; at most 3 tool calls and 4 requests per task |
| Physical model affinity | The first reply's `model` must be an accepted alias and then pins the task; a later change ends it `affinity_lost`. Never send a virtual alias with tool history |
| Local quota exhaustion | 429 ends the task `quota_exhausted` with the error code and `Retry-After`; no retry. Later tasks do not use that alias |
| Independent tasks | `run_tasks`: each task is a new conversation with its own budget. With one alias (`agent-groq`), the remaining tasks are reported `deferred` once it is exhausted or unavailable; run them later as new tasks |
| Unavailable model | 5xx, timeout or connection error ends the task `unavailable`: ambiguous, stays charged, never retried. Later tasks skip that alias |
| Other refusals | 401/403 end the task `policy_refused`; 400/404 `refused`; `finish_reason: length` ends it `length` |

**Offline proof** (synthetic, no network, the real gateway and ledger), [`triage_worker_offline.py`](../../examples/agents/triage_worker_offline.py):
- a normal task: final answer in 2 requests, both COMMITTED;
- an unbounded 20 KB extract estimates at 26,491 tokens, while the bounded one estimates at 3,361;
- quota exhaustion: the next task moves to the next allowed alias;
- an unavailable model: one UNKNOWN reservation stays charged, and the next task moves on.

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/triage_worker_offline.py
```

**Why the worker must share the gateway's network namespace** (the loopback constraint):
- The free-tier evidence is honoured only for requests from loopback. This is the control that keeps any other machine or container from spending the owner's quota.
- Publishing a port, adding a proxy, or attaching the application to the gateway network would expose the gateway to non-loopback callers.
- The batch-worker pattern costs nothing in isolation and keeps the application code unchanged: inputs in, results out.
- An interactive interface reads the result files from a separate, ordinary container.

## 6. Errors: what the application must do

| Response | Meaning | Do |
| --- | --- | --- |
| 429 `local_quota_exhausted` (may carry `Retry-After`) | A local limit (per minute or per day) is full | Stop the task; resume later as a new task |
| 429 `provider_rate_limit` | Groq refused; a cooldown is recorded | Stop the task; wait for the cooldown |
| 403 `zero_cost_policy` | Policy refusal (evidence expired, request too large, cap exceeded…) | Stop; tell the operator. Never work around it |
| 401 | Wrong or missing gateway key | Fix the configuration |
| 502 / 503, timeout, connection error | Ambiguous: the request may have reached Groq; it stays charged | Do **not** retry automatically. Stop the task |
| `finish_reason: length` | Output budget used up, often by reasoning | Stop; shorten the input or the task |

**Checking the budget** (operator, read-only): `docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status`.

## 7. Data rules

- **Send only synthetic or sanitized data.** No real case material, personal data, credentials or evidence content goes to a free-tier provider. Check Groq's data terms yourself before changing this rule.
- **Gemini is for private developer testing only.** It is never used for inference that third-party users trigger, and has its own authorization.
- **Never log or commit:** the gateway key, prompts containing private material, or the gateway's private files.
