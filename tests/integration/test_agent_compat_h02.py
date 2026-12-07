"""H02 targeted agent-compatibility regressions (offline, synthetic providers only).

Each section reproduces an H01 limitation, then asserts the authorized new behaviour and
the negative security and accounting cases that must stay unchanged:

- JSON output after a completed tool history (H01 N1);
- bounded nullable ``anyOf`` and local ``$defs`` references in structured output;
- explicit ``parallel_tool_calls``;
- Gemini token-limit stops (H01 N2) and specific Gemini diagnostics (H01 N4);
- operator-bounded Gemini continuation settings.
"""

import copy
import json
import logging
import tracemalloc

import pytest
from agent_harness import gateway as gw
from agent_harness.runner import Budgets, OpenAIDriver, run_agent
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn, final, loop_script, tool_turn
from pydantic import ValidationError

from zerocost_gateway.config.registry import GatewayConfig
from zerocost_gateway.domain.contracts import CompletionRequest, JSONSchemaSpec
from zerocost_gateway.providers.gemini_continuation import (
    MAX_TOTAL_BYTES,
    ContinuationStore,
)
from zerocost_gateway.quotas.estimator import ApproximateEstimator
from zerocost_gateway.settings import Settings

TOOLS = Toolbox().definitions()
JSON_CAPS = ("tool_calling", "tool_history", "json_output", "json_schema_output")
PARALLEL = ("max_tokens", "parallel_tool_calls")
TWO_CALLS = tool_turn(
    ("lookup_record", '{"record_id":"rec-001"}'), ("lookup_record", '{"record_id":"rec-002"}')
)
ONE_CALL = tool_turn(("lookup_record", '{"record_id":"rec-001"}'))


def build(registry_data, settings, provider, script, caps=gw.AGENT_CAPABILITIES, **kw):
    gw.configure(registry_data, provider, caps, **kw)
    wire = "gemini" if provider == "gemini" else "openai"
    return gw.build(registry_data, settings, ScriptedModel(script, wire=wire), provider=provider)


async def post(gateway, body):
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={"max_tokens": 64, **body},
        )
    return response.status_code, response.json()


def events(caplog):
    return [json.loads(r.getMessage()) for r in caplog.records if r.name.endswith("diagnostics")]


HISTORY = [
    {"role": "user", "content": "Find record 2."},
    {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup_record", "arguments": '{"record_id":"rec-002"}'},
            }
        ],
    },
    {"role": "tool", "tool_call_id": "call_1", "content": '{"site":"gamma"}'},
]
# The scripted model answers by the number of assistant turns already in the request:
# HISTORY holds one, so its answer is the second script entry.
AFTER_HISTORY = [final("unused")]
SITE_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"site": {"type": "string"}},
            "required": ["site"],
            "additionalProperties": False,
        },
    },
}


# -- P0: JSON output after a completed tool history ----------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
@pytest.mark.parametrize("response_format", [{"type": "json_object"}, SITE_SCHEMA])
async def test_json_after_completed_tool_history_is_accepted_when_asserted(
    registry_data, verified_settings, provider, response_format
):
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        AFTER_HISTORY + [final('{"site":"gamma"}')],
        JSON_CAPS + ("json_after_tool_history",),
    )
    status, data = await post(
        gateway,
        {"model": gw.ALIASES[provider], "messages": HISTORY, "response_format": response_format},
    )
    assert status == 200, data
    assert json.loads(data["choices"][0]["message"]["content"]) == {"site": "gamma"}
    sent = gateway.upstream.bodies[0]
    assert sent["response_format"]["type"] == response_format["type"]
    assert "tools" not in sent and "tool_choice" not in sent
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, caps, status, code",
    [
        ("capability_missing", JSON_CAPS, 400, "unsupported_capability"),
        (
            "upstream_only",  # asserted upstream but not by the gateway
            JSON_CAPS,
            400,
            "unsupported_capability",
        ),
        (
            "no_json_schema_output",
            ("tool_calling", "tool_history", "json_output", "json_after_tool_history"),
            400,
            "unsupported_capability",
        ),
        (
            "no_tool_history",
            ("tool_calling", "json_output", "json_schema_output", "json_after_tool_history"),
            400,
            "unsupported_capability",
        ),
    ],
)
async def test_json_after_tool_history_fails_closed_without_every_capability(
    registry_data, verified_settings, case, caps, status, code
):
    gw.configure(registry_data, "groq", caps)
    if case == "upstream_only":
        model = registry_data["models"][gw.MODEL_INDEX["groq"]]
        model["upstream_capabilities"]["json_after_tool_history"] = True
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel([final("{}")]), provider="groq"
    )
    result_status, data = await post(
        gateway, {"model": "g-one", "messages": HISTORY, "response_format": SITE_SCHEMA}
    )
    assert (result_status, data["error"]["code"]) == (status, code)
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


