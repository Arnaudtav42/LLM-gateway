"""LangGraph tool loop, then a structured final answer, offline (synthetic only).

Needs the ``examples`` dependency group (LangGraph). Run from the repository root with
every ``ZEROCOST_*`` variable unset:

    .venv-agents/bin/python examples/agents/langgraph_structured.py

The graph runs a bounded tool loop on one physical alias (``recursion_limit`` caps the
steps). The structured answer is then requested on the SAME physical alias with the
completed tool history and no ``tools``: the gateway accepts JSON after tool history only
when the target declares ``json_after_tool_history`` in both capability sets (H02;
Groq/OpenRouter-style targets only, NOT VERIFIED live). Here that capability is asserted
on a synthetic model only. For Gemini, see ``fresh_request_workaround.py``.

Pass ``strict=True``: the gateway accepts only strict JSON schemas, and LangChain sends
``strict: false`` by default, which is refused with 400 ``invalid_request``.
"""

import asyncio
import json

from _offline import Toolbox, offline_gateway, report
from agent_harness.frameworks import chat_model, langchain_tools, langgraph_agent
from agent_harness.upstream import final, loop_script

MODEL = "g-one"
MAX_GRAPH_STEPS = 8  # LangGraph recursion_limit: model and tool nodes together
MAX_RESULT_BYTES = 2048
MAX_TOKENS = 512
CAPS = ("tool_calling", "tool_history", "json_output", "json_schema_output")
SCHEMA = {
    "title": "findings",
    "type": "object",
    "properties": {
        "sites": {"type": "array", "items": {"type": "string"}, "maxItems": 8},
        "summary": {"type": "string", "maxLength": 400},
    },
    "required": ["sites", "summary"],
    "additionalProperties": False,
}
ANSWER = {"sites": ["beta", "gamma"], "summary": "Two synthetic records reviewed."}


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    script = loop_script(3) + [final(json.dumps(ANSWER))]
    async with offline_gateway(
        {"groq": script}, {"groq": CAPS + ("json_after_tool_history",)}
    ) as gateway:
        async with gateway.http() as http:
            model = chat_model(http, MODEL, max_tokens=MAX_TOKENS)
            agent = langgraph_agent(
                model.bind_tools(toolbox.definitions()), langchain_tools(toolbox)
            )
            state = await agent.ainvoke(
                {"messages": [("user", "Review rec-001 and rec-002.")]},
                {"recursion_limit": MAX_GRAPH_STEPS},
            )
            structured = model.with_structured_output(SCHEMA, method="json_schema", strict=True)
            answer = await structured.ainvoke(state["messages"])
        states = gateway.states()
    report(
        "langgraph_structured",
        answer == ANSWER and len(toolbox.executed) == 2 and states == {"COMMITTED": 4},
        tool_calls=len(toolbox.executed),
        answer_keys=sorted(answer),
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
