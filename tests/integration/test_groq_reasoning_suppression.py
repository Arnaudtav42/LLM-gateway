"""M06-V: gateway-controlled ``include_reasoning: false`` for Groq GPT-OSS models.

Every upstream here is a mock transport; credentials are synthetic. The tests inspect the
actual outbound HTTP body produced by LiteLLM (non-streaming) or the direct HTTPX adapter
(streaming).
"""

import json
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.groq_reasoning import (
    GROQ_REASONING_SUPPRESSED_MODELS,
    groq_reasoning_controls,
)
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

AUTH = {"Authorization": "Bearer gateway-test-secret"}
TOOL = {
    "type": "function",
    "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}},
}
CALL = {
    "id": "call-test",
    "type": "function",
    "function": {"name": "lookup", "arguments": '{"city":"Nice"}'},
}
USAGE = {
    "prompt_tokens": 74,
    "completion_tokens": 16,
    "total_tokens": 90,
    "completion_tokens_details": {"reasoning_tokens": 12},
}


def completion(message, finish="stop", usage=USAGE):
    return {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion",
        "created": 1,
        "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": usage,
    }


def groq_service(registry_data, settings, replies, capabilities=None, external=None):
    model = registry_data["models"][0]
    assert model["provider_id"] == "groq"
    if external:
        model["external_model_id"] = external
    if capabilities:
        model["upstream_capabilities"].update(capabilities)
        model["gateway_capabilities"] = {"text_generation": True, **capabilities}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    bodies = []
    queue = list(replies)

    def reply(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json=queue.pop(0))

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-groq",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
    )
    return create_app(settings, service), bodies


def committed(settings):
    with sqlite3.connect(settings.quota_database) as db:
        states = [row[0] for row in db.execute("SELECT state FROM reservations")]
        consumed = [row[0] for row in db.execute("SELECT consumed FROM entries")]
    return states, consumed


