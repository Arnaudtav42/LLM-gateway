"""H01 agent-loop scenarios S01-S14 through the real gateway (offline, synthetic).

Each scenario drives a real client (OpenAI SDK or plain HTTP) through the real gateway
application and real provider adapters; only the provider is a scripted fake transport.
Usage values are synthetic and say nothing about real provider token counts.
"""

import asyncio
import json
import logging

import pytest
from agent_harness import gateway as gw
from agent_harness.runner import Budgets, HTTPDriver, OpenAIDriver, run_agent
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn, final, loop_script, tool_turn

PROVIDERS = ("groq", "gemini", "openrouter")


def wire(provider):
    return "gemini" if provider == "gemini" else "openai"


def build(registry_data, settings, provider, script, capabilities=gw.AGENT_CAPABILITIES, **kw):
    stream = kw.pop("stream", False)
    gw.configure(registry_data, provider, capabilities, **kw)
    upstream = ScriptedModel(script, wire=wire(provider), stream=stream)
    return gw.build(registry_data, settings, upstream, provider=provider, stream=stream)


def assert_tool_history_forwarded(gateway, provider):
    """Every upstream turn carries the earlier calls and their results, in order."""
    for index, body in enumerate(gateway.upstream.bodies[1:], start=1):
        if provider == "gemini":
            contents = body["contents"]
            responses = [
                part["functionResponse"]["id"]
                for item in contents
                for part in item["parts"]
                if "functionResponse" in part
            ]
            assert responses == [f"native-{n}-0" for n in range(1, index + 1)]
        else:
            results = [m["tool_call_id"] for m in body["messages"] if m["role"] == "tool"]
            assert results == [f"call_{n:02d}_0" for n in range(1, index + 1)]


# -- S01-S04: 2, 5, 10 and 20 model requests per task -----------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize("turns", [2, 5, 10, 20])
async def test_s01_s04_sequential_tool_loop(registry_data, verified_settings, provider, turns):
    gateway = build(registry_data, verified_settings, provider, loop_script(turns))
    toolbox = Toolbox()
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Inspect the fictional records.",
            toolbox=toolbox,
            budgets=Budgets(max_turns=turns, max_requests=turns),
        )
    assert run.status == "final", run.status
    assert run.turns == turns and len(gateway.upstream.bodies) == turns
    assert toolbox.executed == ["lookup_record"] * (turns - 1)
    assert set(run.models) == {gw.ALIASES[provider]}
    assert gateway.states() == {"COMMITTED": turns}
    assert_tool_history_forwarded(gateway, provider)
    if provider == "gemini":
        # Signed native parts go back to the provider unchanged and never to the client.
        last = gateway.upstream.bodies[-1]["contents"]
        signed = [p for item in last for p in item["parts"] if "thoughtSignature" in p]
        assert [p["thoughtSignature"] for p in signed] == [
            f"synthetic-signature-{n}" for n in range(1, turns)
        ]
        assert "synthetic-signature" not in json.dumps(run.messages, default=str)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s02_direct_http_client_five_turns(registry_data, verified_settings, provider):
    gateway = build(registry_data, verified_settings, provider, loop_script(5))
    async with gateway.http() as http:
        run = await run_agent(
            gateway,
            HTTPDriver(http, gw.GATEWAY_KEY),
            model=gw.ALIASES[provider],
            task="Inspect the fictional records.",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=5, max_requests=5),
        )
    assert run.status == "final" and gateway.states() == {"COMMITTED": 5}


