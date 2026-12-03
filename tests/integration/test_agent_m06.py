import json
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import ValidationError

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.quotas.estimator import ApproximateEstimator

TOOL = {
    "type": "function",
    "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}},
}
CALL = {
    "id": "call-test",
    "type": "function",
    "function": {"name": "lookup", "arguments": '{"city":"Nice"}'},
}


def test_tool_history_and_bounded_schema():
    messages = [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": None, "tool_calls": [CALL]},
        {"role": "tool", "tool_call_id": "call-test", "content": "sunny"},
    ]
    valid = CompletionRequest(model="example", messages=messages, tools=[TOOL])
    assert valid.uses_tools()
    plain = CompletionRequest(model="example", messages=[messages[0]])
    assert ApproximateEstimator().estimate_input(valid) > ApproximateEstimator().estimate_input(
        plain
    )
    invalid = [
        {"messages": messages[:-1]},
        {"messages": messages + [messages[-1]]},
        {"messages": messages[:-1] + [{"role": "tool", "tool_call_id": "wrong", "content": "x"}]},
        {"tools": [TOOL, TOOL]},
        {
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": "x",
                        "parameters": {"type": "object", "$ref": "https://bad"},
                    },
                }
            ]
        },
        {"tool_choice": "required"},
    ]
    for change in invalid:
        data = {"model": "example", "messages": [messages[0]], "tools": [TOOL]}
        data.update(change)
        if change == {"tool_choice": "required"}:
            data.pop("tools")
        with pytest.raises(ValidationError):
            CompletionRequest.model_validate(data)


@pytest.mark.asyncio
async def test_openai_two_turn_tool_workflow(registry_data, verified_settings):
    for model in registry_data["models"]:
        if model["provider_id"] == "openrouter":
            model["gateway_capabilities"] = {
                "text_generation": True,
                "tool_calling": True,
                "tool_history": True,
            }
            model["upstream_capabilities"]["tool_history"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            message = {"role": "assistant", "content": None, "tool_calls": [CALL]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "Nice is sunny."}
            finish = "stop"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            },
        )

    transport = httpx.MockTransport(reply)

    def factory(target, model):
        return HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        )

    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry, factory)
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=http,
            max_retries=0,
        ) as client:
            messages = [{"role": "user", "content": "Weather?"}]
            first = await client.chat.completions.create(
                model="o-one", messages=messages, tools=[TOOL], max_tokens=16
            )
            message = first.choices[0].message
            assert message.tool_calls[0].function.name == "lookup"
            assert first.model == "o-one"
            messages.append(message.model_dump(exclude_none=True))
            messages.append({"role": "tool", "tool_call_id": "call-test", "content": "sunny"})
            second = await client.chat.completions.create(
                model=first.model, messages=messages, tools=[TOOL], max_tokens=16
            )
            assert second.choices[0].message.content == "Nice is sunny."
    assert len(calls) == 2
    assert calls[0]["provider"]["allow_fallbacks"] is False
    assert calls[0]["provider"]["max_price"]["request"] == 0
    assert calls[1]["messages"][-1]["tool_call_id"] == "call-test"
    with sqlite3.connect(verified_settings.quota_database) as db:
        rows = db.execute("SELECT id, state FROM reservations").fetchall()
    assert len(rows) == 2 and len({row[0] for row in rows}) == 2
    assert all(row[1] == "COMMITTED" for row in rows)


@pytest.mark.asyncio
async def test_groq_tool_transport_single_attempt(registry_data, verified_settings):
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

    for model in registry_data["models"]:
        if model["provider_id"] == "groq":
            model["gateway_capabilities"] = {"text_generation": True, "tool_calling": True}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    bodies = []

    def reply(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": None, "tool_calls": [CALL]},
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
    )
    result = await service.complete(
        CompletionRequest.model_validate(
            {
                "model": "g-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "tools": [TOOL],
            }
        )
    )
    assert result["choices"][0]["message"]["tool_calls"][0]["id"] == "call-test"
    assert len(bodies) == 1
    assert bodies[0]["tools"] == [TOOL]


@pytest.mark.asyncio
@pytest.mark.parametrize("content, expected", [('{"ok": true}', 200), ("not-json", 502)])
async def test_json_output_is_validated_after_accounting(
    registry_data, verified_settings, content, expected
):
    for model in registry_data["models"]:
        if model["provider_id"] == "openrouter":
            model["upstream_capabilities"]["json_output"] = True
            model["gateway_capabilities"] = {"text_generation": True, "json_output": True}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    count = 0

    def reply(request):
        nonlocal count
        count += 1
        assert json.loads(request.content)["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "response_format": {"type": "json_object"},
            },
        )
    assert response.status_code == expected
    assert count == 1
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state FROM reservations").fetchone()[0] == "COMMITTED"


@pytest.mark.asyncio
async def test_virtual_tool_routing_excludes_higher_priority_text_target(
    registry_data, verified_settings
):
    for model in registry_data["models"]:
        if model["provider_id"] == "openrouter":
            model["gateway_capabilities"] = {"text_generation": True, "tool_calling": True}
    for target in registry_data["targets"]:
        target["priority"] = 100 if target["id"] == "g-one" else 1
    registry_data["routing_profiles"] = [
        {"id": "agent-profile", "strategy": "balanced", "weights": {"priority": 1}}
    ]
    registry_data["virtual_models"] = [
        {
            "id": "agent-free",
            "routing_profile_id": "agent-profile",
            "target_ids": ["g-one", "o-one"],
            "enabled": True,
        }
    ]
    registry = Registry(GatewayConfig.model_validate(registry_data))
    called = []

    def reply(request):
        called.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": None, "tool_calls": [CALL]},
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    result = await service.complete(
        CompletionRequest.model_validate(
            {
                "model": "agent-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
            }
        )
    )
    assert result["model"] == "o-one"
    assert called == ["https://openrouter.ai/api/v1/chat/completions"]