@pytest.mark.parametrize(
    "messages, rule",
    [
        (HISTORY[:2], "missing tool result"),  # unresolved call
        (HISTORY[:1] + HISTORY[2:], "unknown or duplicate tool result"),
        (HISTORY + [HISTORY[2]], "unknown or duplicate tool result"),
    ],
)
def test_json_after_history_never_bypasses_history_validation(messages, rule):
    with pytest.raises(ValidationError) as caught:
        CompletionRequest.model_validate(
            {"model": "g-one", "messages": messages, "response_format": SITE_SCHEMA}
        )
    assert rule in str(caught.value)


def test_json_with_declared_tools_or_tool_choice_stays_refused():
    for extra in ({"tools": TOOLS}, {"tools": TOOLS, "tool_choice": "none"}):
        with pytest.raises(ValidationError, match="combined JSON and tool calling"):
            CompletionRequest.model_validate(
                {"model": "g-one", "messages": HISTORY, "response_format": SITE_SCHEMA, **extra}
            )


@pytest.mark.asyncio
async def test_json_after_history_still_refused_on_gemini_and_virtual_aliases(
    registry_data, verified_settings
):
    # Gemini: no JSON output in this gateway; the registry refuses the assertion itself.
    data = copy.deepcopy(registry_data)
    gw.configure(data, "gemini", JSON_CAPS + ("json_after_tool_history",))
    with pytest.raises(ValidationError, match="unsupported gateway capability"):
        GatewayConfig.model_validate(data)
    # Virtual alias: tool histories stay pinned to a physical alias (H01 F01 guard).
    gw.configure(registry_data, "groq", JSON_CAPS + ("json_after_tool_history",))
    gw.add_virtual_alias(registry_data, "auto-agent", ["g-one"])
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel([final("{}")]), provider="groq"
    )
    status, body = await post(
        gateway, {"model": "auto-agent", "messages": HISTORY, "response_format": SITE_SCHEMA}
    )
    assert (status, body["error"]["code"]) == (400, "unsupported_capability")
    assert gateway.upstream.bodies == []


@pytest.mark.asyncio
async def test_json_after_history_invalid_or_tool_call_answers_fail_closed(
    registry_data, verified_settings, caplog
):
    """Invalid JSON: 502 after usage is reconciled (COMMITTED), no repair call. A tool call
    in a request without tools: 502 ``unexpected_tool_calls``, UNKNOWN, never executable."""
    caps = JSON_CAPS + ("json_after_tool_history",)
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(
        registry_data, verified_settings, "openrouter", AFTER_HISTORY + [final('{"site":1}')], caps
    )
    status, _ = await post(
        gateway, {"model": "o-one", "messages": HISTORY, "response_format": SITE_SCHEMA}
    )
    assert status == 502 and gateway.states() == {"COMMITTED": 1}
    assert len(gateway.upstream.bodies) == 1
    gateway = build(
        registry_data, verified_settings, "openrouter", AFTER_HISTORY + [ONE_CALL], caps
    )
    status, _ = await post(
        gateway, {"model": "o-one", "messages": HISTORY, "response_format": SITE_SCHEMA}
    )
    # Same temporary ledger as above: one more reservation, left UNKNOWN.
    assert status == 502 and gateway.states() == {"COMMITTED": 1, "UNKNOWN": 1}
    reasons = [e["reason"] for e in events(caplog)]
    assert reasons == ["post_check_json_output", "unexpected_tool_calls"]


@pytest.mark.asyncio
async def test_agent_loop_with_structured_final_and_quota_exhaustion(
    registry_data, verified_settings
):
    """Tool history + structured output + quota: the structured request is refused before
    dispatch when the request capacity is spent; earlier turns stay COMMITTED."""
    caps = JSON_CAPS + ("json_after_tool_history",)
    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        loop_script(3)[:2] + [final('{"site":"x"}')],
        caps,
        request_capacity=2,
    )
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="g-one",
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=3, max_requests=3),
            response_format={"type": "json_object"},
        )
    assert run.status == "gateway:429:local_quota_exhausted"
    assert gateway.states() == {"COMMITTED": 2} and len(gateway.upstream.bodies) == 2


# -- P0: bounded structured-output schemas --------------------------------------------------
def spec(schema):
    return JSONSchemaSpec.model_validate({"name": "s", "schema": schema})


NESTED = {
    "type": "object",
    "properties": {
        "owner": {"$ref": "#/$defs/Person", "description": "Record owner"},
        "reviewers": {"type": "array", "items": {"$ref": "#/$defs/Person"}, "maxItems": 4},
        "backup": {"anyOf": [{"$ref": "#/$defs/Person"}, {"type": "null"}], "default": None},
    },
    "required": ["owner", "reviewers", "backup"],
    "additionalProperties": False,
    "$defs": {
        "Person": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "maxLength": 64},
                "email": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["name", "email"],
            "additionalProperties": False,
        }
    },
}


def test_local_references_are_inlined_without_dropping_restrictions():
    expanded = spec(NESTED).schema_definition
    text = json.dumps(expanded)
    assert "$ref" not in text and "$defs" not in text
    person = NESTED["$defs"]["Person"]
    assert expanded["properties"]["owner"] == {**person, "description": "Record owner"}
    assert expanded["properties"]["reviewers"]["items"] == person
    assert expanded["properties"]["reviewers"]["maxItems"] == 4
    assert expanded["properties"]["backup"]["anyOf"] == [person, {"type": "null"}]
    assert expanded["additionalProperties"] is False and expanded["required"] == [
        "owner",
        "reviewers",
        "backup",
    ]