# -- S05: several different tools in sequence --------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s05_multiple_sequential_tools(registry_data, verified_settings, provider):
    script = [
        tool_turn(("lookup_record", '{"record_id":"rec-001"}')),
        tool_turn(("search_events", '{"query":"rec-002"}')),
        tool_turn(("compare_records", '{"first_id":"rec-001","second_id":"rec-002"}')),
        tool_turn(("calculate_summary", '{"record_ids":["rec-001","rec-002","rec-003"]}')),
        final("Summary complete."),
    ]
    gateway = build(registry_data, verified_settings, provider, script)
    toolbox = Toolbox()
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Compare two records.",
            toolbox=toolbox,
            budgets=Budgets(max_turns=5, max_requests=5),
            tool_choice="auto",
        )
    assert run.status == "final" and run.final == "Summary complete."
    assert toolbox.executed == [
        "lookup_record",
        "search_events",
        "compare_records",
        "calculate_summary",
    ]
    assert gateway.states() == {"COMMITTED": 5}
    if provider != "gemini":
        assert all(body["tool_choice"] == "auto" for body in gateway.upstream.bodies)
        assert all(len(body["tools"]) == 4 for body in gateway.upstream.bodies)


# -- S06: several calls in one response; results returned out of order ------------------
TWO_CALLS = tool_turn(
    ("lookup_record", '{"record_id":"rec-004"}'),
    ("compare_records", '{"first_id":"rec-004","second_id":"rec-005"}'),
)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s06_parallel_calls_answered_out_of_order(registry_data, verified_settings, provider):
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        [TWO_CALLS, final("Both done.")],
        ("tool_calling", "tool_history", "multiple_tool_calls"),
    )
    toolbox = Toolbox()
    async with gateway.openai() as client:
        tools = toolbox.definitions()
        alias = gw.ALIASES[provider]
        messages = [{"role": "user", "content": "Check record 4."}]
        first = await client.chat.completions.create(
            model=alias, messages=messages, tools=tools, max_tokens=64
        )
        message = first.choices[0].message
        assert [c.function.name for c in message.tool_calls] == [
            "lookup_record",
            "compare_records",
        ]
        messages.append(message)
        for call in reversed(message.tool_calls):  # out of order on purpose
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": toolbox.execute(call.function.name, call.function.arguments),
                }
            )
        second = await client.chat.completions.create(
            model=alias, messages=messages, tools=tools, max_tokens=64
        )
    assert second.choices[0].message.content == "Both done."
    assert gateway.states() == {"COMMITTED": 2}
    if provider == "gemini":
        # Native responses are reassembled in the provider's original call order.
        parts = gateway.upstream.bodies[1]["contents"][-1]["parts"]
        assert [p["functionResponse"]["id"] for p in parts] == ["native-1-0", "native-1-1"]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s06_two_calls_without_multiple_capability_fail_closed(
    registry_data, verified_settings, provider
):
    """A response with two calls for a model not asserting ``multiple_tool_calls``.

    Refused after dispatch. On the OpenAI-compatible paths the usage is valid, so the
    post-check charges it (COMMITTED); the Gemini native adapter refuses while parsing
    (UNKNOWN, fully charged)."""
    gateway = build(registry_data, verified_settings, provider, [TWO_CALLS])
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": gw.ALIASES[provider],
                "messages": [{"role": "user", "content": "Check record 4."}],
                "tools": Toolbox().definitions(),
                "max_tokens": 64,
            },
        )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_response"
    assert len(gateway.upstream.bodies) == 1
    expected = "UNKNOWN" if provider == "gemini" else "COMMITTED"
    assert gateway.states() == {expected: 1}


# -- S07: structured final answers -------------------------------------------------------
FLAT_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "record_summary",
        "schema": {
            "type": "object",
            "properties": {"count": {"type": "integer"}, "site": {"type": "string"}},
            "required": ["count", "site"],
            "additionalProperties": False,
        },
        "strict": True,
    },
}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
@pytest.mark.parametrize("fmt", [{"type": "json_object"}, FLAT_SCHEMA])
async def test_s07_structured_answer_from_tool_results_in_a_fresh_request(
    registry_data, verified_settings, provider, fmt
):
    """Supported pattern: run the tool loop, then ask for JSON without tool history."""
    script = [
        tool_turn(("lookup_record", '{"record_id":"rec-002"}')),
        final("Record 2 is at gamma."),
    ]
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        script + [final('{"count":1,"site":"gamma"}')],
        ("tool_calling", "tool_history", "json_output", "json_schema_output"),
    )
    toolbox = Toolbox()
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Find record 2.",
            toolbox=toolbox,
            budgets=Budgets(max_turns=2, max_requests=2),
        )
        assert run.status == "final"
        # The structured request restates the findings as plain text (no tool history).
        gateway.upstream.turns = [final('{"count":1,"site":"gamma"}')]
        answer = await client.chat.completions.create(
            model=gw.ALIASES[provider],
            messages=[
                {"role": "system", "content": "Answer with JSON only."},
                {"role": "user", "content": f"Findings: {run.final}"},
            ],
            response_format=fmt,
            max_tokens=64,
        )
    assert json.loads(answer.choices[0].message.content) == {"count": 1, "site": "gamma"}
    last = gateway.upstream.bodies[-1]
    assert last["response_format"] == fmt and "tools" not in last
    assert gateway.states() == {"COMMITTED": 3}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
