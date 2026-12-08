"""H04 trusted-client checks (TEST-ONLY), run in the client container.

The client shares the gateway container's network namespace and reaches it on
127.0.0.1:8000. Every request is bounded (requests, tool calls, result bytes, output
tokens) and every SDK uses ``max_retries=0``. Tools are the fictional allowlisted tools of
``agent_harness.tools``; nothing the model returns is executed.

Usage: ``python client_checks.py production`` (production image: plain HTTP checks only)
or ``python client_checks.py instrumented`` (synthetic upstreams: every client and
scenario), or ``python client_checks.py hang`` / ``after_restart``. The gateway key is
read from ``H04_GATEWAY_KEY``; ``H05_EXPECTED_ALIASES`` names the aliases stage 0
expects (H05.0). One line per check: ``CHECK <name>: PASS|FAIL (...)``.
"""

import asyncio
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_harness.tools import Toolbox, ToolError  # noqa: E402

BASE = "http://127.0.0.1:8000"
KEY = os.environ["H04_GATEWAY_KEY"]
AUTH = {"Authorization": f"Bearer {KEY}"}
MAX_TOKENS = 512
MAX_RESULT_BYTES = 2048
# H05 stage 0 sets the aliases its registry enables (comma-separated); default: rehearsal.
EXPECTED_ALIASES = set(
    os.environ.get("H05_EXPECTED_ALIASES", "agent-groq,agent-gemini,agent-openrouter").split(",")
)
FAILED = []


def check(name, ok, **facts):
    details = ", ".join(f"{k}={v}" for k, v in facts.items())
    print(f"CHECK {name}: {'PASS' if ok else 'FAIL'} ({details})", flush=True)
    if not ok:
        FAILED.append(name)


def http(method, path, headers=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        BASE + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read() or b"null")
    except urllib.error.HTTPError as error:
        try:
            return error.code, json.loads(error.read() or b"null")
        except ValueError:
            return error.code, None


def error_code(body):
    return ((body or {}).get("error") or {}).get("code")


def listening_on_loopback_only():
    """The shared namespace's TCP listeners: the gateway must listen on 127.0.0.1 only."""
    listeners = []
    for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
        local, state = line.split()[1], line.split()[3]
        if state == "0A":  # LISTEN
            address, port = local.split(":")
            octets = [str(int(address[i : i + 2], 16)) for i in (6, 4, 2, 0)]
            listeners.append((".".join(octets), int(port, 16)))
    v6 = [
        line.split()[1]
        for line in Path("/proc/net/tcp6").read_text().splitlines()[1:]
        if line.split()[3] == "0A"
    ]
    return listeners, v6


# -- production image: plain HTTP boundary checks -------------------------------------------
def production_checks():
    listeners, v6 = listening_on_loopback_only()
    # On a user-defined Docker network, Docker's embedded DNS resolver also listens in the
    # namespace on 127.0.0.11 (a random port; not the gateway). The gateway's port must be
    # bound to 127.0.0.1 only, and every listener must be on a loopback address (H05.0).
    gateway = [entry for entry in listeners if entry[1] == 8000]
    others = [entry for entry in listeners if entry[1] != 8000]
    check(
        "bind_loopback_only",
        gateway == [("127.0.0.1", 8000)]
        and all(address == "127.0.0.11" for address, _ in others)
        and not v6,
        listeners=listeners,
        tcp6=len(v6),
    )
    status, _ = http("GET", "/health")
    check("health", status == 200, status=status)
    status, body = http("GET", "/v1/models", AUTH)
    ids = sorted(m["id"] for m in (body or {}).get("data", []))
    check(
        "models_loopback_owner_attested",
        status == 200 and EXPECTED_ALIASES <= set(ids),
        aliases=ids,
    )
    status, body = http("GET", "/v1/models", {**AUTH, "X-Forwarded-For": "127.0.0.1"})
    check("forwarded_header_denied", status == 200 and body["data"] == [], status=status)
    status, _ = http("GET", "/v1/models")
    check("missing_key_refused", status == 401, status=status)
    status, _ = http("GET", "/v1/models", {"Authorization": "Bearer wrong-synthetic-key"})
    check("invalid_key_refused", status == 401, status=status)
    status, _ = http("GET", "/v1/models", {"Authorization": f"Basic {KEY}"})
    check("wrong_scheme_refused", status == 401, status=status)
    body = {"model": "agent-groq", "messages": [{"role": "user", "content": "x"}]}
    status, data = http("POST", "/v1/chat/completions", {"Authorization": "Bearer no"}, body)
    check("completion_without_valid_key_refused", status == 401, status=status)
    over = {**body, "max_tokens": 4096}
    status, data = http("POST", "/v1/chat/completions", AUTH, over)
    check(
        "output_cap_enforced_before_dispatch",
        status == 403 and error_code(data) == "zero_cost_policy",
        status=status,
        code=error_code(data),
    )
    environment = sorted(k for k in os.environ if k.startswith(("ZC_", "ZEROCOST_")))
    check("client_env_has_no_gateway_or_provider_secret", environment == [], names=environment)
    gateway_files = [p for p in ("/app/data", "/app/config") if Path(p).exists()]
    check("client_has_no_ledger_or_registry_mount", gateway_files == [], found=gateway_files)
    pids = sorted(int(p) for p in os.listdir("/proc") if p.isdigit())
    foreign = []
    for pid in pids:
        try:
            # Any gateway or provider variable name (rehearsal ZC_H04_*, live ZC_*_KEY).
            if any(m in Path(f"/proc/{pid}/environ").read_bytes() for m in (b"ZC_", b"ZEROCOST_")):
                foreign.append(pid)
        except OSError:
            pass
    check("client_cannot_read_gateway_process_env", foreign == [], visible_pids=len(pids))


