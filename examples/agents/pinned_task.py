"""Task-level physical target pinning behind a virtual alias, offline (synthetic only).

Run from the repository root with every ``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/pinned_task.py

The gateway refuses tool history on virtual aliases, so a conversation can never move
between providers. The CLIENT therefore:

1. sends the first turn of a task to the virtual alias (the gateway picks an eligible
   physical target, within quota and authorization);
2. reads the physical alias the gateway reports in ``model`` and checks it against the
   aliases this task accepts;
3. sends every later turn of that task to that physical alias only;
4. starts each new, independent task on the virtual alias again.

Pinning is client-side; target selection, quota and authorization are gateway features.
"""

import asyncio

from _offline import Toolbox, gw, offline_gateway, report, run_tool
from agent_harness.upstream import loop_script

VIRTUAL = "auto-agent"
ALLOWED = {"g-one", "o-one"}  # physical aliases this task may be pinned to
TASKS = 2
MAX_REQUESTS = 4
MAX_TOOL_CALLS = 4
MAX_RESULT_BYTES = 2048
MAX_TOKENS = 512


async def run_task(client, toolbox, task):
    messages = [{"role": "user", "content": task}]
    pinned, tool_calls = None, 0
    for _ in range(MAX_REQUESTS):
        reply = await client.chat.completions.create(
            model=pinned or VIRTUAL,
            messages=messages,
            tools=toolbox.definitions(),
            max_tokens=MAX_TOKENS,
        )
        if pinned is None:
            if reply.model not in ALLOWED:
                return "stopped:alias_not_allowed", reply.model
            pinned = reply.model
        elif reply.model != pinned:
            return "stopped:pin_changed", pinned
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return "final", pinned
        for call in message.tool_calls:
            tool_calls += 1
            if tool_calls > MAX_TOOL_CALLS:
                return "budget:max_tool_calls", pinned
            result = run_tool(toolbox, call.function.name, call.function.arguments)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
    return "budget:max_requests", pinned


def virtual_alias(registry):
    gw.add_virtual_alias(registry, VIRTUAL, sorted(ALLOWED))


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    scripts = {"groq": loop_script(3), "openrouter": loop_script(3)}
    async with offline_gateway(scripts, extend=virtual_alias) as gateway:
        async with gateway.openai() as client:
            results = [
                await run_task(client, toolbox, f"Independent task {n}.") for n in range(TASKS)
            ]
        bodies = [b for m in gateway.upstream.models.values() for b in m.bodies]
        states = gateway.states()
    report(
        "pinned_task",
        all(status == "final" and alias in ALLOWED for status, alias in results)
        and len(bodies) == 3 * TASKS
        and states == {"COMMITTED": 3 * TASKS},
        tasks=results,
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
