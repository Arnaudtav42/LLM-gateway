import json
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app


def chunk(delta, finish=None):
    return {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "private-upstream",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def event(obj):
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def make_app(registry_data, settings, transport):
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    model["upstream_capabilities"]["streaming"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    service = CompletionService(
        settings, None, lambda _: "synthetic", registry=registry, stream_transport=transport
    )
    return create_app(settings, service)


@pytest.mark.asyncio
async def test_openai_sdk_stream_one_dispatch(registry_data, verified_settings):
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        content = (
            event(chunk({"role": "assistant", "content": "Hi"}))
            + event(chunk({"content": "!"}))
            + event(chunk({}, "stop"))
            + event(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "choices": [],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
                }
            )
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    app = make_app(registry_data, verified_settings, httpx.MockTransport(respond))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=http,
            max_retries=0,
        ) as client:
            stream = await client.chat.completions.create(
                model="o-one",
                messages=[{"role": "user", "content": "Hi"}],
                max_tokens=16,
                stream=True,
            )
            result = [part async for part in stream]
    assert "".join(p.choices[0].delta.content or "" for p in result) == "Hi!"
    assert all(p.model == "o-one" and p.id == "chatcmpl-stream" for p in result)
    assert len(calls) == 1 and calls[0]["stream"] is True
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state FROM reservations").fetchone()[0] == "COMMITTED"


@pytest.mark.asyncio
async def test_incomplete_stream_has_no_done_and_retains_unknown(registry_data, verified_settings):
    calls = []

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            raise httpx.ReadError("private upstream failure")

    def respond(request):
        calls.append(1)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
        )

    app = make_app(registry_data, verified_settings, httpx.MockTransport(respond))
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
                "stream": True,
            },
        )
    assert response.status_code == 200 and "partial" in response.text
    assert "[DONE]" not in response.text and "private upstream failure" not in response.text
    assert len(calls) == 1
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state, inflight FROM reservations").fetchone() == ("UNKNOWN", 1)


@pytest.mark.asyncio
async def test_interleaved_stream_tool_calls_and_usage(registry_data, verified_settings):
    model = registry_data["models"][-1]
    model["upstream_capabilities"].update(
        tool_calling=True,
        tool_call_streaming=True,
        multiple_tool_calls=True,
        stream_usage=True,
        streaming=True,
    )
    model["gateway_capabilities"] = {
        "text_generation": True,
        "streaming": True,
        "tool_calling": True,
        "tool_call_streaming": True,
        "multiple_tool_calls": True,
        "stream_usage": True,
    }
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []
    fragments = [
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "call-a",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": '{"city":'},
                }
            ]
        },
        {
            "tool_calls": [
                {
                    "index": 1,
                    "id": "call-b",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": '{"city":'},
                }
            ]
        },
        {"tool_calls": [{"index": 0, "function": {"arguments": '"Nice"}'}}]},
        {"tool_calls": [{"index": 1, "function": {"arguments": '"Paris"}'}}]},
    ]

    def respond(request):
        calls.append(json.loads(request.content))
        content = b"".join(event(chunk(delta)) for delta in fragments) + event(
            chunk({}, "tool_calls")
        )
        content += event(
            {
                "id": "chatcmpl-stream",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [],
                "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
            }
        )
        content += b"data: [DONE]\n\n"
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    tool = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=http,
            max_retries=0,
        ) as client:
            stream = await client.chat.completions.create(
                model="o-one",
                messages=[{"role": "user", "content": "Hi"}],
                max_tokens=16,
                tools=[tool],
                stream=True,
                stream_options={"include_usage": True},
            )
            chunks = [item async for item in stream]
    assembled = {}
    for item in chunks:
        for choice in item.choices:
            for call in choice.delta.tool_calls or []:
                current = assembled.setdefault(call.index, {"id": "", "name": "", "args": ""})
                current["id"] += call.id or ""
                if call.function:
                    current["name"] += call.function.name or ""
                    current["args"] += call.function.arguments or ""
    assert assembled[0] == {"id": "call-a", "name": "lookup", "args": '{"city":"Nice"}'}
    assert assembled[1] == {"id": "call-b", "name": "lookup", "args": '{"city":"Paris"}'}
    assert chunks[-1].usage.total_tokens == 35
    assert len(calls) == 1 and calls[0]["stream_options"] == {"include_usage": True}