# -- instrumented image: real clients over synthetic upstreams -------------------------------
def toolbox():
    return Toolbox(max_result_bytes=MAX_RESULT_BYTES)


def run_tool(box, name, arguments):
    try:
        return box.execute(name, arguments)
    except ToolError as error:
        return json.dumps({"error": error.code})


async def sdk_loop(client, model, tag, *, max_requests, max_tool_calls, **extra):
    """Bounded OpenAI SDK tool loop. Returns (status, requests, tool_calls, messages)."""
    box = toolbox()
    messages = [{"role": "user", "content": f"[h04:{tag}] Review the synthetic records."}]
    requests = calls = 0
    while requests < max_requests:
        requests += 1
        reply = await client.chat.completions.create(
            model=model,
            messages=messages,
            tools=box.definitions(),
            max_tokens=MAX_TOKENS,
            **extra,
        )
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return "final", requests, calls, messages, reply
        if calls + len(message.tool_calls) > max_tool_calls:
            return "budget:max_tool_calls", requests, calls, messages, reply
        for call in message.tool_calls:
            calls += 1
            content = run_tool(box, call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
    return "budget:max_requests", requests, calls, messages, reply


def strict(name, schema):
    return {"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}}


NESTED_SCHEMA = {
    "type": "object",
    "$defs": {
        "site": {
            "type": "object",
            "properties": {"name": {"type": "string"}, "code": {"type": "string"}},
            "required": ["name", "code"],
            "additionalProperties": False,
        }
    },
    "properties": {
        "site": {"$ref": "#/$defs/site"},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "records": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
    },
    "required": ["site", "note", "records"],
    "additionalProperties": False,
}
SITE_SCHEMA = {
    "type": "object",
    "properties": {"site": {"type": "string"}},
    "required": ["site"],
    "additionalProperties": False,
}
FINDINGS_SCHEMA = {
    "title": "findings",
    "type": "object",
    "properties": {
        "sites": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
        "summary": {"type": "string", "maxLength": 400},
    },
    "required": ["sites", "summary"],
    "additionalProperties": False,
}


async def instrumented_checks():
    import openai

    production_checks()
    async with openai.AsyncOpenAI(api_key=KEY, base_url=BASE + "/v1", max_retries=0) as client:
        # Direct HTTP completion on the live dispatch path.
        status, data = http(
            "POST",
            "/v1/chat/completions",
            AUTH,
            {"model": "agent-groq", "messages": [{"role": "user", "content": "[h04:text] Hi"}]},
        )
        check(
            "direct_http_completion",
            status == 200 and data["choices"][0]["message"]["content"] == "Synthetic text answer.",
            status=status,
        )

        result = await sdk_loop(client, "agent-groq", "loop3", max_requests=4, max_tool_calls=4)
        check("sdk_short_tool_loop_groq", result[:3] == ("final", 3, 2), requests=result[1])

        result = await sdk_loop(client, "agent-groq", "loop20", max_requests=20, max_tool_calls=19)
        check("sdk_20_turn_loop_groq", result[:3] == ("final", 20, 19), requests=result[1])

        result = await sdk_loop(
            client,
            "agent-groq",
            "multi",
            max_requests=3,
            max_tool_calls=4,
            parallel_tool_calls=True,
        )
        check("sdk_multiple_tool_calls", result[:3] == ("final", 2, 2), tool_calls=result[2])

        reply = await client.chat.completions.create(
            model="agent-groq",
            messages=[{"role": "user", "content": "[h04:nested] Describe the site."}],
            response_format=strict("site_report", NESTED_SCHEMA),
            max_tokens=MAX_TOKENS,
        )
        answer = json.loads(reply.choices[0].message.content)
        check(
            "nested_structured_answer",
            answer["site"]["name"] == "gamma" and answer["note"] is None,
            keys=sorted(answer),
        )

        box = toolbox()
        messages = [{"role": "user", "content": "[h04:json_after] Find record 2."}]
        reply = await client.chat.completions.create(
            model="agent-groq", messages=messages, tools=box.definitions(), max_tokens=MAX_TOKENS
        )
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            content = run_tool(box, call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        reply = await client.chat.completions.create(
            model="agent-groq",
            messages=messages,
            response_format=strict("site", SITE_SCHEMA),
            max_tokens=MAX_TOKENS,
        )
        check(
            "structured_answer_after_tool_history",
            json.loads(reply.choices[0].message.content) == {"site": "gamma"},
        )

        result = await sdk_loop(client, "agent-gemini", "gloop5", max_requests=5, max_tool_calls=4)
        check("gemini_native_5_turn_continuation", result[:3] == ("final", 5, 4))

        _, _, _, messages, _ = await sdk_loop(
            client, "agent-gemini", "tamper", max_requests=1, max_tool_calls=1
        )
        tampered = [dict(m) for m in messages]
        tampered[1] = {**tampered[1], "tool_calls": [dict(tampered[1]["tool_calls"][0])]}
        tampered[1]["tool_calls"][0]["function"] = {
            "name": "lookup_record",
            "arguments": '{"record_id":"rec-009"}',
        }
        box = toolbox()
        try:
            await client.chat.completions.create(
                model="agent-gemini",
                messages=tampered,
                tools=box.definitions(),
                max_tokens=MAX_TOKENS,
            )
            code = None
        except openai.BadRequestError as error:
            code = error.body.get("code")
        check("gemini_tampered_history_refused", code == "continuation_unavailable", code=code)

        reply = await client.chat.completions.create(
            model="agent-task",
            messages=[{"role": "user", "content": "[h04:pin] Independent task."}],
            tools=toolbox().definitions(),
            max_tokens=MAX_TOKENS,
        )
        pinned = reply.model
        messages = [
            {"role": "user", "content": "[h04:pin] Independent task."},
            reply.choices[0].message.model_dump(exclude_none=True),
        ]
        for call in reply.choices[0].message.tool_calls:
            content = run_tool(toolbox(), call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        try:
            await client.chat.completions.create(
                model="agent-task", messages=messages, tools=toolbox().definitions()
            )
            virtual_code = None
        except openai.BadRequestError as error:
            virtual_code = error.body.get("code")
        follow = await client.chat.completions.create(
            model=pinned, messages=messages, tools=toolbox().definitions(), max_tokens=MAX_TOKENS
        )
        check(
            "physical_target_pinning",
            pinned in {"agent-groq", "agent-gemini"}
            and virtual_code == "unsupported_capability"
            and follow.model == pinned,
            pinned=pinned,
            virtual_history=virtual_code,
        )

        findings, stopped = [], None
        messages = [{"role": "user", "content": "[h04:quota] Review rec-001 to rec-005."}]
        box = toolbox()
        for _ in range(6):
            try:
                reply = await client.chat.completions.create(
                    model="agent-openrouter",
                    messages=messages,
                    tools=box.definitions(),
                    max_tokens=MAX_TOKENS,
                )
            except openai.RateLimitError as error:
                stopped = error.body.get("code")
                break
            message = reply.choices[0].message
            messages.append(message.model_dump(exclude_none=True))
            for call in message.tool_calls or []:
                content = run_tool(box, call.function.name, call.function.arguments)
                findings.append(content)
                messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
        check(
            "quota_exhaustion_stops_task",
            stopped == "local_quota_exhausted" and len(findings) == 3,
            code=stopped,
            preserved_findings=len(findings),
        )

    await framework_checks()


async def framework_checks():
    import httpx
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_core.tools import StructuredTool
    from langchain_openai import ChatOpenAI
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, tools_condition

    box = toolbox()

    def tools():
        def bind(name):
            def run(**kwargs):
                return run_tool(box, name, json.dumps(kwargs, separators=(",", ":")))

            return run

        return [
            StructuredTool.from_function(
                func=bind(d["function"]["name"]),
                name=d["function"]["name"],
                description=d["function"]["description"],
                args_schema=d["function"]["parameters"],
            )
            for d in box.definitions()
        ]

    async with httpx.AsyncClient() as http_client:

        def model(alias):
            return ChatOpenAI(
                model=alias,
                api_key=KEY,
                base_url=BASE + "/v1",
                http_async_client=http_client,
                max_retries=0,
                max_tokens=MAX_TOKENS,
            )

        llm = model("agent-groq")
        bound = llm.bind_tools(box.definitions())
        messages = [HumanMessage(content="[h04:lc] Review rec-001 and rec-002.")]
        status = "budget"
        for _ in range(4):
            reply = await bound.ainvoke(messages)
            messages.append(reply)
            if not reply.tool_calls:
                status = "final"
                break
            for call in reply.tool_calls:
                content = run_tool(box, call["name"], json.dumps(call["args"]))
                messages.append(ToolMessage(content=content, tool_call_id=call["id"]))
        structured = llm.with_structured_output(FINDINGS_SCHEMA, method="json_schema", strict=True)
        answer = await structured.ainvoke(messages)
        check(
            "langchain_loop_and_strict_structured_output",
            status == "final" and answer.get("sites") == ["beta", "gamma"],
            keys=sorted(answer),
        )

        gemini = model("agent-gemini").bind_tools(box.definitions())

        async def call_model(state):
            return {"messages": [await gemini.ainvoke(state["messages"])]}

        graph = StateGraph(MessagesState)
        graph.add_node("model", call_model)
        graph.add_node("tools", ToolNode(tools()))
        graph.add_edge(START, "model")
        graph.add_conditional_edges("model", tools_condition)
        graph.add_edge("tools", "model")
        state = await graph.compile().ainvoke(
            {"messages": [("user", "[h04:lg] Review rec-001 and rec-002.")]},
            {"recursion_limit": 8},
        )
        last = state["messages"][-1]
        check(
            "langgraph_gemini_tool_loop",
            last.content == "Synthetic answer after 2 tool rounds." and not last.tool_calls,
            messages=len(state["messages"]),
        )


def hang():
    """Starts one request whose synthetic upstream never answers (killed mid-flight)."""
    body = {"model": "agent-groq", "messages": [{"role": "user", "content": "[h04:hang] x"}]}
    status, data = http("POST", "/v1/chat/completions", AUTH, {**body, "max_tokens": 64})
    print(f"hang request ended: status={status}", flush=True)


def after_restart():
    body = {
        "model": "agent-groq",
        "messages": [{"role": "user", "content": "[h04:after_restart] x"}],
        "max_tokens": 64,
    }
    status, data = http("POST", "/v1/chat/completions", AUTH, body)
    check("request_after_restart", status == 200, status=status)


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "production":
        production_checks()
    elif mode == "instrumented":
        asyncio.run(instrumented_checks())
    elif mode == "hang":
        try:
            hang()
        except Exception as error:  # the gateway is killed mid-request on purpose
            print(f"hang request interrupted: {type(error).__name__}", flush=True)
        sys.exit(0)
    elif mode == "after_restart":
        after_restart()
    print(f"SUMMARY: {'PASS' if not FAILED else 'FAIL ' + ','.join(FAILED)}", flush=True)
    sys.exit(1 if FAILED else 0)