@pytest.mark.parametrize("authorized", [True, False])
async def test_s07_structured_answer_after_tool_history(
    registry_data, verified_settings, provider, authorized
):
    """H02 (H01 N1): ``response_format`` after a completed tool history, no tools declared.

    Accepted only for a target asserting ``json_after_tool_history``; otherwise refused
    before dispatch (``unsupported_capability``), and the tool loop stays COMMITTED.
    """
    script = [tool_turn(("lookup_record", '{"record_id":"rec-002"}')), final('{"site":"gamma"}')]
    caps = ("tool_calling", "tool_history", "json_output", "json_schema_output")
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        script,
        caps + (("json_after_tool_history",) if authorized else ()),
    )
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Find record 2.",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=2, max_requests=2),
            response_format={"type": "json_object"},
        )
    if not authorized:
        assert run.status == "gateway:400:unsupported_capability"
        assert len(gateway.upstream.bodies) == 1 and gateway.states() == {"COMMITTED": 1}
        return
    assert run.status == "final" and json.loads(run.final) == {"site": "gamma"}
    last = gateway.upstream.bodies[-1]
    assert last["response_format"] == {"type": "json_object"} and "tools" not in last
    assert [m["role"] for m in last["messages"]] == ["user", "assistant", "tool"]
    assert gateway.states() == {"COMMITTED": 2}


@pytest.mark.asyncio
async def test_s07_json_with_declared_tools_is_still_refused(registry_data, verified_settings):
    """H02 negative: JSON output and tool declarations in one request stay refused (400)."""
    caps = ("tool_calling", "tool_history", "json_output", "json_after_tool_history")
    gateway = build(registry_data, verified_settings, "groq", [final("{}")], caps)
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "g-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": Toolbox().definitions(),
                "response_format": {"type": "json_object"},
                "max_tokens": 64,
            },
        )
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


@pytest.mark.asyncio
async def test_s07_groq_json_schema_transport_body_is_exact(registry_data, verified_settings):
    """H00 F10: the Groq (LiteLLM) outbound body for ``json_schema``; mocked transport only."""
    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        [final('{"count":2,"site":"beta"}')],
        ("json_schema_output",),
    )
    async with gateway.openai() as client:
        response = await client.chat.completions.create(
            model="g-one",
            messages=[{"role": "user", "content": "Summarize."}],
            response_format=FLAT_SCHEMA,
            max_tokens=64,
        )
    assert json.loads(response.choices[0].message.content) == {"count": 2, "site": "beta"}
    body = gateway.upstream.bodies[0]
    assert gateway.upstream.urls == ["https://api.groq.com/openai/v1/chat/completions"]
    assert body["model"] == "openai/gpt-oss-20b"
    assert body["response_format"] == FLAT_SCHEMA
    assert body["include_reasoning"] is False
    assert set(body) == {
        "model",
        "messages",
        "max_tokens",
        "stream",
        "response_format",
        "include_reasoning",
    }
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_s07_invalid_structured_answer_is_refused_after_accounting(
    registry_data, verified_settings, provider
):
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        [final('{"count":"one"}')],
        ("json_schema_output",),
    )
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": gw.ALIASES[provider],
                "messages": [{"role": "user", "content": "Summarize."}],
                "response_format": FLAT_SCHEMA,
                "max_tokens": 64,
            },
        )
    assert response.status_code == 502
    assert len(gateway.upstream.bodies) == 1  # no repair call
    assert gateway.states() == {"COMMITTED": 1}


