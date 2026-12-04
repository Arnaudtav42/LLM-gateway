"""M06-V: opt-in OpenRouter `reasoning: {exclude: true}` per registry model.

Synthetic upstream responses over mocked HTTP; synthetic credentials. The response
validation policy is unchanged: reasoning returned next to tool calls is still refused.
"""

import json
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import ValidationError

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.streaming import StreamingProvider

AUTH = {"Authorization": "Bearer gateway-test-secret"}
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_weather",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}
CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "lookup_weather", "arguments": '{"city":"Nice"}'},
}
REASONING = "synthetic-private-reasoning-text"


def completion(message, finish):
    return {
        "id": "gen-synthetic",
        "object": "chat.completion",
        "created": 1,
        "choices": [{"index": 0, "finish_reason": finish, "message": message}],
        # Reasoning tokens are still generated and billed with exclusion.
        "usage": {"prompt_tokens": 40, "completion_tokens": 90, "total_tokens": 130},
    }


def configure(registry_data, policy="exclude"):
    for model in registry_data["models"]:
        if model["provider_id"] == "openrouter":
            model["gateway_capabilities"] = {
                "text_generation": True,
                "tool_calling": True,
                "tool_history": True,
                "streaming": True,
            }
            model["upstream_capabilities"].update(tool_history=True, streaming=True)
            if policy is not None:
                model["openrouter_reasoning"] = policy
    return Registry(GatewayConfig.model_validate(registry_data))


def build(registry, settings, replies, factory_policy=None):
    bodies, queue = [], list(replies)

    def reply(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=queue.pop(0))

    transport = httpx.MockTransport(reply)

    def factory(target, model):
        exclude = (
            model.openrouter_reasoning == "exclude" if factory_policy is None else factory_policy
        )
        return HTTPProvider(
            target.provider_id,
            model.external_model_id,
            3,
            target.openrouter_provider,
            transport,
            reasoning_exclude=exclude if target.provider_id == "openrouter" else False,
        )

    service = CompletionService(settings, None, lambda _: "synthetic", registry, factory)
    return create_app(settings, service), bodies


def states(settings):
    with sqlite3.connect(settings.quota_database) as db:
        return db.execute("SELECT state, inflight FROM reservations ORDER BY created").fetchall()


def test_policy_is_openrouter_only_and_strict(registry_data):
    for model in registry_data["models"]:
        if model["provider_id"] != "openrouter":
            data = json.loads(json.dumps(registry_data))
            next(m for m in data["models"] if m["id"] == model["id"])["openrouter_reasoning"] = (
                "exclude"
            )
            with pytest.raises(ValidationError):
                GatewayConfig.model_validate(data)
    for invalid in ("disable", True, "EXCLUDE", "none"):
        data = json.loads(json.dumps(registry_data))
        next(m for m in data["models"] if m["provider_id"] == "openrouter")[
            "openrouter_reasoning"
        ] = invalid
        with pytest.raises(ValidationError):
            GatewayConfig.model_validate(data)
    default = Registry(GatewayConfig.model_validate(registry_data))
    assert all(m.openrouter_reasoning is None for m in default.config.models)
    for provider, kwargs in (
        ("gemini", {}),
        ("openrouter", {"upstream": "x/y"}),
    ):
        with pytest.raises(ValueError):
            HTTPProvider(provider, "m", 3, reasoning_exclude=1, **kwargs)
    with pytest.raises(ValueError):
        HTTPProvider("gemini", "m", 3, reasoning_exclude=True)
    with pytest.raises(ValueError):
        StreamingProvider("groq", "m", 3, None, None, reasoning_exclude=True)