def test_schema_without_references_is_unchanged():
    flat = {
        "type": "object",
        "properties": {"site": {"type": "string"}},
        "required": ["site"],
        "additionalProperties": False,
        "$defs": {"Unused": {"type": "string"}},
    }
    assert spec(copy.deepcopy(flat)).schema_definition == flat


def test_inlined_and_referenced_schemas_are_one_request():
    """Estimate and identities see the same schema whether the client inlined it or not."""

    def request(schema):
        return CompletionRequest.model_validate(
            {
                "model": "g-one",
                "messages": [{"role": "user", "content": "x"}],
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {"name": "s", "schema": schema},
                },
            }
        )

    referenced = request(NESTED)
    inlined = request(spec(NESTED).schema_definition)
    assert referenced.model_dump() == inlined.model_dump()
    estimator = ApproximateEstimator(25)
    assert estimator.estimate_input(referenced) == estimator.estimate_input(inlined)


def _deep(levels):
    schema = {"type": "string"}
    for _ in range(levels):
        schema = {"type": "object", "properties": {"x": schema}, "required": ["x"]}
    return schema


def _exponential(levels, fan_out=4):
    """Each definition references the previous one ``fan_out`` times: ``fan_out**levels``
    copies when inlined, from a source schema of about 1 KiB."""
    definitions = {"D0": {"type": "string", "description": "x" * 64}}
    for n in range(1, levels + 1):
        definitions[f"D{n}"] = {
            "type": "object",
            "properties": {f"p{k}": {"$ref": f"#/$defs/D{n - 1}"} for k in range(fan_out)},
        }
    return {
        "type": "object",
        "properties": {"root": {"$ref": f"#/$defs/D{levels}"}},
        "$defs": definitions,
    }


@pytest.mark.parametrize(
    "schema, rule",
    [
        (
            {
                "type": "object",
                "properties": {"n": {"$ref": "#/$defs/N"}},
                "$defs": {"N": {"type": "object", "properties": {"next": {"$ref": "#/$defs/N"}}}},
            },
            "recursive schema unsupported",
        ),
        (
            {
                "type": "object",
                "properties": {"a": {"$ref": "#/$defs/A"}},
                "$defs": {"A": {"$ref": "#/$defs/B"}, "B": {"$ref": "#/$defs/A"}},
            },
            "recursive schema unsupported",
        ),
        ({"type": "object", "properties": {"a": {"$ref": "https://x.invalid/s"}}}, "references"),
        ({"type": "object", "properties": {"a": {"$ref": "#/definitions/A"}}}, "references"),
        (
            {"type": "object", "properties": {"a": {"$ref": "#/$defs/Missing"}}, "$defs": {}},
            "references",
        ),
        (
            {
                "type": "object",
                "properties": {"a": {"$ref": "#/$defs/A/properties/x"}},
                "$defs": {"A": {"type": "object"}},
            },
            "references",
        ),
        (
            {
                "type": "object",
                "properties": {"a": {"$ref": "#/$defs/A", "minLength": 1}},
                "$defs": {"A": {"type": "string"}},
            },
            "unsupported complex schema",
        ),
        (
            {
                "type": "object",
                "properties": {"a": {"$ref": "#/$defs/A"}},
                "$defs": {"A": {"type": "object", "$defs": {"B": {"type": "string"}}}},
            },
            "nested schema definitions",
        ),
        ({"type": "object", "properties": {"a": {"$dynamicRef": "#x"}}}, "references"),
        (
            {
                "type": "object",
                "properties": {"a": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
            },
            "unsupported complex schema",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "a": {"anyOf": [{"type": "string"}, {"type": "null"}, {"type": "integer"}]}
                },
            },
            "unsupported complex schema",
        ),
        (
            {
                "type": "object",
                "properties": {
                    "a": {"anyOf": [{"type": "string"}, {"type": "null"}], "minLength": 2}
                },
            },
            "unsupported complex schema",
        ),
        (
            {
                "type": "object",
                "properties": {"a": {"oneOf": [{"type": "string"}, {"type": "null"}]}},
            },
            "unsupported complex schema",
        ),
        (_exponential(5, fan_out=8), "schema expansion too large"),
        (
            {
                "type": "object",
                "properties": {"r": {"$ref": "#/$defs/D"}},
                "$defs": {"D": _deep(15)},
            },
            "schema too deep",
        ),
    ],
)
def test_unsupported_or_unbounded_schemas_are_refused(schema, rule):
    with pytest.raises(ValidationError) as caught:
        spec(schema)
    assert rule in str(caught.value)


