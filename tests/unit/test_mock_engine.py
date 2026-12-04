"""M07.1: the deterministic mock engine and its scenario contract (no I/O, no clock)."""

import asyncio
import json
import random
import time

import pytest
from jsonschema import Draft202012Validator
from openai.types.chat import ChatCompletion

from zerocost_gateway.core.mock import (
    BYTES_PER_SYNTHETIC_TOKEN,
    MOCK_SCENARIOS,
    TEXT_RESPONSE,
    MockEngine,
    synthesize,
)
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import (
    InvalidRequestError,
    ModelNotFoundError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    UnsupportedCapabilityError,
)
from zerocost_gateway.settings import Settings

SETTINGS = Settings(_env_file=None)


def tool(name="lookup_weather", parameters=None):
    return {
        "type": "function",
        "function": {
            "name": name,
            "parameters": parameters
            or {
                "type": "object",
                "properties": {"city": {"type": "string"}, "days": {"type": "integer"}},
                "required": ["city", "days"],
                "additionalProperties": False,
            },
        },
    }


def json_format(schema):
    return {"type": "json_schema", "json_schema": {"name": "out", "strict": True, "schema": schema}}


def request(model, **extra):
    data = {"model": model, "messages": [{"role": "user", "content": "Hello"}], **extra}
    return CompletionRequest.model_validate(data)


def complete(req, settings=SETTINGS):
    return asyncio.run(CompletionService(settings, None).complete(req))


def test_catalog_is_fixed_and_read_only():
    assert list(MOCK_SCENARIOS) == [
        "mock-text",
        "mock-agent",
        "mock-json",
        "mock-rate-limit",
        "mock-unavailable",
        "mock-timeout",
        "mock-invalid",
        "mock-truncated",
    ]
    with pytest.raises(TypeError):
        MOCK_SCENARIOS["mock-live"] = MOCK_SCENARIOS["mock-text"]


def test_outputs_are_deterministic_and_parse_as_openai_completions(monkeypatch):
    requests = [
        request("mock-text"),
        request("mock-agent", tools=[tool()]),
        request("mock-json", response_format={"type": "json_object"}),
        request("mock-truncated", max_tokens=3),
    ]
    first = [complete(r) for r in requests]
    # No wall clock and no randomness: perturbing both changes nothing.
    monkeypatch.setattr(time, "time", lambda: 1e12)
    random.seed(12345)
    second = [complete(r) for r in requests]
    assert first == second
    for payload in first:
        ChatCompletion.model_validate(payload)
        assert payload["created"] == 0 and payload["usage"] is None
    assert len({p["id"] for p in first}) == len(first)


def test_identity_depends_on_the_request_not_on_the_process():
    a = complete(request("mock-text"))
    b = complete(request("mock-text", temperature=0.5))
    assert a["id"] != b["id"] and a["choices"] == b["choices"]


def test_text_success_and_budget():
    out = complete(request("mock-text", max_tokens=64))["choices"][0]
    assert out == {
        "index": 0,
        "message": {"role": "assistant", "content": TEXT_RESPONSE},
        "finish_reason": "stop",
    }
    cut = complete(request("mock-text", max_tokens=2))["choices"][0]
    assert cut["finish_reason"] == "length"
    assert cut["message"]["content"] == TEXT_RESPONSE[: 2 * BYTES_PER_SYNTHETIC_TOKEN]


@pytest.mark.parametrize("max_tokens", [1, 7, 256])
def test_truncated_response_fills_exactly_the_budget(max_tokens):
    out = complete(request("mock-truncated", max_tokens=max_tokens))["choices"][0]
    assert out["finish_reason"] == "length"
    assert len(out["message"]["content"].encode()) == max_tokens * BYTES_PER_SYNTHETIC_TOKEN


def test_budget_above_the_configured_output_limit_is_refused():
    with pytest.raises(InvalidRequestError):
        complete(request("mock-text", max_tokens=SETTINGS.max_output_tokens + 1))


