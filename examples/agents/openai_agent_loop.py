"""OpenAI SDK agent loop through the gateway, offline (synthetic provider only).

Run from the repository root with every ``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/openai_agent_loop.py

One independent task on one physical alias: bounded tool calls, then a final answer.
The loop enforces its own request, tool-call and tool-result budgets and stops
explicitly when any is reached. The gateway never executes tools; the application runs
only allowlisted synthetic tools with bounded, validated arguments and results.
"""

import asyncio

from _offline import Toolbox, offline_gateway, report, run_tool
from agent_harness.upstream import loop_script

MODEL = "g-one"  # a physical alias: tool history is refused on virtual aliases
MAX_REQUESTS = 6
MAX_TOOL_CALLS = 8
MAX_RESULT_BYTES = 2048
MAX_TOKENS = 512


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    async with offline_gateway({"groq": loop_script(4)}) as gateway:
        async with gateway.openai() as client:
            messages = [{"role": "user", "content": "Summarize records rec-001 to rec-003."}]
            requests = tool_calls = 0
            status = "budget:max_requests"
            while requests < MAX_REQUESTS:
                requests += 1
                reply = await client.chat.completions.create(
                    model=MODEL,
                    messages=messages,
                    tools=toolbox.definitions(),
                    max_tokens=MAX_TOKENS,
                )
                message = reply.choices[0].message
                messages.append(message.model_dump(exclude_none=True))
                if not message.tool_calls:
                    status = "final"
                    break
                if tool_calls + len(message.tool_calls) > MAX_TOOL_CALLS:
                    status = "budget:max_tool_calls"
                    break
                for call in message.tool_calls:
                    tool_calls += 1
                    result = run_tool(toolbox, call.function.name, call.function.arguments)
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
        states = gateway.states()
    report(
        "openai_agent_loop",
        status == "final" and requests == 4 and tool_calls == 3 and states == {"COMMITTED": 4},
        status=status,
        requests=requests,
        tool_calls=tool_calls,
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