@pytest.mark.asyncio
async def test_two_turn_tool_workflow_with_reasoning_exclusion(registry_data, verified_settings):
    registry = configure(registry_data)
    replies = [
        completion({"role": "assistant", "content": None, "tool_calls": [CALL]}, "tool_calls"),
        completion({"role": "assistant", "content": "Nice is sunny."}, "stop"),
    ]
    app, bodies = build(registry, verified_settings, replies)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as h:
        async with AsyncOpenAI(
            api_key="gateway-test-secret", base_url="http://l/v1", http_client=h, max_retries=0
        ) as client:
            messages = [{"role": "user", "content": "Use lookup_weather for Nice."}]
            first = await client.chat.completions.create(
                model="o-one", messages=messages, tools=[TOOL], tool_choice="auto", max_tokens=128
            )
            messages += [
                first.choices[0].message.model_dump(exclude_none=True),
                {"role": "tool", "tool_call_id": "call-1", "content": "Nice is sunny."},
            ]
            final = await client.chat.completions.create(
                model=first.model,
                messages=messages,
                tools=[TOOL],
                tool_choice="none",
                max_tokens=128,
            )
    assert final.choices[0].message.content == "Nice is sunny."
    assert final.usage.completion_tokens == 90
    assert len(bodies) == 2
    for body, choice in zip(bodies, ("auto", "none"), strict=True):
        assert body["reasoning"] == {"exclude": True}
        assert "include_reasoning" not in body
        assert body["tool_choice"] == choice and body["tools"] == [TOOL]
        assert body["provider"]["require_parameters"] is True
        assert body["provider"]["allow_fallbacks"] is False
        assert body["provider"]["max_price"] == {"prompt": 0, "completion": 0, "request": 0}
        assert len(body["provider"]["only"]) == 1
    # The client-visible history never carried provider reasoning.
    assert all("reasoning" not in m for m in bodies[1]["messages"])
    assert states(verified_settings) == [("COMMITTED", 0), ("COMMITTED", 0)]


@pytest.mark.asyncio
async def test_reasoning_returned_despite_exclusion_is_still_refused(
    registry_data, verified_settings
):
    registry = configure(registry_data)
    reply = completion(
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [CALL],
            "reasoning": REASONING,
            "reasoning_details": [{"type": "reasoning.text", "text": REASONING}],
        },
        "tool_calls",
    )
    app, bodies = build(registry, verified_settings, [reply])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": [TOOL],
                "tool_choice": "auto",
            },
        )
    assert bodies[0]["reasoning"] == {"exclude": True}
    assert response.status_code == 502 and REASONING not in response.text
    assert states(verified_settings) == [("UNKNOWN", 0)]


@pytest.mark.asyncio
async def test_default_policy_sends_no_reasoning_field(registry_data, verified_settings):
    registry = configure(registry_data, policy=None)
    app, bodies = build(
        registry, verified_settings, [completion({"role": "assistant", "content": "Hi"}, "stop")]
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "o-one", "messages": [{"role": "user", "content": "x"}]},
        )
    assert response.status_code == 200
    assert "reasoning" not in bodies[0] and "include_reasoning" not in bodies[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "policy, adapter_exclude", [("exclude", False), (None, True)], ids=["missing", "unconfigured"]
)
async def test_adapter_must_match_the_configured_policy(
    registry_data, verified_settings, policy, adapter_exclude
):
    registry = configure(registry_data, policy=policy)
    app, bodies = build(registry, verified_settings, [], factory_policy=adapter_exclude)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "o-one", "messages": [{"role": "user", "content": "x"}]},
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "zero_cost_policy"
    assert bodies == [] and states(verified_settings) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"reasoning": {"exclude": False}},
        {"include_reasoning": True},
        {"provider": {"require_parameters": False}},
    ],
)
async def test_clients_cannot_override_reasoning_or_routing(
    registry_data, verified_settings, extra
):
    registry = configure(registry_data)
    app, bodies = build(registry, verified_settings, [])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "o-one", "messages": [{"role": "user", "content": "x"}], **extra},
        )
    assert response.status_code == 400 and bodies == []


@pytest.mark.asyncio
async def test_openrouter_text_stream_carries_the_policy_and_tool_streaming_stays_off(
    registry_data, verified_settings
):
    registry = configure(registry_data)
    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        chunk = {
            "id": "gen-stream",
            "object": "chat.completion.chunk",
            "created": 1,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": "Hi"}}],
        }
        end = {**chunk, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        content = b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in (chunk, end))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=httpx.ByteStream(content + b"data: [DONE]\n\n"),
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        text = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "o-one", "messages": [{"role": "user", "content": "x"}], "stream": True},
        )
        tools = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={
                "model": "o-one",
                "messages": [{"role": "user", "content": "x"}],
                "stream": True,
                "tools": [TOOL],
            },
        )
    assert text.status_code == 200 and "data: [DONE]" in text.text
    assert bodies[0]["reasoning"] == {"exclude": True} and bodies[0]["stream"] is True
    # tool_call_streaming is not asserted for the model, so tool streaming is refused
    # before any outbound request.
    assert tools.status_code == 400 and len(bodies) == 1