def test_tool_parameter_schemas_still_refuse_references():
    with pytest.raises(ValidationError, match="schema references unsupported"):
        CompletionRequest.model_validate(
            {
                "model": "g-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": [
                    {
                        "type": "function",
                        "function": {
                            "name": "f",
                            "parameters": {
                                "type": "object",
                                "properties": {"a": {"$ref": "#/$defs/A"}},
                                "$defs": {"A": {"type": "string"}},
                            },
                        },
                    }
                ],
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_nested_schema_round_trip_and_response_validation(
    registry_data, verified_settings, provider, caplog
):
    response_format = {"type": "json_schema", "json_schema": {"name": "r", "schema": NESTED}}
    good = {
        "owner": {"name": "a", "email": None},
        "reviewers": [{"name": "b", "email": "b@example.invalid"}],
        "backup": None,
    }
    bad = {**good, "owner": {"name": "a"}}  # nested required field missing
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        [final(json.dumps(good)), final(json.dumps(bad))],
        ("json_schema_output",),
    )
    body = {
        "model": gw.ALIASES[provider],
        "messages": [{"role": "user", "content": "x"}],
        "response_format": response_format,
    }
    status, data = await post(gateway, body)
    assert status == 200 and json.loads(data["choices"][0]["message"]["content"]) == good
    sent = gateway.upstream.bodies[0]["response_format"]["json_schema"]["schema"]
    assert sent == spec(NESTED).schema_definition
    # The scripted model answers by turn index; a fresh conversation reuses index 0.
    gateway.upstream.turns = gateway.upstream.turns[1:]
    status, _ = await post(gateway, body)
    assert status == 502 and gateway.states() == {"COMMITTED": 2}
    assert [e["reason"] for e in events(caplog)] == ["post_check_json_output"]


# -- P1: parallel_tool_calls ----------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_omitted_parallel_tool_calls_keeps_existing_behaviour(
    registry_data, verified_settings, provider
):
    caps = gw.AGENT_CAPABILITIES + ("multiple_tool_calls",)
    gateway = build(registry_data, verified_settings, provider, [TWO_CALLS], caps)
    status, data = await post(
        gateway,
        {
            "model": gw.ALIASES[provider],
            "messages": [{"role": "user", "content": "x"}],
            "tools": TOOLS,
        },
    )
    assert status == 200 and len(data["choices"][0]["message"]["tool_calls"]) == 2
    assert "parallel_tool_calls" not in gateway.upstream.bodies[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_false_is_forwarded_and_enforced(registry_data, verified_settings, provider, caplog):
    """``false`` with a provider that still returns two calls: refused after usage is
    reconciled (COMMITTED), even though the model asserts ``multiple_tool_calls``."""
    caps = gw.AGENT_CAPABILITIES + ("multiple_tool_calls",)
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        [TWO_CALLS],
        caps,
        supported_parameters=PARALLEL,
    )
    body = {
        "model": gw.ALIASES[provider],
        "messages": [{"role": "user", "content": "x"}],
        "tools": TOOLS,
        "parallel_tool_calls": False,
    }
    status, data = await post(gateway, body)
    assert status == 502 and data["error"]["code"] == "provider_response"
    assert gateway.upstream.bodies[0]["parallel_tool_calls"] is False
    assert gateway.states() == {"COMMITTED": 1}
    assert [e["reason"] for e in events(caplog)] == ["post_check_tool_calls"]
    # One call is accepted.
    gateway = build(
        registry_data,
        verified_settings,
        provider,
        [ONE_CALL],
        caps,
        supported_parameters=PARALLEL,
    )
    status, data = await post(gateway, body)
    assert status == 200 and len(data["choices"][0]["message"]["tool_calls"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value, caps, listed",
    [
        (True, gw.AGENT_CAPABILITIES, True),  # true without multiple_tool_calls
        (True, gw.AGENT_CAPABILITIES + ("multiple_tool_calls",), False),  # not listed
        (False, gw.AGENT_CAPABILITIES, False),  # not listed: never silently dropped
    ],
)
async def test_unsupported_parallel_combinations_fail_closed(
    registry_data, verified_settings, value, caps, listed
):
    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        [ONE_CALL],
        caps,
        supported_parameters=PARALLEL if listed else None,
    )
    status, data = await post(
        gateway,
        {
            "model": "g-one",
            "messages": [{"role": "user", "content": "x"}],
            "tools": TOOLS,
            "parallel_tool_calls": value,
        },
    )
    assert (status, data["error"]["code"]) == (400, "unsupported_capability")
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


@pytest.mark.asyncio
async def test_true_with_capability_accepts_two_calls(registry_data, verified_settings):
    caps = gw.AGENT_CAPABILITIES + ("multiple_tool_calls",)
    gateway = build(
        registry_data,
        verified_settings,
        "openrouter",
        [TWO_CALLS],
        caps,
        supported_parameters=PARALLEL,
    )
    status, data = await post(
        gateway,
        {
            "model": "o-one",
            "messages": [{"role": "user", "content": "x"}],
            "tools": TOOLS,
            "parallel_tool_calls": True,
        },
    )
    assert status == 200 and len(data["choices"][0]["message"]["tool_calls"]) == 2
    assert gateway.upstream.bodies[0]["parallel_tool_calls"] is True


