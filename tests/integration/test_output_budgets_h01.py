"""H01 output budgets: omitted, explicit, over the caps, and budget-exhausting answers.

All behaviour is the unchanged v0.1.0 gateway; the scripted fakes only imitate what a
reasoning model can return when it runs out of output tokens.
"""

import json
import logging

import pytest
from agent_harness import gateway as gw
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn, final

USER = [{"role": "user", "content": "Summarize record rec-001."}]


def build(registry_data, settings, provider, script, caps=gw.AGENT_CAPABILITIES, **kw):
    gw.configure(registry_data, provider, caps, **kw)
    upstream = ScriptedModel(script, wire="gemini" if provider == "gemini" else "openai")
    return gw.build(registry_data, settings, upstream, provider=provider)


async def post(gateway, body):
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json=body,
        )
    return response.status_code, response.json()


def upstream_budget(gateway, provider):
    body = gateway.upstream.bodies[-1]
    if provider == "gemini":
        return body["generationConfig"]["maxOutputTokens"]
    return body["max_tokens"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "gemini", "openrouter"])
@pytest.mark.parametrize("requested, forwarded", [(None, 128), (64, 64), (256, 256)])
async def test_omitted_and_explicit_max_tokens(
    registry_data, verified_settings, provider, requested, forwarded
):
    gateway = build(registry_data, verified_settings, provider, [final("ok")])
    body = {"model": gw.ALIASES[provider], "messages": USER}
    if requested is not None:
        body["max_tokens"] = requested
    status, _ = await post(gateway, body)
    assert status == 200 and upstream_budget(gateway, provider) == forwarded
    reservation = gateway.reservations()[0][0]
    reserved = next(v for k, v in gateway.entries(reservation).items() if k.endswith("-tokens"))
    assert reserved[0] > forwarded  # estimated input plus the whole output budget


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "settings_cap, model_max, requested",
    [(256, 1024, 512), (256, 1024, 1024), (1024, 128, 512)],
)
async def test_budget_above_a_cap_is_denied_before_reservation(
    registry_data, verified_settings, settings_cap, model_max, requested
):
    settings = verified_settings.model_copy(update={"max_output_tokens": settings_cap})
    gateway = build(registry_data, settings, "groq", [final("ok")], maximum_output_tokens=model_max)
    status, data = await post(
        gateway, {"model": "g-one", "messages": USER, "max_tokens": requested}
    )
    assert status == 403 and data["error"]["code"] == "zero_cost_policy"
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


@pytest.mark.asyncio
async def test_agent_budget_needs_both_caps_raised(registry_data, verified_settings):
    """The effective configuration for 1024-token agent turns (no default changes)."""
    settings = verified_settings.model_copy(update={"max_output_tokens": 1024})
    gateway = build(registry_data, settings, "groq", [final("ok")], maximum_output_tokens=1024)
    status, _ = await post(gateway, {"model": "g-one", "messages": USER, "max_tokens": 1024})
    assert status == 200 and upstream_budget(gateway, "groq") == 1024


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
@pytest.mark.parametrize("content", [None, ""])
async def test_reasoning_consumes_the_whole_budget(
    registry_data, verified_settings, provider, content
):
    """A length-truncated answer without visible text is valid and reconciled."""
    turn = Turn(raw_message={"role": "assistant", "content": content}, finish="length")
    gateway = build(registry_data, verified_settings, provider, [turn])
    status, data = await post(
        gateway, {"model": gw.ALIASES[provider], "messages": USER, "max_tokens": 16}
    )
    assert status == 200
    assert data["choices"][0]["finish_reason"] == "length"
    assert not data["choices"][0]["message"]["content"]
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
async def test_gemini_max_tokens_without_text_is_length(registry_data, verified_settings):
    """H02 (H01 N2): native ``MAX_TOKENS`` with no visible text is a valid ``length`` stop.

    Aligned with the OpenAI-compatible path: empty content, valid usage reconciled
    (COMMITTED), nothing fabricated and no continuation stored. The full matrix
    (missing usage, truncated call, malformed shapes) is in ``test_agent_compat_h02.py``.
    """
    gateway = build(
        registry_data, verified_settings, "gemini", [Turn(text="", finish="MAX_TOKENS")]
    )
    status, data = await post(gateway, {"model": "m-one", "messages": USER, "max_tokens": 16})
    assert status == 200 and data["choices"][0]["finish_reason"] == "length"
    assert not data["choices"][0]["message"].get("content")
    assert gateway.states() == {"COMMITTED": 1}
    assert gateway.service.continuations._entries == {}


@pytest.mark.asyncio
async def test_gemini_max_tokens_with_text_is_length(registry_data, verified_settings):
    gateway = build(
        registry_data, verified_settings, "gemini", [Turn(text="Partial", finish="MAX_TOKENS")]
    )
    status, data = await post(gateway, {"model": "m-one", "messages": USER, "max_tokens": 16})
    assert status == 200 and data["choices"][0]["finish_reason"] == "length"
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turn, reason",
    [
        (
            Turn(calls=(("lookup_record", '{"record_id":"rec-001"}'),), finish="length"),
            "finish_reason_mismatch",
        ),
        (
            Turn(
                raw_calls=[
                    {
                        "id": "call_t",
                        "type": "function",
                        "function": {"name": "lookup_record", "arguments": '{"record_id":"rec-0'},
                    }
                ],
                finish="tool_calls",
            ),
            "invalid_tool_call",
        ),
    ],
)
async def test_truncated_tool_call_is_refused(
    registry_data, verified_settings, turn, reason, caplog
):
    gateway = build(registry_data, verified_settings, "openrouter", [turn])
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    status, data = await post(
        gateway,
        {"model": "o-one", "messages": USER, "tools": Toolbox().definitions(), "max_tokens": 16},
    )
    assert status == 502 and data["error"]["code"] == "provider_response"
    assert gateway.states() == {"UNKNOWN": 1}
    assert [json.loads(r.getMessage())["reason"] for r in caplog.records] == [reason]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fmt",
    [
        {"type": "json_object"},
        {
            "type": "json_schema",
            "json_schema": {
                "name": "s",
                "schema": {
                    "type": "object",
                    "properties": {"site": {"type": "string"}},
                    "required": ["site"],
                    "additionalProperties": False,
                },
                "strict": True,
            },
        },
    ],
)
async def test_truncated_structured_answer_is_refused_after_accounting(
    registry_data, verified_settings, fmt, caplog
):
    turn = Turn(text='{"site":"be', finish="length")
    gateway = build(
        registry_data, verified_settings, "groq", [turn], ("json_output", "json_schema_output")
    )
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    status, data = await post(
        gateway, {"model": "g-one", "messages": USER, "response_format": fmt, "max_tokens": 16}
    )
    assert status == 502 and data["error"]["code"] == "provider_response"
    assert gateway.states() == {"COMMITTED": 1}  # usage is known; the answer is unusable
    assert [json.loads(r.getMessage())["reason"] for r in caplog.records] == [
        "post_check_json_output"
    ]
    assert "site" not in caplog.text