@pytest.mark.asyncio
@pytest.mark.parametrize("content, expected", [('{"value": 2}', 200), ('{"value": "bad"}', 502)])
async def test_schema_output_enforced_without_retry(
    registry_data, verified_settings, content, expected
):
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "json_schema_output": True}
    model["upstream_capabilities"]["json_schema_output"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def reply(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    response_format = {
        "type": "json_schema",
        "json_schema": {
            "name": "result",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"value": {"type": "integer"}},
                "required": ["value"],
                "additionalProperties": False,
            },
        },
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "response_format": response_format,
            },
        )
    assert response.status_code == expected
    assert len(calls) == 1
    assert calls[0]["response_format"] == response_format
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state FROM reservations").fetchone()[0] == "COMMITTED"


@pytest.mark.asyncio
async def test_langchain_tool_workflow_local_only(registry_data, verified_settings, monkeypatch):
    pytest.importorskip("langchain_openai")
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_openai import ChatOpenAI

    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {
        "text_generation": True,
        "tool_calling": True,
        "tool_history": True,
    }
    model["upstream_capabilities"]["tool_history"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def reply(request):
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            message = {"role": "assistant", "content": None, "tool_calls": [CALL]}
            finish = "tool_calls"
        else:
            message = {"role": "assistant", "content": "Nice is sunny."}
            finish = "stop"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [{"message": message, "finish_reason": finish}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            },
        )

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        llm = ChatOpenAI(
            model="o-one",
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_async_client=http,
            max_retries=0,
            max_tokens=16,
        ).bind_tools([TOOL])
        messages = [HumanMessage(content="Weather?")]
        first = await llm.ainvoke(messages)
        assert first.tool_calls[0]["name"] == "lookup"
        assert first.response_metadata["model_name"] == "o-one"
        messages.extend(
            [first, ToolMessage(content="sunny", tool_call_id=first.tool_calls[0]["id"])]
        )
        final = await llm.ainvoke(messages)
        assert final.content == "Nice is sunny."
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_tool_definition_counts_against_quota_before_outbound(
    registry_data, verified_settings
):
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "tool_calling": True}
    for limit in registry_data["quota_limits"]:
        if limit["id"] == "openrouter-scope-tokens":
            limit["capacity"] = 400
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    tool = {
        "type": "function",
        "function": {"name": "lookup", "description": "x" * 800, "parameters": {"type": "object"}},
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "tools": [tool],
            },
        )
    assert response.status_code == 429
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "choice", ["required", {"type": "function", "function": {"name": "lookup"}}]
)
async def test_named_and_required_tool_choice_with_multiple_results(
    registry_data, verified_settings, choice
):
    model = registry_data["models"][-1]
    dimensions = {
        "tool_calling": True,
        "named_tool_selection": True,
        "required_tool_selection": True,
        "multiple_tool_calls": True,
    }
    model["upstream_capabilities"].update(dimensions)
    model["gateway_capabilities"] = {"text_generation": True, **dimensions}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    outbound = []
    second_call = {**CALL, "id": "call-second"}

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [CALL, second_call],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    transport = httpx.MockTransport(respond)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "tools": [TOOL],
                "tool_choice": choice,
            },
        )
    assert response.status_code == 200
    assert [call["id"] for call in response.json()["choices"][0]["message"]["tool_calls"]] == [
        "call-test",
        "call-second",
    ]
    assert len(outbound) == 1 and outbound[0]["tool_choice"] == choice


@pytest.mark.asyncio
async def test_gemini_initial_tool_call_and_unsafe_continuation_rejected(
    registry_data, verified_settings
):
    model = registry_data["models"][2]
    model["gateway_capabilities"] = {
        "text_generation": True,
        "tool_calling": True,
        "tool_history": True,
    }
    model["upstream_capabilities"]["tool_history"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    outbound = []

    def respond(request):
        outbound.append(
            (str(request.url), request.headers["authorization"], json.loads(request.content))
        )
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": None, "tool_calls": [CALL]},
                        "finish_reason": "tool_calls",
                    }
                ],
            },
        )

    transport = httpx.MockTransport(respond)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-gemini",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    app = create_app(verified_settings, service)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    base = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Hi"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=base)
        assert (
            first.status_code == 200
            and first.json()["choices"][0]["message"]["tool_calls"][0]["id"] == "call-test"
        )
        base["messages"].extend(
            [
                {"role": "assistant", "content": None, "tool_calls": [CALL]},
                {"role": "tool", "tool_call_id": "call-test", "content": "sunny"},
            ]
        )
        follow = await client.post("/v1/chat/completions", headers=headers, json=base)
        assert follow.status_code == 400
    assert len(outbound) == 1
    assert (
        outbound[0][0] == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert outbound[0][1] == "Bearer synthetic-gemini" and outbound[0][2]["tools"] == [TOOL]