@pytest.mark.asyncio
async def test_gemini_false_is_enforced_by_the_gateway_without_a_field(
    registry_data, verified_settings, caplog
):
    """Gemini has no parallel-call field: nothing is sent; two calls are refused (H01 N4:
    specific reason ``unexpected_parallel_tool_calls``; accounting stays UNKNOWN)."""
    caps = gw.AGENT_CAPABILITIES + ("multiple_tool_calls",)
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    body = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "x"}],
        "tools": TOOLS,
        "parallel_tool_calls": False,
    }
    gateway = build(registry_data, verified_settings, "gemini", [TWO_CALLS], caps)
    status, _ = await post(gateway, body)
    assert status == 502 and gateway.states() == {"UNKNOWN": 1}
    assert "parallel" not in json.dumps(gateway.upstream.bodies[0]).lower()
    event = events(caplog)[0]
    assert (event["reason"], event["upstream_status"]) == ("unexpected_parallel_tool_calls", 200)
    gateway = build(registry_data, verified_settings, "gemini", [ONE_CALL], caps)
    status, _ = await post(gateway, body)
    # Same temporary ledger as above: one more reservation, COMMITTED.
    assert status == 200 and gateway.states() == {"UNKNOWN": 1, "COMMITTED": 1}


@pytest.mark.asyncio
async def test_gemini_true_needs_multiple_and_registry_refuses_forwarding(
    registry_data, verified_settings
):
    gateway = build(registry_data, verified_settings, "gemini", [ONE_CALL])
    status, data = await post(
        gateway,
        {
            "model": "m-one",
            "messages": [{"role": "user", "content": "x"}],
            "tools": TOOLS,
            "parallel_tool_calls": True,
        },
    )
    assert (status, data["error"]["code"]) == (400, "unsupported_capability")
    data = copy.deepcopy(registry_data)
    gw.configure(data, "gemini", supported_parameters=PARALLEL)
    with pytest.raises(ValidationError, match="unsupported gateway capability"):
        GatewayConfig.model_validate(data)


@pytest.mark.asyncio
async def test_gemini_disallowed_parallel_calls_have_a_specific_reason(
    registry_data, verified_settings, caplog
):
    """H01 N4: a model without ``multiple_tool_calls`` (no client field at all)."""
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(registry_data, verified_settings, "gemini", [TWO_CALLS])
    status, _ = await post(
        gateway, {"model": "m-one", "messages": [{"role": "user", "content": "x"}], "tools": TOOLS}
    )
    assert status == 502 and gateway.states() == {"UNKNOWN": 1}
    assert events(caplog)[0]["reason"] == "unexpected_parallel_tool_calls"
    assert "rec-00" not in caplog.text


@pytest.mark.asyncio
async def test_streaming_false_refuses_a_second_call(registry_data, verified_settings):
    caps = gw.AGENT_CAPABILITIES + (
        "multiple_tool_calls",
        "streaming",
        "tool_call_streaming",
    )
    gw.configure(registry_data, "groq", caps, supported_parameters=PARALLEL)
    gateway = gw.build(
        registry_data,
        verified_settings,
        ScriptedModel([TWO_CALLS], stream=True),
        provider="groq",
        stream=True,
    )
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "g-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": TOOLS,
                "parallel_tool_calls": False,
                "stream": True,
                "max_tokens": 64,
            },
        )
    assert gateway.upstream.bodies[0]["parallel_tool_calls"] is False
    assert "[DONE]" not in response.text
    assert gateway.states() == {"UNKNOWN": 1}


# -- P1: Gemini token-limit stops (H01 N2) ---------------------------------------------------
def gemini_response(parts=None, finish="MAX_TOKENS", usage=True, content=True):
    candidate = {"finishReason": finish}
    if content:
        candidate["content"] = (
            {"role": "model"}
            if parts is None
            else {
                "role": "model",
                "parts": parts,
            }
        )
    body = {"candidates": [candidate]}
    if usage:
        body["usageMetadata"] = {
            "promptTokenCount": 10,
            "candidatesTokenCount": 0,
            "thoughtsTokenCount": 16,
            "totalTokenCount": 26,
        }
    return body