def test_controls_are_exact_and_groq_only():
    assert GROQ_REASONING_SUPPRESSED_MODELS == {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
    assert dict(groq_reasoning_controls("groq", "openai/gpt-oss-20b")) == {
        "include_reasoning": False
    }
    for provider, model in [
        ("groq", "llama-3.1-8b-instant"),
        ("groq", "openai/gpt-oss-20b-preview"),
        ("groq", "groq/openai/gpt-oss-20b"),
        ("gemini", "openai/gpt-oss-20b"),
        ("openrouter", "openai/gpt-oss-20b"),
    ]:
        assert dict(groq_reasoning_controls(provider, model)) == {}
    with pytest.raises(TypeError):
        groq_reasoning_controls("groq", "openai/gpt-oss-20b")["include_reasoning"] = True


@pytest.mark.asyncio
async def test_basic_text_sends_suppression_and_keeps_reported_usage(
    registry_data, verified_settings
):
    reply = completion({"role": "assistant", "content": "Hello!"})
    app, bodies = groq_service(registry_data, verified_settings, [reply])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "g-one", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert response.status_code == 200
    assert response.json()["usage"] == {
        "prompt_tokens": 74,
        "completion_tokens": 16,
        "total_tokens": 90,
    }
    assert len(bodies) == 1
    assert bodies[0]["include_reasoning"] is False
    assert set(bodies[0]) == {"model", "messages", "max_tokens", "stream", "include_reasoning"}
    states, consumed = committed(verified_settings)
    # Reasoning tokens are part of the provider's completion/total count and are kept.
    assert states == ["COMMITTED"] and 90 in consumed


@pytest.mark.asyncio
async def test_non_gpt_oss_groq_model_gets_no_extra_field(registry_data, verified_settings):
    reply = completion({"role": "assistant", "content": "Hello!"})
    app, bodies = groq_service(
        registry_data, verified_settings, [reply], external="groq/llama-3.1-8b-instant"
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "g-one", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert response.status_code == 200
    assert "include_reasoning" not in bodies[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "extra",
    [
        {"include_reasoning": True},
        {"include_reasoning": False},
        {"reasoning_effort": "low"},
        {"reasoning_format": "hidden"},
        {"extra_body": {"include_reasoning": True}},
    ],
)
async def test_clients_cannot_set_provider_reasoning_parameters(
    registry_data, verified_settings, extra
):
    app, bodies = groq_service(registry_data, verified_settings, [])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={"model": "g-one", "messages": [{"role": "user", "content": "Hi"}], **extra},
        )
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"
    assert bodies == []


@pytest.mark.asyncio
async def test_tool_call_and_multi_turn_continuation(registry_data, verified_settings):
    replies = [
        completion({"role": "assistant", "content": None, "tool_calls": [CALL]}, "tool_calls"),
        completion({"role": "assistant", "content": "Nice is sunny."}),
    ]
    app, bodies = groq_service(
        registry_data,
        verified_settings,
        replies,
        capabilities={"tool_calling": True, "tool_history": True},
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as h:
        async with AsyncOpenAI(
            api_key="gateway-test-secret", base_url="http://l/v1", http_client=h, max_retries=0
        ) as client:
            messages = [{"role": "user", "content": "Weather in Nice?"}]
            first = await client.chat.completions.create(
                model="g-one", messages=messages, tools=[TOOL], max_tokens=64
            )
            message = first.choices[0].message
            assert message.tool_calls[0].function.name == "lookup"
            messages.append(message.model_dump(exclude_none=True))
            messages.append({"role": "tool", "tool_call_id": "call-test", "content": "sunny"})
            second = await client.chat.completions.create(
                model=first.model, messages=messages, tools=[TOOL], max_tokens=64
            )
    assert second.choices[0].message.content == "Nice is sunny."
    assert len(bodies) == 2
    assert all(body["include_reasoning"] is False and body["tools"] == [TOOL] for body in bodies)
    assert bodies[1]["messages"][-1] == {
        "role": "tool",
        "tool_call_id": "call-test",
        "content": "sunny",
    }
    assert bodies[1]["messages"][-2]["tool_calls"][0]["id"] == "call-test"
    states, _ = committed(verified_settings)
    assert states == ["COMMITTED", "COMMITTED"]


@pytest.mark.asyncio
async def test_reasoning_returned_despite_suppression_still_fails_closed_on_tool_calls(
    registry_data, verified_settings
):
    reply = completion(
        {"role": "assistant", "content": None, "tool_calls": [CALL], "reasoning": "opaque"},
        "tool_calls",
    )
    app, bodies = groq_service(
        registry_data, verified_settings, [reply], capabilities={"tool_calling": True}
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={
                "model": "g-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
            },
        )
    assert bodies[0]["include_reasoning"] is False
    assert response.status_code == 502 and response.json()["error"]["code"] == "provider_response"


@pytest.mark.asyncio
async def test_structured_json_output(registry_data, verified_settings):
    reply = completion({"role": "assistant", "content": '{"ok": true}'})
    app, bodies = groq_service(
        registry_data, verified_settings, [reply], capabilities={"json_output": True}
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={
                "model": "g-one",
                "messages": [{"role": "user", "content": "Reply in JSON."}],
                "response_format": {"type": "json_object"},
            },
        )
    assert response.status_code == 200
    assert json.loads(response.json()["choices"][0]["message"]["content"]) == {"ok": True}
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert bodies[0]["include_reasoning"] is False


def stream_chunk(delta, finish=None, usage=None):
    data = {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage is not None:
        data["usage"] = usage
    return b"data: " + json.dumps(data).encode() + b"\n\n"


def stream_app(registry_data, settings, events):
    model = registry_data["models"][0]
    model["upstream_capabilities"].update(streaming=True, stream_usage=True)
    model["gateway_capabilities"] = {
        "text_generation": True,
        "streaming": True,
        "stream_usage": True,
    }
    registry = Registry(GatewayConfig.model_validate(registry_data))
    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=httpx.ByteStream(b"".join(events) + b"data: [DONE]\n\n"),
        )

    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-groq",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    return create_app(settings, service), bodies


STREAM_REQUEST = {
    "model": "g-one",
    "messages": [{"role": "user", "content": "Hi"}],
    "max_tokens": 16,
    "stream": True,
    "stream_options": {"include_usage": True},
}


@pytest.mark.asyncio
async def test_direct_httpx_stream_sends_suppression_and_reconciles_usage(
    registry_data, verified_settings
):
    events = [
        stream_chunk({"role": "assistant", "content": "Hi"}),
        stream_chunk({}, "stop", usage=USAGE),
    ]
    app, bodies = stream_app(registry_data, verified_settings, events)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post("/v1/chat/completions", headers=AUTH, json=STREAM_REQUEST)
    assert response.status_code == 200 and "data: [DONE]" in response.text
    assert len(bodies) == 1 and bodies[0]["include_reasoning"] is False
    assert bodies[0]["stream"] is True
    states, consumed = committed(verified_settings)
    assert states == ["COMMITTED"] and 90 in consumed


@pytest.mark.asyncio
async def test_stream_reasoning_delta_despite_suppression_still_fails_closed(
    registry_data, verified_settings
):
    events = [stream_chunk({"role": "assistant", "reasoning": "opaque"})]
    app, bodies = stream_app(registry_data, verified_settings, events)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post("/v1/chat/completions", headers=AUTH, json=STREAM_REQUEST)
    assert bodies[0]["include_reasoning"] is False
    assert "opaque" not in response.text and "data: [DONE]" not in response.text
    states, _ = committed(verified_settings)
    assert states == ["UNKNOWN"]


@pytest.mark.asyncio
async def test_gemini_and_openrouter_never_receive_the_groq_control(
    registry_data, verified_settings
):
    registry = Registry(GatewayConfig.model_validate(registry_data))
    bodies = []

    def reply(request):
        bodies.append((request.url.host, json.loads(request.content)))
        return httpx.Response(200, json=completion({"role": "assistant", "content": "Hi"}))

    transport = httpx.MockTransport(reply)

    def factory(target, model):
        return HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        )

    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry, factory)
    app = create_app(verified_settings, service)
    aliases = [
        t["public_model_alias"]
        for t in registry_data["targets"]
        if t["provider_id"] in {"gemini", "openrouter"}
    ]
    assert aliases
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        for alias in aliases:
            response = await c.post(
                "/v1/chat/completions",
                headers=AUTH,
                json={"model": alias, "messages": [{"role": "user", "content": "Hi"}]},
            )
            assert response.status_code == 200
    assert {host for host, _ in bodies} >= {"openrouter.ai"}
    assert all("include_reasoning" not in body for _, body in bodies)
