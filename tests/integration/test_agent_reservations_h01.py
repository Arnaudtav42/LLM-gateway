"""H01 reservation measurements for 2-, 5-, 10- and 20-request agent tasks (offline).

Run with ``-s`` to print the tables. "Synthetic usage" is the fake provider's fixed
function of the outbound body size (4 bytes per token plus a constant completion); it is
**not** a real provider token count. The estimator is measured, never changed.
"""

import pytest
from agent_harness import gateway as gw
from agent_harness.runner import Budgets, OpenAIDriver, run_agent
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn, loop_script

TURNS = (2, 5, 10, 20)
MAX_TOKENS = 512
HEADER = (
    "| turn | request bytes | messages | tool decl. bytes | tool result bytes | estimated input "
    "| reserved output | total reserved | synthetic usage | state | remaining tokens | "
    "remaining requests |"
)


def table(provider, turns, run):
    lines = [f"\n{provider}, {turns} requests", HEADER, "|" + " --- |" * 12]
    for m in run.measurements:
        lines.append(
            f"| {m.turn} | {m.request_bytes} | {m.message_count} | {m.tool_declaration_bytes} "
            f"| {m.tool_result_bytes} | {m.estimated_input_tokens} | {m.reserved_output_tokens} "
            f"| {m.total_reserved_tokens} | {m.synthetic_reported_tokens} | {m.state} "
            f"| {m.remaining_tokens} | {m.remaining_requests} |"
        )
    reserved = sum(m.total_reserved_tokens for m in run.measurements)
    used = sum(m.synthetic_reported_tokens or 0 for m in run.measurements)
    lines.append(
        f"totals: reserved {reserved}, synthetic usage {used}, "
        f"peak reservation {max(m.total_reserved_tokens for m in run.measurements)}"
    )
    print("\n".join(lines))


async def measured_run(registry_data, settings, provider, script, turns):
    gw.configure(registry_data, provider, token_capacity=1_000_000)
    wire = "gemini" if provider == "gemini" else "openai"
    gateway = gw.build(registry_data, settings, ScriptedModel(script, wire=wire), provider=provider)
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Inspect the fictional records and summarize them.",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=turns, max_requests=turns, max_tokens=MAX_TOKENS),
        )
    return gateway, run


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "gemini", "openrouter"])
@pytest.mark.parametrize("turns", TURNS)
async def test_reservation_measurements(registry_data, verified_settings, provider, turns):
    settings = verified_settings.model_copy(update={"max_output_tokens": MAX_TOKENS})
    gateway, run = await measured_run(registry_data, settings, provider, loop_script(turns), turns)
    table(provider, turns, run)
    assert run.status == "final" and len(run.measurements) == turns
    assert gateway.states() == {"COMMITTED": turns}
    previous = None
    for m in run.measurements:
        assert m.state == "COMMITTED" and m.reserved_output_tokens == MAX_TOKENS
        if provider == "gemini":
            # The native body (signed parts included) is estimated, not the OpenAI shape.
            assert m.total_reserved_tokens >= m.estimated_input_tokens + MAX_TOKENS
        else:
            assert m.total_reserved_tokens == m.estimated_input_tokens + MAX_TOKENS
        # Reconciled usage is exactly the synthetic provider report, never the estimate.
        assert m.synthetic_reported_tokens < m.total_reserved_tokens
        if previous is not None:
            assert previous.remaining_tokens - m.remaining_tokens == m.synthetic_reported_tokens
            assert previous.remaining_requests - m.remaining_requests == 1
        previous = m
    # The estimate grows with the conversation; the reservation is conservative.
    estimates = [m.estimated_input_tokens for m in run.measurements]
    assert estimates == sorted(estimates)


@pytest.mark.asyncio
async def test_unknown_keeps_the_full_reservation_charged(registry_data, verified_settings):
    settings = verified_settings.model_copy(update={"max_output_tokens": MAX_TOKENS})
    script = loop_script(5)[:4] + [Turn(fault="timeout")]
    gateway, run = await measured_run(registry_data, settings, "groq", script, 5)
    table("groq (timeout at request 5)", 5, run)
    assert run.status == "gateway:504:provider_timeout"
    last, before = run.measurements[-1], run.measurements[-2]
    assert last.state == "UNKNOWN" and last.synthetic_reported_tokens is None
    # Nothing is released: the whole estimate plus output budget stays charged.
    assert before.remaining_tokens - last.remaining_tokens == last.total_reserved_tokens
    assert gateway.states() == {"COMMITTED": 4, "UNKNOWN": 1}


def test_estimator_is_one_token_per_byte_plus_the_margin(verified_settings):
    """The documented formula, measured on a 20-request body (no change in H01)."""
    from zerocost_gateway.domain.contracts import CompletionRequest
    from zerocost_gateway.quotas.estimator import ApproximateEstimator

    request = CompletionRequest.model_validate(
        {
            "model": "g-one",
            "messages": [{"role": "user", "content": "x" * 1000}],
            "max_tokens": 16,
        }
    )
    estimator = ApproximateEstimator(verified_settings.quota_estimation_margin_percent)
    raw = ApproximateEstimator(0).estimate_input(request)
    assert verified_settings.quota_estimation_margin_percent == 25
    assert estimator.estimate_input(request) == -(-raw * 125 // 100)
    assert raw >= 1000  # at least one token per UTF-8 byte of message content