SIGNED_CALL = {
    "functionCall": {"name": "lookup_record", "args": {"record_id": "rec-001"}},
    "thoughtSignature": "synthetic-signature",
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case, response, status, finish, state, reason",
    [
        ("no_parts", gemini_response(), 200, "length", "COMMITTED", None),
        ("empty_text", gemini_response([{"text": ""}]), 200, "length", "COMMITTED", None),
        (
            "thought_only",
            gemini_response([{"text": "secret thought", "thought": True}]),
            200,
            "length",
            "COMMITTED",
            None,
        ),
        ("no_usage", gemini_response(usage=False), 200, "length", "UNKNOWN", None),
        (
            "truncated_call",
            gemini_response([SIGNED_CALL]),
            502,
            None,
            "UNKNOWN",
            "finish_reason_mismatch",
        ),
        ("stop_no_parts", gemini_response(finish="STOP"), 502, None, "UNKNOWN", "missing_content"),
        (
            "stop_empty_text",
            gemini_response([{"text": ""}], finish="STOP"),
            502,
            None,
            "UNKNOWN",
            "missing_content",
        ),
        (
            "safety",
            gemini_response([{"text": "x"}], finish="SAFETY"),
            502,
            None,
            "UNKNOWN",
            "unsupported_finish_reason",
        ),
        ("no_content", gemini_response(content=False), 502, None, "UNKNOWN", "unspecified"),
        (
            "parts_not_list",
            {
                "candidates": [
                    {"content": {"role": "model", "parts": {}}, "finishReason": "MAX_TOKENS"}
                ]
            },
            502,
            None,
            "UNKNOWN",
            "unspecified",
        ),
    ],
)
async def test_gemini_termination_matrix(
    registry_data, verified_settings, case, response, status, finish, state, reason, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(registry_data, verified_settings, "gemini", [Turn(raw_response=response)])
    result_status, data = await post(
        gateway, {"model": "m-one", "messages": [{"role": "user", "content": "x"}], "tools": TOOLS}
    )
    assert result_status == status
    assert gateway.states() == {state: 1}
    assert gateway.service.continuations._entries == {}
    if status == 200:
        message = data["choices"][0]["message"]
        assert data["choices"][0]["finish_reason"] == finish
        assert not message.get("content") and not message.get("tool_calls")
        if state == "COMMITTED":
            assert data["usage"]["completion_tokens"] == 16
    else:
        assert [e["reason"] for e in events(caplog)] == [reason]
    assert "secret thought" not in caplog.text and "secret thought" not in json.dumps(data)


@pytest.mark.asyncio
async def test_gemini_empty_length_mid_conversation_stores_nothing(
    registry_data, verified_settings
):
    """A tool loop whose second answer is an empty token-limit stop: the first turn's
    continuation stays; nothing new is stored, and the slot is released."""
    script = [ONE_CALL, Turn(raw_response=gemini_response())]
    gateway = build(registry_data, verified_settings, "gemini", script)
    async with gateway.openai() as client:
        run = await run_agent(
            gateway,
            OpenAIDriver(client),
            model="m-one",
            task="x",
            toolbox=Toolbox(),
            budgets=Budgets(max_turns=3, max_requests=3),
        )
    assert run.status == "final" and run.final in (None, "")
    assert len(gateway.service.continuations._entries) == 1
    assert gateway.service.continuations._slots == set()
    assert gateway.states() == {"COMMITTED": 2}


# -- P1: Gemini continuation configuration --------------------------------------------------
def test_continuation_settings_defaults_and_bounds():
    settings = Settings(_env_file=None)
    assert (settings.gemini_continuation_ttl_seconds, settings.gemini_continuation_max_entries) == (
        600,
        128,
    )
    accepted = Settings(
        _env_file=None, gemini_continuation_ttl_seconds=1800, gemini_continuation_max_entries=256
    )
    assert accepted.gemini_continuation_ttl_seconds == 1800
    for field, value in (
        ("gemini_continuation_ttl_seconds", 1801),
        ("gemini_continuation_ttl_seconds", 59),
        ("gemini_continuation_ttl_seconds", 0),
        ("gemini_continuation_ttl_seconds", "forever"),
        ("gemini_continuation_max_entries", 257),
        ("gemini_continuation_max_entries", 0),
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{field: value})


def test_continuation_settings_are_operator_only(monkeypatch):
    """Only the process environment configures them; the request contract has no field."""
    monkeypatch.setenv("ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS", "1200")
    monkeypatch.setenv("ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES", "200")
    settings = Settings(_env_file=None)
    assert (settings.gemini_continuation_ttl_seconds, settings.gemini_continuation_max_entries) == (
        1200,
        200,
    )
    monkeypatch.setenv("ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS", "3600")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
    with pytest.raises(ValidationError):
        CompletionRequest.model_validate(
            {
                "model": "m-one",
                "messages": [{"role": "user", "content": "x"}],
                "gemini_continuation_ttl_seconds": 1800,
            }
        )


@pytest.mark.parametrize(
    "kwargs",
    [
        {"ttl": 1801},
        {"ttl": 0},
        {"ttl": True},
        {"max_entries": 257},
        {"max_entries": 0},
        {"max_bytes": 65537},
        {"max_entries": 256.0},
    ],
)
def test_store_refuses_bounds_beyond_the_approved_limits(kwargs):
    with pytest.raises(ValueError):
        ContinuationStore(**kwargs)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def configured(registry_data, verified_settings, script, ttl, entries):
    settings = verified_settings.model_copy(
        update={
            "gemini_continuation_ttl_seconds": ttl,
            "gemini_continuation_max_entries": entries,
        }
    )
    gateway = build(registry_data, settings, "gemini", script)
    store = gateway.service.continuations
    assert (store.ttl, store.max_entries, store.max_bytes) == (ttl, entries, 65536)
    clock = Clock()
    store.clock = clock
    return gateway, clock


async def first_turn(client, alias="m-one"):
    messages = [{"role": "user", "content": "Look up rec-001."}]
    response = await client.chat.completions.create(
        model=alias, messages=messages, tools=TOOLS, max_tokens=64
    )
    message = response.choices[0].message
    messages.append(message.model_dump(exclude_none=True))
    for call in message.tool_calls:
        messages.append({"role": "tool", "tool_call_id": call.id, "content": '{"ok":true}'})
    return messages


@pytest.mark.asyncio
@pytest.mark.parametrize("ttl, ok, late", [(600, 590, 601), (1800, 1790, 1801)])
async def test_configured_lifetime_with_a_deterministic_clock(
    registry_data, verified_settings, ttl, ok, late
):
    import openai

    gateway, clock = configured(
        registry_data, verified_settings, [ONE_CALL, final("a"), ONE_CALL, final("b")], ttl, 128
    )
    async with gateway.openai() as client:
        messages = await first_turn(client)
        clock.now += ok
        done = await client.chat.completions.create(
            model="m-one", messages=messages, tools=TOOLS, max_tokens=64
        )
        assert done.choices[0].message.content == "a"
        # A second conversation, resumed after the lifetime: refused before dispatch.
        gateway.upstream.turns = gateway.upstream.turns[2:]
        messages = await first_turn(client)
        clock.now += late
        dispatched = len(gateway.upstream.bodies)
        with pytest.raises(openai.BadRequestError) as caught:
            await client.chat.completions.create(
                model="m-one", messages=messages, tools=TOOLS, max_tokens=64
            )
    assert caught.value.body["code"] == "continuation_unavailable"
    assert len(gateway.upstream.bodies) == dispatched


@pytest.mark.asyncio
async def test_capacity_256_interleaved_conversations_and_restart(registry_data, verified_settings):
    """Every assistant turn holds one entry. Two interleaved conversations finish while
    the store fills to 256; then new work is refused (never evicted) until expiry."""
    import openai

    gateway, clock = configured(registry_data, verified_settings, [ONE_CALL, final("a")], 1800, 256)
    async with gateway.openai() as client:
        for _ in range(252):
            await first_turn(client)
        first, second = await first_turn(client), await first_turn(client)  # 254 entries
        for messages in (first, second):  # interleaved resumption: 255, then 256 entries
            answer = await client.chat.completions.create(
                model="m-one", messages=messages, tools=TOOLS, max_tokens=64
            )
            assert answer.choices[0].message.content == "a"
        assert len(gateway.service.continuations._entries) == 256
        dispatched = len(gateway.upstream.bodies)
        with pytest.raises(openai.BadRequestError) as caught:
            await first_turn(client)  # full: refused before dispatch, nothing evicted
        assert caught.value.body["code"] == "continuation_unavailable"
        assert len(gateway.upstream.bodies) == dispatched
        assert len(gateway.service.continuations._entries) == 256
        # The lifetime counts from each write and is never refreshed: after it, room again.
        clock.now += 1801
        resumable = await first_turn(client)
    # Restart: a new service has an empty store; the conversation cannot resume.
    restarted = gw.build(
        registry_data,
        gateway.settings,
        ScriptedModel([ONE_CALL, final("a")], wire="gemini"),
        provider="gemini",
    )
    assert restarted.service.continuations._entries == {}
    async with restarted.openai() as client:
        with pytest.raises(openai.BadRequestError) as caught:
            await client.chat.completions.create(
                model="m-one", messages=resumable, tools=TOOLS, max_tokens=64
            )
    assert caught.value.body["code"] == "continuation_unavailable"


def test_full_store_memory_stays_near_the_16_mib_payload_budget():
    """256 entries of ~64 KiB: payload <= 16 MiB; implementation overhead measured."""
    from zerocost_gateway.domain.contracts import ChatMessage

    clock = Clock()
    store = ContinuationStore(max_entries=256, ttl=1800, clock=clock)
    principal, target = b"p" * 32, ("m-one", "fingerprint")
    part = [{"text": "x" * (65536 - 16)}]
    assert len(json.dumps(part, separators=(",", ":")).encode()) <= 65536
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    for n in range(256):
        prefix = [ChatMessage(role="user", content=f"task {n}")]
        store.save(principal, target, prefix, ChatMessage(role="assistant", content="a"), part)
    used = tracemalloc.get_traced_memory()[0] - before
    tracemalloc.stop()
    payload = sum(len(entry[1]) for entry in store._entries.values())
    assert payload <= MAX_TOTAL_BYTES
    assert used <= MAX_TOTAL_BYTES + 256 * 1024  # measured overhead well under 1 KiB/entry
    with pytest.raises(Exception):
        store.save(
            principal,
            target,
            [ChatMessage(role="user", content="one more")],
            ChatMessage(role="assistant", content="a"),
            part,
        )


# -- P2: message name and text content blocks -----------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_names_and_text_blocks_are_forwarded_in_order(
    registry_data, verified_settings, provider
):
    gateway = build(registry_data, verified_settings, provider, [final("ok")])
    messages = [
        {"role": "system", "content": [{"type": "text", "text": "Be brief."}], "name": "policy"},
        {
            "role": "user",
            "name": "analyst_1",
            "content": [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}],
        },
    ]
    status, _ = await post(gateway, {"model": gw.ALIASES[provider], "messages": messages})
    assert status == 200
    sent = gateway.upstream.bodies[0]["messages"]
    assert sent == [
        {"role": "system", "content": "Be brief.", "name": "policy"},
        {"role": "user", "content": "first\nsecond", "name": "analyst_1"},
    ]


