import copy

import pytest
from pydantic import ValidationError

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import UnsupportedCapabilityError
from zerocost_gateway.quotas.estimator import ApproximateEstimator
from zerocost_gateway.security.dispatch import enforce_capabilities

TOOL = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}
CALL = {"id": "call-one", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}


def make(**changes):
    value = {"model": "g-one", "messages": [{"role": "user", "content": "Hi"}], "tools": [TOOL]}
    value.update(changes)
    return CompletionRequest.model_validate(value)


def test_token_limit_alias_and_ambiguous_values():
    assert make(max_completion_tokens=16).max_tokens == 16
    with pytest.raises(ValidationError):
        make(max_tokens=16, max_completion_tokens=17)


@pytest.mark.parametrize(
    "change",
    [
        {"tools": [TOOL, TOOL]},
        {"tools": [{"type": "web_search", "function": TOOL["function"]}]},
        {
            "tools": [
                {
                    "type": "function",
                    "function": {"name": "../../evil", "parameters": {"type": "object"}},
                }
            ]
        },
        {
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "x",
                        "parameters": {"type": "object", "$ref": "https://bad.invalid"},
                    },
                }
            ]
        },
        {"tools": [TOOL] * 17},
        # H02: ``parallel_tool_calls`` is a strict boolean that requires declared tools
        # (``True`` itself is now valid; its target checks live in security/dispatch).
        {"parallel_tool_calls": 1},
        {"parallel_tool_calls": "false"},
        {"parallel_tool_calls": False, "tools": None},
        {"tool_choice": {"type": "function", "function": {"name": "not-defined"}}},
        {"messages": [{"role": "tool", "tool_call_id": "missing", "content": "x"}]},
        {"messages": [{"role": "assistant", "tool_calls": [CALL]}]},
        {
            "messages": [
                {"role": "assistant", "tool_calls": [CALL]},
                {"role": "tool", "tool_call_id": "call-one", "content": "x"},
                {"role": "tool", "tool_call_id": "call-one", "content": "x"},
            ]
        },
    ],
)
def test_invalid_agent_requests_are_rejected(change):
    with pytest.raises(ValidationError):
        make(**change)


def test_multiple_calls_and_successive_rounds_are_valid():
    second = copy.deepcopy(CALL)
    second["id"] = "call-two"
    third = copy.deepcopy(CALL)
    third["id"] = "call-three"
    request = make(
        messages=[
            {"role": "assistant", "tool_calls": [CALL, second]},
            {"role": "tool", "tool_call_id": "call-two", "content": "b"},
            {"role": "tool", "tool_call_id": "call-one", "content": "a"},
            {"role": "assistant", "tool_calls": [third]},
            {"role": "tool", "tool_call_id": "call-three", "content": "c"},
        ]
    )
    assert request.uses_tools()
    assert len(request.messages) == 5


def test_tools_and_results_increase_token_demand():
    estimator = ApproximateEstimator()
    simple = make(tools=None)
    with_tool = make()
    with_result = make(
        messages=[
            {"role": "assistant", "tool_calls": [CALL]},
            {"role": "tool", "tool_call_id": "call-one", "content": "x" * 100},
        ]
    )
    assert estimator.estimate_input(simple) < estimator.estimate_input(with_tool)
    assert estimator.estimate_input(with_tool) < estimator.estimate_input(with_result)


def test_capability_is_explicit_and_bounds_fail_closed(registry_data, verified_settings):
    reg = Registry(GatewayConfig.model_validate(registry_data))
    target = reg.get_target("g-one")
    with pytest.raises(UnsupportedCapabilityError):
        enforce_capabilities(verified_settings, reg, target, make(), ApproximateEstimator())
    data = copy.deepcopy(registry_data)
    data["models"][0]["gateway_capabilities"] = {"tool_calling": True}
    reg = Registry(GatewayConfig.model_validate(data))
    target = reg.get_target("g-one")
    enforce_capabilities(verified_settings, reg, target, make(), ApproximateEstimator())
    with pytest.raises(UnsupportedCapabilityError):
        enforce_capabilities(
            verified_settings, reg, target, make(tool_choice="required"), ApproximateEstimator()
        )
    with pytest.raises(UnsupportedCapabilityError):
        enforce_capabilities(
            verified_settings.model_copy(update={"max_tool_definition_bytes": 1}),
            reg,
            target,
            make(),
            ApproximateEstimator(),
        )
    with pytest.raises(UnsupportedCapabilityError):
        enforce_capabilities(
            verified_settings.model_copy(update={"max_schema_bytes": 1}),
            reg,
            target,
            make(),
            ApproximateEstimator(),
        )


def test_opaque_provider_tool_metadata_is_not_silently_discarded():
    from zerocost_gateway.providers.litellm_adapter import normalize_response

    data = {
        "id": "chatcmpl-test",
        "created": 1,
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [CALL],
                    "provider_native_state": "opaque",
                },
            }
        ],
    }
    with pytest.raises(ValueError):
        normalize_response(data)
    data["choices"][0]["message"].pop("provider_native_state")
    data["choices"][0]["message"]["tool_calls"] = [
        {**CALL, "extra_content": {"signature": "opaque"}}
    ]
    with pytest.raises(ValueError):
        normalize_response(data)
