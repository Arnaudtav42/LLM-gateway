"""Explicit handling of local quota exhaustion during a task, offline (synthetic only).

Run from the repository root with every ``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/quota_exhaustion.py

The synthetic Groq-style target allows only 3 requests in its window. The 4th request of
the task is refused before dispatch with 429 ``local_quota_exhausted``. The application:

1. stops the conversation (no retry loop, no switch of provider mid-conversation);
2. keeps its own findings (validated tool results), never provider messages or
   signatures;
3. only if separately authorized, starts a NEW bounded task with a fresh request that
   restates those findings (here on a synthetic OpenRouter-style target).

Nothing resets, raises or bypasses the quota; there is no paid fallback.
"""

import asyncio
import json

import openai
from _offline import Toolbox, offline_gateway, report, run_tool
from agent_harness.upstream import final, loop_script

MODEL, NEW_TASK_MODEL = "g-one", "o-one"
NEW_TASK_AUTHORIZED = True  # an explicit application or operator decision
MAX_REQUESTS = 6
MAX_TOOL_CALLS = 6
MAX_RESULT_BYTES = 2048
MAX_TOKENS = 512


async def main():
    toolbox = Toolbox(max_result_bytes=MAX_RESULT_BYTES)
    scripts = {"groq": loop_script(6), "openrouter": [final("Synthetic summary.")]}
    limits = {"groq": {"request_capacity": 3}}
    async with offline_gateway(scripts, configure=limits) as gateway:
        async with gateway.openai() as client:
            messages = [{"role": "user", "content": "Review rec-001 to rec-005."}]
            findings, status, code = [], "budget:max_requests", None
            for _ in range(MAX_REQUESTS):
                try:
                    reply = await client.chat.completions.create(
                        model=MODEL,
                        messages=messages,
                        tools=toolbox.definitions(),
                        max_tokens=MAX_TOKENS,
                    )
                except openai.RateLimitError as error:
                    status, code = "stopped:quota", (error.body or {}).get("code")
                    break
                message = reply.choices[0].message
                messages.append(message.model_dump(exclude_none=True))
                if not message.tool_calls:
                    status = "final"
                    break
                if len(findings) + len(message.tool_calls) > MAX_TOOL_CALLS:
                    status = "budget:max_tool_calls"
                    break
                for call in message.tool_calls:
                    result = run_tool(toolbox, call.function.name, call.function.arguments)
                    findings.append(json.loads(result))
                    messages.append({"role": "tool", "tool_call_id": call.id, "content": result})
            summary = None
            if status == "stopped:quota" and NEW_TASK_AUTHORIZED:
                restated = json.dumps(findings, separators=(",", ":"), sort_keys=True)
                reply = await client.chat.completions.create(
                    model=NEW_TASK_MODEL,
                    messages=[{"role": "user", "content": f"Summarize: {restated}"}],
                    max_tokens=MAX_TOKENS,
                )
                summary = reply.choices[0].message.content
        states = gateway.states()
    report(
        "quota_exhaustion",
        status == "stopped:quota"
        and code == "local_quota_exhausted"
        and len(findings) == 3
        and summary == "Synthetic summary."
        and states == {"COMMITTED": 4},
        status=status,
        code=code,
        preserved_findings=len(findings),
        new_task=summary is not None,
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