@pytest.mark.asyncio
async def test_name_never_changes_identity_quota_or_logs(registry_data, verified_settings, caplog):
    """Two clients' worth of names on one key: one principal, one quota scope, no log."""
    caplog.set_level(logging.DEBUG)
    gateway = build(registry_data, verified_settings, "groq", [final("ok")], request_capacity=2)
    for name in ("admin", "owner"):
        status, _ = await post(
            gateway,
            {"model": "g-one", "messages": [{"role": "user", "content": "x", "name": name}]},
        )
        assert status == 200
    status, data = await post(
        gateway, {"model": "g-one", "messages": [{"role": "user", "content": "x", "name": "root"}]}
    )
    assert (status, data["error"]["code"]) == (429, "local_quota_exhausted")
    assert [row[1] for row in gateway.reservations()] == ["g-one", "g-one"]
    for marker in ("admin", "owner", "root"):
        assert f'"{marker}"' not in caplog.text
    # Identity is derived from the bearer key alone.
    service = gateway.service
    assert service.client_identity(gw.GATEWAY_KEY) == service.client_identity(gw.GATEWAY_KEY)
    import inspect

    assert list(inspect.signature(service.client_identity).parameters) == ["bearer"]


@pytest.mark.asyncio
async def test_gemini_refuses_names_but_accepts_text_blocks(registry_data, verified_settings):
    gateway = build(registry_data, verified_settings, "gemini", [final("ok"), final("ok")])
    status, data = await post(
        gateway, {"model": "m-one", "messages": [{"role": "user", "content": "x", "name": "a"}]}
    )
    assert (status, data["error"]["code"]) == (400, "unsupported_capability")
    assert gateway.upstream.bodies == [] and gateway.reservations() == []
    status, _ = await post(
        gateway,
        {
            "model": "m-one",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "x"}]}],
        },
    )
    assert status == 200
    assert gateway.upstream.bodies[0]["contents"][0]["parts"] == [{"text": "x"}]


