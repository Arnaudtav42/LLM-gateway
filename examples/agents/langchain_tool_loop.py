"""LangChain tool loop through the gateway, offline (synthetic provider only).

Needs the ``examples`` dependency group. Run from the repository root with every
``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/langchain_tool_loop.py

``ChatOpenAI`` with ``bind_tools`` and ``ToolMessage`` on one physical alias, with
``max_retries=0`` (retries are an application decision, never automatic). The loop
stops at ``MAX_REQUESTS``; tool results are capped at ``MAX_RESULT_BYTES``.
"""

import asyncio

from _offline import Toolbox, offline_gateway, report
from agent_harness.frameworks import chat_model, langchain_loop
from agent_harness.upstream import loop_script

MODEL = "m-one"  # the synthetic Gemini physical alias (native tool continuation)
MAX_REQUESTS = 5
MAX_RESULT_BYTES = 2048
MAX_TOKENS = 512


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    async with offline_gateway({"gemini": loop_script(3)}) as gateway:
        async with gateway.http() as http:
            llm = chat_model(http, MODEL, max_tokens=MAX_TOKENS)
            status, messages = await langchain_loop(
                llm, toolbox, "Look up rec-001 and rec-002.", max_turns=MAX_REQUESTS
            )
        states = gateway.states()
    tool_calls = len(toolbox.executed)
    report(
        "langchain_tool_loop",
        status == "final" and tool_calls == 2 and states == {"COMMITTED": 3},
        status=status,
        requests=len(gateway.upstream.models["gemini"].bodies),
        tool_calls=tool_calls,
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