@pytest.mark.asyncio
async def test_active_stream_holds_concurrency_and_cancellation_is_unknown(
    registry_data, verified_settings
):
    import asyncio

    registry_data["quota_limits"].append(
        {
            "id": "stream-concurrency",
            "scope_id": "openrouter-scope",
            "metric": "CONCURRENT_REQUESTS",
            "capacity": 1,
            "window": {"type": "concurrent"},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
        }
    )
    entered = asyncio.Event()
    hold = asyncio.Event()
    calls = []

    class Held(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            entered.set()
            await hold.wait()
            yield event(chunk({}, "stop")) + b"data: [DONE]\n\n"

    def respond(request):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Held())

    app = make_app(registry_data, verified_settings, httpx.MockTransport(respond))
    payload = {
        "model": "o-one",
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 16,
        "stream": True,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:

        async def send():
            return await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json=payload,
            )

        task = asyncio.create_task(send())
        await asyncio.wait_for(entered.wait(), 3)
        with sqlite3.connect(verified_settings.quota_database) as db:
            assert db.execute("SELECT state, inflight FROM reservations").fetchone() == (
                "DISPATCHED",
                1,
            )
        denied = await send()
        assert denied.status_code == 429
        assert len(calls) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(100):
            with sqlite3.connect(verified_settings.quota_database) as db:
                state = db.execute("SELECT state, inflight FROM reservations").fetchone()
            if state == ("UNKNOWN", 1):
                break
            await asyncio.sleep(0.01)
        assert state == ("UNKNOWN", 1)


@pytest.mark.asyncio
async def test_partial_virtual_stream_never_falls_back(registry_data, verified_settings):
    for model in registry_data["models"]:
        model["upstream_capabilities"]["streaming"] = True
        model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    for target in registry_data["targets"]:
        target["priority"] = 100 if target["id"] == "g-one" else 1
    registry_data["routing_profiles"] = [
        {
            "id": "stream-profile",
            "strategy": "balanced",
            "weights": {"priority": 1},
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["g-one", "o-one"]],
        }
    ]
    registry_data["virtual_models"] = [
        {
            "id": "stream-free",
            "routing_profile_id": "stream-profile",
            "target_ids": ["g-one", "o-one"],
            "enabled": True,
        }
    ]
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            raise httpx.ReadError("private error")

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "stream-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "stream": True,
            },
        )
    assert (
        response.status_code == 200 and "partial" in response.text and "[DONE]" not in response.text
    )
    assert calls == ["https://api.groq.com/openai/v1/chat/completions"]
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state, inflight FROM reservations").fetchone() == ("UNKNOWN", 1)


@pytest.mark.asyncio
async def test_groq_stream_uses_exact_endpoint_once(registry_data, verified_settings):
    model = registry_data["models"][0]
    model["upstream_capabilities"]["streaming"] = True
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def respond(request):
        calls.append(
            (str(request.url), request.headers["authorization"], json.loads(request.content))
        )
        content = (
            event(chunk({"role": "assistant", "content": "Hi"}))
            + event(chunk({}, "stop"))
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-groq",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        result = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "g-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "stream": True,
            },
        )
    assert result.status_code == 200 and "data: [DONE]" in result.text
    assert len(calls) == 1 and calls[0][0] == "https://api.groq.com/openai/v1/chat/completions"
    assert calls[0][1] == "Bearer synthetic-groq" and calls[0][2]["model"] == "openai/gpt-oss-20b"
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert db.execute("SELECT state, inflight FROM reservations").fetchone() == ("UNKNOWN", 0)