@pytest.mark.parametrize(
    "content",
    [
        [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}],
        [{"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}}],
        [{"type": "file", "file": {"file_data": "AAAA"}}],
        [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "x"}}],
        [{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}],
        [{"type": "text", "text": 1}],
        ["x"],
        [],
        [{"type": "text", "text": "x"}] * 65,
        [{"type": "text", "text": "x" * 40000}, {"type": "text", "text": "y" * 40000}],
    ],
)
def test_non_text_or_unbounded_blocks_are_refused(content):
    with pytest.raises(ValidationError):
        CompletionRequest.model_validate(
            {"model": "g-one", "messages": [{"role": "user", "content": content}]}
        )


@pytest.mark.parametrize("name", ["", "a" * 65, "a.b", "a b", "../x", "é"])
def test_invalid_names_are_refused(name):
    with pytest.raises(ValidationError):
        CompletionRequest.model_validate(
            {"model": "g-one", "messages": [{"role": "user", "content": "x", "name": name}]}
        )


def test_named_messages_are_never_recorded_or_cached():
    from zerocost_gateway.core.cache import cache_bypass_reason
    from zerocost_gateway.core.recording import RecordingUnsupportedError, check_recordable_request

    request = CompletionRequest.model_validate(
        {"model": "g-one", "messages": [{"role": "user", "content": "x", "name": "a"}]}
    )
    with pytest.raises(RecordingUnsupportedError):
        check_recordable_request(request)
    assert cache_bypass_reason(request) == "request_ineligible"
    blocks = CompletionRequest.model_validate(
        {
            "model": "g-one",
            "messages": [{"role": "user", "content": [{"type": "text", "text": "x"}]}],
        }
    )
    plain = CompletionRequest.model_validate(
        {"model": "g-one", "messages": [{"role": "user", "content": "x"}]}
    )
    assert blocks.model_dump() == plain.model_dump()  # one request, one identity


# -- Deferred H01 N3: the 64 KiB per-entry limit is kept ------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text, status, state, reason",
    [
        # 70,000 characters: over the 65,536-character content limit of the answer itself.
        ("x" * 70000, 502, "UNKNOWN", "unspecified"),
        # 40,000 two-byte characters: a valid answer (80,000 bytes) whose native parts
        # exceed the 64 KiB continuation entry. Usage is already reconciled.
        ("é" * 40000, 400, "COMMITTED", None),
        ("é" * 30000, 200, "COMMITTED", None),
    ],
)
async def test_n3_oversized_answers_are_never_stored(
    registry_data, verified_settings, text, status, state, reason, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    gateway = build(registry_data, verified_settings, "gemini", [final(text)])
    result, data = await post(
        gateway, {"model": "m-one", "messages": [{"role": "user", "content": "x"}], "tools": TOOLS}
    )
    assert result == status
    if status == 400:
        assert data["error"]["code"] == "continuation_unavailable"
    if reason is not None:
        assert [e["reason"] for e in events(caplog)] == [reason]
    assert gateway.states() == {state: 1}
    stored = len(gateway.service.continuations._entries)
    assert stored == (1 if status == 200 else 0)
    assert text[:50] not in caplog.text