# -- S08: streaming tool-call reconstruction and a complete streaming agent loop ---------
STREAM_CAPS = ("tool_calling", "tool_history", "streaming", "tool_call_streaming")


async def stream_turn(client, alias, messages, tools):
    stream = await client.chat.completions.create(
        model=alias, messages=messages, tools=tools, max_tokens=64, stream=True
    )
    calls, text, finish, done = {}, "", None, False
    async for chunk in stream:
        for choice in chunk.choices:
            text += choice.delta.content or ""
            finish = choice.finish_reason or finish
            for delta in choice.delta.tool_calls or []:
                slot = calls.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
                slot["id"] += delta.id or ""
                if delta.function:
                    slot["name"] += delta.function.name or ""
                    slot["arguments"] += delta.function.arguments or ""
    done = True
    return [calls[i] for i in sorted(calls)], text, finish, done


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_s08_complete_streaming_agent_loop(registry_data, verified_settings, provider):
    gateway = build(
        registry_data, verified_settings, provider, loop_script(3), STREAM_CAPS, stream=True
    )
    toolbox = Toolbox()
    tools = toolbox.definitions()
    messages = [{"role": "user", "content": "Inspect records."}]
    async with gateway.openai() as client:
        for _ in range(3):
            calls, text, finish, done = await stream_turn(
                client, gw.ALIASES[provider], messages, tools
            )
            assert done
            if not calls:
                break
            assert finish == "tool_calls"
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": c["arguments"]},
                        }
                        for c in calls
                    ],
                }
            )
            for call in calls:
                result = toolbox.execute(call["name"], call["arguments"])
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    assert text == "Synthetic answer after 2 tool rounds." and finish == "stop"
    assert toolbox.executed == ["lookup_record", "lookup_record"]
    assert len(gateway.upstream.bodies) == 3
    assert all(body["stream"] is True for body in gateway.upstream.bodies)
    assert gateway.states() == {"COMMITTED": 3}


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_s08_gemini_tool_streaming_is_refused_before_dispatch(
    registry_data, verified_settings
):
    gateway = build(registry_data, verified_settings, "gemini", loop_script(2), STREAM_CAPS)
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": Toolbox().definitions(),
                "stream": True,
                "max_tokens": 64,
            },
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "unsupported_capability"
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


# -- S09: local quota exhaustion in the middle of a task ---------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s09_quota_exhaustion_stops_the_task_without_fallback(
    registry_data, verified_settings, provider
):
    gateway = build(registry_data, verified_settings, provider, loop_script(5), request_capacity=3)
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Inspect records.",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=5, max_requests=5),
        )
    assert run.status == "gateway:429:local_quota_exhausted"
    assert run.turns == 4 and len(gateway.upstream.bodies) == 3
    assert gateway.states() == {"COMMITTED": 3}  # earlier turns kept; nothing reserved


# -- S10: provider timeout ----------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_s10_provider_timeout_is_unknown_without_retry(
    registry_data, verified_settings, provider
):
    script = [tool_turn(("lookup_record", '{"record_id":"rec-001"}')), Turn(fault="timeout")]
    gateway = build(registry_data, verified_settings, provider, script)
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="Inspect records.",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=3, max_requests=3),
        )
    assert run.status == "gateway:504:provider_timeout"
    assert len(gateway.upstream.bodies) == 2
    assert gateway.states() == {"COMMITTED": 1, "UNKNOWN": 1}
    unknown = [m for m in run.measurements if m.state == "UNKNOWN"]
    assert unknown and unknown[0].synthetic_reported_tokens is None  # full reservation kept