def test_tool_success_two_turns():
    tools = [tool()]
    first = complete(request("mock-agent", tools=tools, tool_choice="required"))
    choice = first["choices"][0]
    assert choice["finish_reason"] == "tool_calls" and choice["message"]["content"] is None
    (call,) = choice["message"]["tool_calls"]
    assert call["id"].startswith("call_mock_") and call["function"]["name"] == "lookup_weather"
    arguments = json.loads(call["function"]["arguments"])
    Draft202012Validator(tools[0]["function"]["parameters"]).validate(arguments)
    assert arguments == {"city": "mock", "days": 0}
    history = [
        {"role": "user", "content": "Hello"},
        choice["message"],
        {"role": "tool", "tool_call_id": call["id"], "content": "sunny"},
    ]
    for tool_choice in ("auto", "none"):
        final = complete(
            CompletionRequest.model_validate(
                {
                    "model": "mock-agent",
                    "messages": history,
                    "tools": tools,
                    "tool_choice": tool_choice,
                }
            )
        )["choices"][0]
        assert final["finish_reason"] == "stop" and "tool_calls" not in final["message"]
        assert "sunny" not in final["message"]["content"]  # tool output is never echoed
    assert complete(request("mock-agent", tools=tools, tool_choice="required")) == first


def test_named_tool_choice_is_honoured():
    req = request(
        "mock-agent",
        tools=[tool()],
        tool_choice={"type": "function", "function": {"name": "lookup_weather"}},
    )
    assert complete(req)["choices"][0]["message"]["tool_calls"][0]["function"]["name"] == (
        "lookup_weather"
    )


@pytest.mark.parametrize(
    "extra",
    [
        {},  # no tool declared
        {"tools": [tool(), tool("second")]},  # more than one tool
        {"tools": [tool()], "tool_choice": "none"},  # first turn cannot call
        {
            "tools": [
                tool(
                    parameters={
                        "type": "object",
                        "properties": {"x": {"type": ["string", "null"]}},
                        "required": ["x"],
                    }
                )
            ]
        },
        {"response_format": {"type": "json_object"}},
    ],
)
def test_tool_scenario_capability_checks(extra):
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-agent", **extra))


def test_forced_tool_call_on_the_final_turn_is_refused():
    tools = [tool()]
    call = complete(request("mock-agent", tools=tools))["choices"][0]["message"]
    history = [
        {"role": "user", "content": "Hello"},
        call,
        {"role": "tool", "tool_call_id": call["tool_calls"][0]["id"], "content": "ok"},
    ]
    with pytest.raises(UnsupportedCapabilityError):
        complete(
            CompletionRequest.model_validate(
                {
                    "model": "mock-agent",
                    "messages": history,
                    "tools": tools,
                    "tool_choice": "required",
                }
            )
        )


def test_structured_output_follows_the_schema():
    schema = {
        "type": "object",
        "properties": {
            "answer": {"type": "string", "minLength": 6, "maxLength": 8},
            "score": {"type": "number", "minimum": 0.5, "maximum": 3},
            "level": {"type": "integer", "maximum": -2},
            "kind": {"enum": ["a", "b"]},
            "fixed": {"const": {"k": [1]}},
            "ok": {"type": "boolean"},
            "none": {"type": "null"},
            "tags": {"type": "array", "items": {"type": "string"}, "minItems": 2},
            "nested": {
                "type": "object",
                "properties": {"x": {"type": "string"}, "optional": {"type": "string"}},
                "required": ["x"],
                "additionalProperties": False,
            },
        },
        "required": ["answer", "score", "level", "kind", "fixed", "ok", "none", "tags", "nested"],
        "additionalProperties": False,
    }
    content = complete(request("mock-json", response_format=json_format(schema), max_tokens=64))[
        "choices"
    ][0]["message"]["content"]
    value = json.loads(content)
    Draft202012Validator(schema).validate(value)
    assert value == {
        "answer": "mmmmmm",
        "score": 1,
        "level": -2,
        "kind": "a",
        "fixed": {"k": [1]},
        "ok": False,
        "none": None,
        "tags": ["mock", "mock"],
        "nested": {"x": "mock"},
    }


