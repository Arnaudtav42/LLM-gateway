"""The triage worker against the real gateway with synthetic providers (offline only).

Run from the repository root with every ``ZEROCOST_*`` variable unset:

    .venv-local/bin/python examples/agents/triage_worker_offline.py

Scenarios (synthetic data; the gateway, its ledger and its quota checks are real):

1. a normal task: one native tool round, then a final answer, pinned to one alias;
2. size: an unbounded 20 KB extract could never fit the per-minute token budget, the
   bounded extract does;
3. local quota exhaustion: the task stops on 429 without retrying, and the next
   independent task starts on the next allowed alias;
4. an unavailable model: the task stops (ambiguous, stays charged, no retry), and the next
   independent task starts on the next allowed alias.
"""

import asyncio

import triage_worker as worker
from _offline import offline_gateway, report
from agent_harness.upstream import Turn, final, tool_turn

CALL = ("lookup_artifact", '{"artifact_id":"art-001"}')
ANSWER = "art-001 shows 14 failed logins on host-a."
ACCEPTED = ("g-one", "o-one")  # the synthetic registry's Groq- and OpenRouter-style aliases
TASKS = [
    {"id": "task-1", "extract": "Extract from art-001."},
    {"id": "task-2", "extract": "Extract from art-001."},
]


async def scenario(scripts, tasks, configure=None):
    async with offline_gateway(scripts, configure=configure, output_tokens=1024) as gateway:
        async with gateway.openai() as client:
            results = await worker.run_tasks(client, tasks, aliases=ACCEPTED)
        return results, gateway.states()


async def main():
    results, states = await scenario({"groq": [tool_turn(CALL), final(ANSWER)]}, TASKS[:1])
    first = results[0]
    report(
        "triage_normal_task",
        first["status"] == "final"
        and first["requests"] == 2
        and first["pinned"] == "g-one"
        and first["tool_calls"] == 1
        and states == {"COMMITTED": 2},
        status=first["status"],
        requests=first["requests"],
        ledger=states,
    )

    big = [{"role": "user", "content": "x" * 20000}]
    bounded = [{"role": "user", "content": worker.bound_extract("x" * 20000)}]
    report(
        "triage_size_estimate",
        not worker.fits(big, worker.TOOLS) and worker.fits(bounded, worker.TOOLS),
        unbounded=worker.estimate_reservation(big, worker.TOOLS, worker.MAX_TOKENS),
        bounded=worker.estimate_reservation(bounded, worker.TOOLS, worker.MAX_TOKENS),
    )

    results, states = await scenario(
        {"groq": [tool_turn(CALL), final(ANSWER)], "openrouter": [tool_turn(CALL), final(ANSWER)]},
        TASKS,
        configure={"groq": {"request_capacity": 1}},
    )
    report(
        "triage_quota_exhaustion",
        [r["status"] for r in results] == ["quota_exhausted", "final"]
        and results[0]["code"] == "local_quota_exhausted"
        and results[1]["pinned"] == "o-one",
        statuses=[r["status"] for r in results],
        ledger=states,
    )

    results, states = await scenario(
        {"groq": [Turn(fault="http_500")], "openrouter": [tool_turn(CALL), final(ANSWER)]}, TASKS
    )
    report(
        "triage_unavailable_model",
        [r["status"] for r in results] == ["unavailable", "final"]
        and results[0]["requests"] == 1
        and states.get("UNKNOWN") == 1,
        statuses=[r["status"] for r in results],
        ledger=states,
    )


if __name__ == "__main__":
    asyncio.run(main())