# -- S11: cancellation of an in-flight non-streaming request ------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_s11_cancelled_request_dispatches_once_and_is_never_committed(
    registry_data, verified_settings, provider
):
    gateway = build(registry_data, verified_settings, provider, [Turn(fault="hang")])
    async with gateway.http() as http:
        task = asyncio.create_task(
            http.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
                json={
                    "model": gw.ALIASES[provider],
                    "messages": [{"role": "user", "content": "x"}],
                    "max_tokens": 64,
                },
            )
        )
        await asyncio.wait_for(gateway.upstream.started.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    await asyncio.sleep(0)
    rows = gateway.reservations()
    assert len(gateway.upstream.bodies) == 1
    assert len(rows) == 1 and rows[0][2] == "UNKNOWN"


# -- S12: invalid tool arguments ----------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
@pytest.mark.parametrize("arguments", ["not json", "[1]", '{"record_id": NaN}', ""])
async def test_s12_gateway_refuses_non_object_arguments(
    registry_data, verified_settings, provider, arguments, caplog
):
    raw = [
        {
            "id": "call_x",
            "type": "function",
            "function": {"name": "lookup_record", "arguments": arguments},
        }
    ]
    gateway = build(registry_data, verified_settings, provider, [Turn(raw_calls=raw)])
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model=gw.ALIASES[provider],
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=2, max_requests=2),
        )
    assert run.status == "gateway:502:provider_response"
    assert gateway.states() == {"UNKNOWN": 1}
    events = [json.loads(r.getMessage()) for r in caplog.records]
    assert [e["reason"] for e in events] == ["invalid_tool_call"]
    assert "NaN" not in caplog.text and "not json" not in caplog.text


@pytest.mark.asyncio
async def test_s12_schema_invalid_arguments_reach_the_client_and_are_not_executed(
    registry_data, verified_settings
):
    """Valid JSON objects pass the gateway; the client-side tool validation refuses them."""
    script = [
        tool_turn(
            ("lookup_record", '{"record_id": 5}'), ("compare_records", '{"first_id": "rec-001"}')
        ),
        final("Gave up."),
    ]
    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        script,
        ("tool_calling", "tool_history", "multiple_tool_calls"),
    )
    toolbox = Toolbox()
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="g-one",
            task="x",
            toolbox=toolbox,
            budgets=Budgets(max_turns=2, max_requests=2),
        )
    assert run.status == "final" and toolbox.executed == []
    results = [m["content"] for m in run.messages if isinstance(m, dict) and m["role"] == "tool"]
    assert results == ['{"error": "invalid_arguments"}'] * 2
    assert gateway.states() == {"COMMITTED": 2}


# -- S13: malformed upstream responses ----------------------------------------------------
MALFORMED = {
    "malformed_json": (Turn(fault="malformed_json"), "malformed_json"),
    "stop_with_tool_calls": (
        Turn(calls=(("lookup_record", '{"record_id":"rec-001"}'),), finish="stop"),
        "finish_reason_mismatch",
    ),
    "reasoning_next_to_calls": (
        Turn(
            calls=(("lookup_record", '{"record_id":"rec-001"}'),),
            extra_message_fields={"reasoning": "hidden synthetic reasoning"},
        ),
        "tool_calls_with_provider_metadata",
    ),
    "upstream_404": (Turn(fault="http_404"), "upstream_http_rejection"),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(MALFORMED))
async def test_s13_malformed_upstream_response(registry_data, verified_settings, case, caplog):
    turn, reason = MALFORMED[case]
    gateway = build(registry_data, verified_settings, "openrouter", [turn])
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    async with gateway.http() as http:
        run = await run_agent(
            gateway,
            HTTPDriver(http, gw.GATEWAY_KEY),
            model="o-one",
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=1, max_requests=1),
        )
    assert run.status == "gateway:502:provider_response"
    assert gateway.states() == {"UNKNOWN": 1} and len(gateway.upstream.bodies) == 1
    assert [json.loads(r.getMessage())["reason"] for r in caplog.records] == [reason]
    assert "hidden synthetic reasoning" not in caplog.text


