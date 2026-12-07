"""Structured answer after a Gemini tool loop: the bounded fresh-request workaround.

Run from the repository root with every ``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/fresh_request_workaround.py

The gateway refuses JSON output after tool history on Gemini targets. Instead of
sending the history, the application:

1. runs the bounded tool loop on the Gemini physical alias and ends it explicitly;
2. keeps its OWN findings (the validated tool results it produced), never the provider
   messages, tool-call IDs or thought signatures;
3. sends ONE fresh request, with no tool history and no tools, that restates those
   findings and asks for the schema, to a target that declares ``json_schema_output``.

The fresh request is a new, separately budgeted task, not a migration of the
conversation. Here it goes to a synthetic Groq-style target; it could equally go to the
same Gemini alias.
"""

import asyncio
import json

from _offline import Toolbox, offline_gateway, report, run_tool
from agent_harness.upstream import final, loop_script

TOOL_MODEL, JSON_MODEL = "m-one", "g-one"
MAX_REQUESTS = 5
MAX_TOOL_CALLS = 6
MAX_RESULT_BYTES = 2048
MAX_FINDINGS_BYTES = 4096  # bound on what the fresh request restates
MAX_TOKENS = 512
SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "findings",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"sites": {"type": "array", "items": {"type": "string"}}},
            "required": ["sites"],
            "additionalProperties": False,
        },
    },
}
ANSWER = {"sites": ["beta", "gamma"]}


async def tool_loop(client, toolbox):
    """Bounded native Gemini tool loop; returns the application-owned findings."""
    messages = [{"role": "user", "content": "Look up rec-001 and rec-002."}]
    findings, tool_calls = [], 0
    for _ in range(MAX_REQUESTS):
        reply = await client.chat.completions.create(
            model=TOOL_MODEL, messages=messages, tools=toolbox.definitions(), max_tokens=MAX_TOKENS
        )
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return "final", findings
        for call in message.tool_calls:
            tool_calls += 1
            if tool_calls > MAX_TOOL_CALLS:
                return "budget:max_tool_calls", findings
            result = run_tool(toolbox, call.function.name, call.function.arguments)
            findings.append(json.loads(result))
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    return "budget:max_requests", findings


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    scripts = {"gemini": loop_script(3), "groq": [final(json.dumps(ANSWER))]}
    caps = {"groq": ("json_output", "json_schema_output")}
    async with offline_gateway(scripts, caps) as gateway:
        async with gateway.openai() as client:
            status, findings = await tool_loop(client, toolbox)
            restated = json.dumps(findings, separators=(",", ":"), sort_keys=True)
            if len(restated.encode()) > MAX_FINDINGS_BYTES:
                raise SystemExit("findings too large to restate; stop the task")
            reply = await client.chat.completions.create(
                model=JSON_MODEL,
                messages=[
                    {"role": "system", "content": "Answer only from the findings given."},
                    {"role": "user", "content": f"Findings: {restated}\nList the sites."},
                ],
                response_format=SCHEMA,
                max_tokens=MAX_TOKENS,
            )
            answer = json.loads(reply.choices[0].message.content)
        fresh = gateway.upstream.models["groq"].bodies[0]
        states = gateway.states()
    report(
        "fresh_request_workaround",
        status == "final"
        and answer == ANSWER
        and len(fresh["messages"]) == 2
        and "tools" not in fresh
        and "signature" not in json.dumps(fresh)
        and states == {"COMMITTED": 4},
        tool_loop=status,
        findings=len(findings),
        fresh_messages=len(fresh["messages"]),
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