def test_json_object_output():
    out = complete(request("mock-json", response_format={"type": "json_object"}))
    assert json.loads(out["choices"][0]["message"]["content"]) == {"result": "synthetic"}


@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"], "$defs": {}},
        {
            "type": "object",
            "properties": {"a": {"type": "number", "multipleOf": 3}},
            "required": ["a"],
        },
        {
            "type": "object",
            "properties": {"a": {"type": "array", "items": {"type": "string"}, "minItems": 9}},
            "required": ["a"],
        },
        {"type": "object", "properties": {}, "required": ["missing"]},
        {
            "type": "object",
            "properties": {"a": {"type": "string", "minLength": 257}},
            "required": ["a"],
        },
        {
            "type": "object",
            "properties": {"a": {"type": "integer", "minimum": 5, "maximum": 4}},
            "required": ["a"],
        },
        {
            "type": "object",
            "properties": {"a": {"type": "string"}},
            "required": ["a"],
            "additionalProperties": {"type": "string"},
        },
    ],
)
def test_unsupported_schemas_are_refused(schema):
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-json", response_format=json_format(schema), max_tokens=64))


def test_structured_output_is_never_cut_to_fit_the_budget():
    schema = {
        "type": "object",
        "properties": {"a": {"type": "string", "minLength": 100}},
        "required": ["a"],
    }
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-json", response_format=json_format(schema), max_tokens=8))
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-json", response_format={"type": "json_object"}, max_tokens=1))


@pytest.mark.parametrize("model", ["mock-text", "mock-truncated"])
@pytest.mark.parametrize(
    "extra", [{"tools": [tool()]}, {"response_format": {"type": "json_object"}}]
)
def test_text_scenarios_refuse_tools_and_structured_output(model, extra):
    with pytest.raises(UnsupportedCapabilityError):
        complete(request(model, **extra))


def test_mock_json_requires_a_structured_format():
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-json"))


@pytest.mark.parametrize(
    "model, error",
    [
        ("mock-rate-limit", ProviderRateLimitError),
        ("mock-unavailable", ProviderUnavailableError),
        ("mock-timeout", ProviderTimeoutError),
        ("mock-invalid", ProviderResponseError),
    ],
)
def test_error_scenarios(model, error, monkeypatch):
    async def no_sleep(*args, **kwargs):
        raise AssertionError("the mock never sleeps")

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    started = time.monotonic()
    with pytest.raises(error) as raised:
        complete(request(model))
    assert time.monotonic() - started < 1
    if model == "mock-rate-limit":
        assert raised.value.retry_after == 1 and raised.value.cooldown_seconds is None
    if model == "mock-invalid":
        # The real shape validator rejected the payload: no malformed success exists.
        assert raised.value.reason == "unsupported_response_schema"


def test_error_scenarios_accept_agent_requests_too():
    with pytest.raises(ProviderRateLimitError):
        complete(request("mock-rate-limit", tools=[tool()]))


def test_shared_request_limits_apply():
    settings = Settings(_env_file=None, max_tool_definition_bytes=64)
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-agent", tools=[tool()]), settings)
    deep = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    shallow = Settings(_env_file=None, max_schema_depth=1)
    with pytest.raises(UnsupportedCapabilityError):
        complete(request("mock-json", response_format=json_format(deep)), shallow)


def test_unknown_alias_and_direct_engine_use():
    with pytest.raises(ModelNotFoundError):
        complete(request("mock-unknown"))
    result = MockEngine(SETTINGS).complete(request("mock-text"))
    assert result.content == TEXT_RESPONSE and result.usage is None


@pytest.mark.parametrize(
    "schema",
    [None, [], {"type": ["string"]}, {"enum": []}, {"type": "array", "minItems": 1}],
)
def test_synthesize_refuses_ambiguous_schemas(schema):
    with pytest.raises(ValueError):
        synthesize(schema)