@pytest.mark.asyncio
async def test_stream_denied_without_capability_and_without_outbound(
    registry_data, verified_settings
):
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []
    transport = httpx.MockTransport(lambda request: calls.append(request) or httpx.Response(500))
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=transport,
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
                "stream": True,
            },
        )
    assert response.status_code == 400 and not calls


@pytest.mark.asyncio
async def test_stream_deadline_retains_unknown_and_no_done(registry_data, verified_settings):
    import asyncio

    settings = verified_settings.model_copy(update={"provider_timeout_seconds": 0.05})

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            await asyncio.sleep(10)

    calls = []

    def respond(request):
        calls.append(1)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow())

    app = make_app(registry_data, settings, httpx.MockTransport(respond))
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
                "stream": True,
            },
        )
    assert (
        response.status_code == 200 and "partial" in response.text and "[DONE]" not in response.text
    )
    assert len(calls) == 1
    with sqlite3.connect(settings.quota_database) as db:
        assert db.execute("SELECT state, inflight FROM reservations").fetchone() == ("UNKNOWN", 1)


@pytest.mark.asyncio
async def test_rate_limit_fallback_before_stream_starts_is_bound(registry_data, verified_settings):
    for model in registry_data["models"]:
        model["upstream_capabilities"]["streaming"] = True
        model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    for target in registry_data["targets"]:
        target["priority"] = 100 if target["id"] == "g-one" else 1
    registry_data["routing_profiles"] = [
        {
            "id": "stream-profile",
            "strategy": "balanced",
            "weights": {"priority": 1},
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["g-one", "o-one"]],
        }
    ]
    registry_data["virtual_models"] = [
        {
            "id": "stream-free",
            "routing_profile_id": "stream-profile",
            "target_ids": ["g-one", "o-one"],
            "enabled": True,
        }
    ]
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(429)
        content = (
            event(chunk({"role": "assistant", "content": "ok"}))
            + event(chunk({}, "stop"))
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "stream-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "stream": True,
            },
        )
    assert (
        response.status_code == 200
        and '"model":"o-one"' in response.text
        and "[DONE]" in response.text
    )
    assert calls == [
        "https://api.groq.com/openai/v1/chat/completions",
        "https://openrouter.ai/api/v1/chat/completions",
    ]
    with sqlite3.connect(verified_settings.quota_database) as db:
        rows = db.execute(
            "SELECT logical_request_id, request_id, target_id FROM reservations"
        ).fetchall()
    assert len(rows) == 2 and rows[0][0] == rows[1][0]
    assert rows[0][1] != rows[1][1] and {row[2] for row in rows} == {"g-one", "o-one"}


@pytest.mark.asyncio
async def test_stream_policy_denial_has_zero_outbound_calls(registry_data, verified_settings):
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    model["upstream_capabilities"]["streaming"] = True
    registry_data["verification_evidence"][-1]["free_tier_verified"] = False
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        stream_transport=httpx.MockTransport(
            lambda request: calls.append(request) or httpx.Response(500)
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
                "stream": True,
            },
        )
    assert response.status_code == 403 and calls == []


@pytest.mark.asyncio
async def test_gemini_text_stream_uses_official_endpoint_once(registry_data, verified_settings):
    model = registry_data["models"][2]
    model["upstream_capabilities"]["streaming"] = True
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def respond(request):
        calls.append(
            (str(request.url), request.headers["authorization"], json.loads(request.content))
        )
        content = (
            event(chunk({"role": "assistant", "content": "Hi"}))
            + event(chunk({}, "stop"))
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-gemini",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        result = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
                "stream": True,
            },
        )
    assert result.status_code == 200 and "data: [DONE]" in result.text
    assert (
        len(calls) == 1
        and calls[0][0]
        == "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert calls[0][1] == "Bearer synthetic-gemini" and calls[0][2]["model"] == "gemini-test-model"