# -- S14: growing conversation context ----------------------------------------------------
@pytest.mark.asyncio
async def test_s14_request_body_limit_is_reached_before_dispatch(registry_data, verified_settings):
    """4 KiB tool results: the default 64 KiB request limit stops the task (413)."""
    gateway = build(registry_data, verified_settings, "groq", loop_script(20))
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="g-one",
            task="x",
            toolbox=Toolbox(padding=3900, max_result_bytes=8192),
            budgets=Budgets(max_turns=20, max_requests=20, max_request_bytes=10**6),
        )
    assert run.status == "gateway:413:request_too_large"
    assert run.turns == 17 and len(gateway.upstream.bodies) == 16
    assert gateway.states() == {"COMMITTED": 16}  # the refused turn reserved nothing


@pytest.mark.asyncio
async def test_s14_context_window_estimate_refuses_before_dispatch(
    registry_data, verified_settings
):
    gateway = build(registry_data, verified_settings, "groq", loop_script(10), context_window=4096)
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="g-one",
            task="x",
            toolbox=Toolbox(padding=400),
            budgets=Budgets(max_turns=10, max_requests=10),
        )
    assert run.status == "gateway:400:unsupported_capability"
    assert len(gateway.upstream.bodies) == run.turns - 1
    assert gateway.states() == {"COMMITTED": run.turns - 1}


@pytest.mark.asyncio
async def test_s14_message_count_limit(registry_data, verified_settings):
    """128 messages at most: a 64-request loop needs 129 at its last request."""
    gateway = build(registry_data, verified_settings, "groq", loop_script(65))
    async with gateway.http() as http:
        run = await run_agent(
            gateway,
            HTTPDriver(http, gw.GATEWAY_KEY),
            model="g-one",
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=65, max_requests=65, timeout_seconds=60),
        )
    assert run.status == "gateway:400:invalid_request"
    assert run.turns == 65 and len(run.messages) == 129
    assert gateway.states() == {"COMMITTED": 64}


# -- Harness budgets terminate explicitly ------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "budgets, toolbox, expected",
    [
        (Budgets(max_turns=3, max_requests=10), Toolbox(), "budget:max_turns"),
        (Budgets(max_turns=10, max_requests=2), Toolbox(), "budget:max_requests"),
        (
            Budgets(max_turns=10, max_requests=10, max_request_bytes=3000),
            Toolbox(),
            "budget:max_request_bytes",
        ),
        (
            Budgets(max_turns=10, max_requests=10),
            Toolbox(max_result_bytes=64),
            "budget:max_tool_result_bytes",
        ),
    ],
)
async def test_harness_budgets_terminate_explicitly(
    registry_data, verified_settings, budgets, toolbox, expected
):
    gateway = build(registry_data, verified_settings, "openrouter", loop_script(10))
    async with gateway.openai() as client:
        run = await run_agent(
            gateway, OpenAIDriver(client), model="o-one", task="x", toolbox=toolbox, budgets=budgets
        )
    assert run.status == expected
    assert len(gateway.upstream.bodies) <= budgets.max_requests


@pytest.mark.asyncio
async def test_harness_tool_call_budget_and_timeout(registry_data, verified_settings):
    many = tool_turn(*[("lookup_record", f'{{"record_id":"rec-{n:03d}"}}') for n in range(1, 6)])
    gateway = build(
        registry_data,
        verified_settings,
        "openrouter",
        [many],
        ("tool_calling", "tool_history", "multiple_tool_calls"),
    )
    toolbox = Toolbox()
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="o-one",
            task="x",
            toolbox=toolbox,
            budgets=Budgets(max_tool_calls_per_turn=4),
        )
    assert run.status == "budget:max_tool_calls_per_turn" and toolbox.executed == []
    hang = build({**registry_data}, verified_settings, "openrouter", [Turn(fault="hang")])
    async with hang.openai() as client:
        run = await run_agent(
            hang,
            OpenAIDriver(client),
            model="o-one",
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(timeout_seconds=0.2),
        )
    assert run.status == "budget:timeout"
