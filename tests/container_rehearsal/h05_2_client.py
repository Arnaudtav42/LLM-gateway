"""H05.2 bounded live stages on one physical alias (OWNER-RUN; never run by the agent).

Run from the trusted client container that shares the gateway's network namespace, ONE
stage per invocation, with the owner's ledger checkpoint between stages
(docs/hackathon/H05_2_PLAN.md):

    python h05_2_client.py A    # LangGraph multi-turn native tool calling   (3 requests)
    python h05_2_client.py B    # LangChain explicit bind_tools loop        (2 requests)
    python h05_2_client.py C    # strict JSON schema, no tools, no history  (1 request)
    python h05_2_client.py D    # the generic application worker            (2 requests)

Safety, enforced on the client's own HTTP transport BEFORE anything is sent:

- a hard per-stage request budget (A 3, B 2, C 1, D 2): one more request is refused
  locally and never dispatched;
- every request must target the stage alias, with exactly one output bound
  (``max_tokens`` or ``max_completion_tokens``) <= 1024, no streaming,
  no ``parallel_tool_calls``, no ``tool_choice``, no ``n``; stage C must carry a strict
  ``json_schema`` and no tools or tool history; the other stages must not ask for JSON.
  A violation is refused locally and stops the stage.

Every framework client uses ``max_retries=0``. Output: one sanitized JSON line per
dispatched request (status, model, finish reason, tool-call count, usage, latency, error
code), then one ``stage_result`` line. No prompt, answer, tool argument, id or key is
printed. The gateway key is read from ``H05_GATEWAY_KEY``.
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402

ALIAS = "agent-groq"
BASE = "http://127.0.0.1:8000/v1"
MAX_TOKENS = 1024
BUDGETS = {"A": 3, "B": 2, "C": 1, "D": 2}
FORBIDDEN = ("parallel_tool_calls", "tool_choice", "n", "stream_options", "functions")

TASK_A = (
    "This is a test with fictional data. Use one tool call per turn. First call "
    "lookup_record for rec-007. After you see its result, call lookup_record for rec-012. "
    "Then answer in one sentence: the site of each record, and whether they are the same."
)
TASK_B = (
    "This is a test with fictional data. Call compare_records once with first_id rec-003 "
    "and second_id rec-004, then answer in one sentence with the difference value."
)
TASK_C = (
    "Fictional findings restated by the application: record rec-007 is at site delta with "
    "value 57; record rec-012 is at site alpha with value 40. Return them as JSON."
)
SCHEMA_C = {
    "title": "record_findings",
    "type": "object",
    "properties": {
        "records": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "site": {"type": "string"},
                    "value": {"type": "integer"},
                },
                "required": ["id", "site", "value"],
                "additionalProperties": False,
            },
        },
        "same_site": {"type": "boolean"},
    },
    "required": ["records", "same_site"],
    "additionalProperties": False,
}
EXPECTED_C = {("rec-007", "delta", 57), ("rec-012", "alpha", 40)}


def emit(**record):
    print(json.dumps(record, sort_keys=True), flush=True)


class LocalRefusal(Exception):
    """A request refused by this client before dispatch (budget or request shape)."""


class GuardedTransport(httpx.AsyncBaseTransport):
    """Counts, checks and records every request; refuses before dispatch on any breach."""

    def __init__(self, inner, stage, alias, budget):
        self.inner, self.stage, self.alias, self.budget = inner, stage, alias, budget
        self.sent, self.refusal, self.records = 0, None, []

    def check(self, body):
        if self.sent >= self.budget:
            return "request budget reached"
        if body.get("model") != self.alias:
            return "unexpected alias"
        bounds = [body[k] for k in ("max_tokens", "max_completion_tokens") if k in body]
        if body.get("stream") or len(bounds) != 1 or type(bounds[0]) is not int:
            return "streaming or output bound"
        if not 1 <= bounds[0] <= MAX_TOKENS:
            return "streaming or output bound"
        if any(key in body for key in FORBIDDEN):
            return "forbidden parameter"
        fmt = body.get("response_format")
        history = any(m.get("role") == "tool" or m.get("tool_calls") for m in body["messages"])
        if self.stage == "C":
            schema = (fmt or {}).get("json_schema") or {}
            if (fmt or {}).get("type") != "json_schema" or schema.get("strict") is not True:
                return "stage C needs a strict json_schema"
            if body.get("tools") or history:
                return "stage C must send no tools and no tool history"
        elif fmt is not None:
            return "JSON output is only allowed in stage C"
        return None

    async def handle_async_request(self, request):
        try:
            body = json.loads(request.content or b"{}")
        except ValueError:
            body = {}
        reason = self.check(body) if isinstance(body, dict) and "messages" in body else "shape"
        if reason:
            self.refusal = self.refusal or reason
            raise LocalRefusal(reason)
        self.sent += 1
        started = time.monotonic()
        try:
            response = await self.inner.handle_async_request(request)
            content = await response.aread()
        except Exception as exc:  # counted: a failed send may still have reached the gateway
            record = {
                "stage": self.stage,
                "request": self.sent,
                "status": None,
                "error_code": type(exc).__name__,
                "result": "STOP: transport error",
            }
            self.records.append(record)
            emit(**record)
            raise
        record = {
            "stage": self.stage,
            "request": self.sent,
            "status": response.status_code,
            "latency_ms": round((time.monotonic() - started) * 1000),
        }
        try:
            data = json.loads(content)
        except ValueError:
            data = {}
        if response.status_code == 200 and isinstance(data, dict) and data.get("choices"):
            choice = data["choices"][0]
            usage = data.get("usage") or {}
            ints = [usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
            valid = all(type(v) is int and v >= 0 for v in ints) and ints[2] > 0
            record.update(
                model=data.get("model"),
                finish_reason=choice.get("finish_reason"),
                tool_calls=len((choice.get("message") or {}).get("tool_calls") or []),
                usage=dict(zip(("prompt_tokens", "completion_tokens", "total_tokens"), ints))
                if valid
                else None,
                result="PASS"
                if valid and data.get("model") == self.alias
                else "STOP: invalid usage or unexpected model",
            )
        else:
            error = data.get("error") if isinstance(data, dict) else None
            record.update(
                error_code=error.get("code") if isinstance(error, dict) else None,
                result="STOP: error response",
            )
        self.records.append(record)
        emit(**record)
        return httpx.Response(
            response.status_code, headers=response.headers, content=content, request=request
        )


def chat_model(http, key, alias, base):
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=alias,
        api_key=key,
        base_url=base,
        http_async_client=http,
        max_retries=0,
        max_tokens=MAX_TOKENS,
        timeout=120,
    )


def lc_tools(toolbox):
    from agent_harness.tools import ToolError
    from langchain_core.tools import StructuredTool

    def bind(name):
        def run(**kwargs):
            try:
                return toolbox.execute(name, json.dumps(kwargs, separators=(",", ":")))
            except ToolError as error:
                return json.dumps({"error": error.code})

        return run

    return [
        StructuredTool.from_function(
            func=bind(d["function"]["name"]),
            name=d["function"]["name"],
            description=d["function"]["description"],
            args_schema=d["function"]["parameters"],
        )
        for d in toolbox.definitions()
    ]


async def stage_a(http, key, alias, base):
    from agent_harness.tools import Toolbox
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, tools_condition

    toolbox = Toolbox(["lookup_record"], max_result_bytes=512)
    model = chat_model(http, key, alias, base).bind_tools(toolbox.definitions())

    async def call_model(state):
        return {"messages": [await model.ainvoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(lc_tools(toolbox)))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    state = await graph.compile().ainvoke(
        {"messages": [("user", TASK_A)]}, {"recursion_limit": 2 * BUDGETS["A"] + 2}
    )
    final = state["messages"][-1]
    text = (final.content or "").lower() if isinstance(final.content, str) else ""
    ok = (
        toolbox.executed == ["lookup_record", "lookup_record"]
        and not final.tool_calls
        and "delta" in text
        and "alpha" in text
    )
    return ok, {"tool_calls": len(toolbox.executed), "final_answer_present": bool(text)}


async def stage_b(http, key, alias, base):
    from agent_harness.tools import Toolbox, ToolError
    from langchain_core.messages import HumanMessage, ToolMessage

    toolbox = Toolbox(["compare_records"], max_result_bytes=512)
    bound = chat_model(http, key, alias, base).bind_tools(toolbox.definitions())
    messages = [HumanMessage(content=TASK_B)]
    for _ in range(BUDGETS["B"]):
        reply = await bound.ainvoke(messages)
        messages.append(reply)
        if not reply.tool_calls:
            break
        for call in reply.tool_calls:
            try:
                content = toolbox.execute(call["name"], json.dumps(call["args"]))
            except ToolError as error:
                content = json.dumps({"error": error.code})
            messages.append(ToolMessage(content=content, tool_call_id=call["id"]))
    final = messages[-1]
    text = final.content if isinstance(getattr(final, "content", None), str) else ""
    ok = (
        toolbox.executed == ["compare_records"]
        and not getattr(final, "tool_calls", None)
        and "37" in text
    )
    return ok, {"tool_calls": len(toolbox.executed), "final_answer_present": bool(text.strip())}


async def stage_c(http, key, alias, base):
    structured = chat_model(http, key, alias, base).with_structured_output(
        SCHEMA_C, method="json_schema", strict=True
    )
    answer = await structured.ainvoke([("user", TASK_C)])
    records = answer.get("records") if isinstance(answer, dict) else None
    got = {
        (r.get("id"), r.get("site"), r.get("value")) for r in records or [] if isinstance(r, dict)
    }
    ok = (
        isinstance(answer, dict)
        and set(answer) == {"records", "same_site"}
        and got == EXPECTED_C
        and answer["same_site"] is False
    )
    return ok, {"schema_keys": sorted(answer) if isinstance(answer, dict) else None}


async def stage_d(http, key, alias, base):
    import openai
    import triage_worker as worker

    client = openai.AsyncOpenAI(
        api_key=key, base_url=base, http_client=http, max_retries=0, timeout=120
    )
    outcome = await worker.run_task(
        client, worker.SAMPLE_TASKS[0], alias, accepted=(alias,), max_requests=BUDGETS["D"]
    )
    ok = (
        outcome["status"] == "final"
        and outcome["requests"] == 2
        and outcome.get("pinned") == alias
        and outcome["tool_calls"] == 1
    )
    return ok, {"worker_status": outcome["status"], "tool_calls": outcome["tool_calls"]}


STAGES = {"A": stage_a, "B": stage_b, "C": stage_c, "D": stage_d}


async def run(stage, *, key, alias=ALIAS, base=BASE, inner=None):
    transport = GuardedTransport(inner or httpx.AsyncHTTPTransport(), stage, alias, BUDGETS[stage])
    ok, facts, error = False, {}, None
    async with httpx.AsyncClient(transport=transport, timeout=120) as http:
        try:
            ok, facts = await STAGES[stage](http, key, alias, base)
        except Exception as exc:  # any framework, HTTP or local refusal stops the stage
            error = type(exc).__name__
    passed = (
        ok
        and error is None
        and transport.refusal is None
        and transport.sent == BUDGETS[stage]
        and all(r.get("result") == "PASS" for r in transport.records)
    )
    emit(
        stage_result="PASS" if passed else "STOP",
        stage=stage,
        requests_dispatched=transport.sent,
        budget=BUDGETS[stage],
        local_refusal=transport.refusal,
        error_type=error,
        **facts,
    )
    return 0 if passed else 1


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or argv[0] not in STAGES:
        sys.exit("usage: h05_2_client.py {A|B|C|D}")
    return asyncio.run(run(argv[0], key=os.environ["H05_GATEWAY_KEY"]))


if __name__ == "__main__":
    sys.exit(main())
