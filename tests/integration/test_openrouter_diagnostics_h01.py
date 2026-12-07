"""H01/H02 OpenRouter ``invalid_tool_call``: which validation rule refuses each shape.

H01 recorded the exact ``ToolCall`` rule behind each refused shape. H02 exposes it as a
closed, sanitized ``detail`` code (``TOOL_CALL_DETAILS``) beside the unchanged reason.
Nothing is accepted that was refused before, accounting stays UNKNOWN, and no argument,
tool name, prompt or reasoning text reaches the log.
"""

import json
import logging

import pytest
from agent_harness import gateway as gw
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn
from pydantic import ValidationError

from zerocost_gateway.domain.contracts import ToolCall
from zerocost_gateway.providers.litellm_adapter import TOOL_CALL_DETAILS

SECRET_ARGUMENT = "synthetic-argument-marker"


def call(**changes):
    base = {
        "id": "call_1",
        "type": "function",
        "function": {
            "name": "lookup_record",
            "arguments": json.dumps({"record_id": "rec-001", "note": SECRET_ARGUMENT}),
        },
    }
    function = {**base["function"], **changes.pop("function", {})}
    result = {**base, **changes, "function": function}
    return {k: v for k, v in result.items() if v is not _DROP}


_DROP = object()
LONG = json.dumps({"record_id": "rec-001", "note": SECRET_ARGUMENT + "x" * 16400})

# name -> (tool_calls value, gateway reason, ToolCall rule or None, H02 detail code or None)
CASES = {
    "extra_index_key": (
        [call(index=0)],
        "invalid_tool_call",
        ("extra_forbidden", ("index",)),
        "call_unexpected_field",
    ),
    "extra_function_key": (
        [call(function={"parsed": {}})],
        "invalid_tool_call",
        ("extra_forbidden", ("function", "parsed")),
        "function_unexpected_field",
    ),
    "arguments_object_not_string": (
        [call(function={"arguments": {"record_id": "rec-001"}})],
        "invalid_tool_call",
        ("string_type", ("function", "arguments")),
        "arguments_not_string",
    ),
    "arguments_empty_string": (
        [call(function={"arguments": ""})],
        "invalid_tool_call",
        ("value_error", ("function",)),
        "arguments_not_json",
    ),
    "arguments_not_json": (
        [call(function={"arguments": SECRET_ARGUMENT})],
        "invalid_tool_call",
        ("value_error", ("function",)),
        "arguments_not_json",
    ),
    "arguments_json_array": (
        [call(function={"arguments": "[1]"})],
        "invalid_tool_call",
        ("value_error", ("function",)),
        "arguments_not_object",
    ),
    "arguments_too_long": (
        [call(function={"arguments": LONG})],
        "invalid_tool_call",
        ("string_too_long", ("function", "arguments")),
        "arguments_too_long",
    ),
    "missing_id": ([call(id=_DROP)], "invalid_tool_call", ("missing", ("id",)), "id_missing"),
    "empty_id": ([call(id="")], "invalid_tool_call", ("string_too_short", ("id",)), "id_empty"),
    "id_too_long": (
        [call(id="c" * 129)],
        "invalid_tool_call",
        ("string_too_long", ("id",)),
        "id_too_long",
    ),
    "type_not_function": (
        [call(type="tool")],
        "invalid_tool_call",
        ("literal_error", ("type",)),
        "type_not_function",
    ),
    "name_with_dot": (
        [call(function={"name": "tools.lookup_record"})],
        "invalid_tool_call",
        ("string_pattern_mismatch", ("function", "name")),
        "name_invalid",
    ),
    "tool_calls_not_a_list": ({"0": call()}, "invalid_tool_call", None, "tool_calls_not_list"),
    "duplicate_ids": ([call(), call()], "duplicate_tool_call_id", None, None),
    "seventeen_calls": (
        [call(id=f"call_{n}") for n in range(17)],
        "too_many_tool_calls",
        None,
        None,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", sorted(CASES))
async def test_invalid_tool_call_shapes(registry_data, verified_settings, case, caplog):
    raw_calls, reason, rule, detail = CASES[case]
    gw.configure(
        registry_data, "openrouter", ("tool_calling", "tool_history", "multiple_tool_calls")
    )
    upstream = ScriptedModel(
        [Turn(raw_message={"role": "assistant", "content": None, "tool_calls": raw_calls})]
    )
    gateway = gw.build(registry_data, verified_settings, upstream, provider="openrouter")
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": Toolbox().definitions(),
                "max_tokens": 64,
            },
        )
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_response"
    events = [json.loads(record.getMessage()) for record in caplog.records]
    assert len(events) == 1
    assert events[0]["reason"] == reason and events[0]["upstream_status"] == 200
    assert events[0]["accounting"] == "unknown" and events[0]["detail"] == detail
    assert detail is None or detail in TOOL_CALL_DETAILS
    assert gateway.states() == {"UNKNOWN": 1}
    assert SECRET_ARGUMENT not in caplog.text and SECRET_ARGUMENT not in response.text
    assert "tools.lookup_record" not in caplog.text
    if rule is not None:
        with pytest.raises(ValidationError) as caught:
            ToolCall.model_validate(raw_calls[0])
        error = caught.value.errors()[0]
        assert (error["type"], error["loc"]) == rule


@pytest.mark.asyncio
async def test_undeclared_tool_name_is_a_post_check_with_known_usage(
    registry_data, verified_settings, caplog
):
    """A well-formed call to a tool the request did not declare: refused after accounting."""
    gw.configure(registry_data, "openrouter")
    upstream = ScriptedModel([Turn(raw_calls=[call(function={"name": "delete_everything"})])])
    gateway = gw.build(registry_data, verified_settings, upstream, provider="openrouter")
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": Toolbox().definitions(),
                "max_tokens": 64,
            },
        )
    assert response.status_code == 502
    event = json.loads(caplog.records[0].getMessage())
    assert (event["reason"], event["accounting"]) == ("post_check_tool_calls", "committed")
    assert "delete_everything" not in caplog.text
    assert gateway.states() == {"COMMITTED": 1}
