import copy
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI
from pydantic import SecretStr

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import HTTPProvider

TOOL = {"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}
USAGE = {"promptTokenCount": 30, "candidatesTokenCount": 5, "totalTokenCount": 35}
FIRST = {
    "functionCall": {"name": "lookup", "args": {"city": "Nice"}, "id": "native-1"},
    "thoughtSignature": "synthetic-signature-one",
}
SECOND = {"functionCall": {"name": "lookup", "args": {"city": "Paris"}, "id": "native-2"}}


def native(parts):
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": "STOP"}],
        "usageMetadata": USAGE,
    }


def setup(registry_data, settings, responder):
    model = registry_data["models"][2]
    dimensions = {"tool_calling": True, "tool_history": True, "multiple_tool_calls": True}
    model["gemini_signature_policy"] = "required"
    model["upstream_capabilities"].update(dimensions)
    model["gateway_capabilities"] = {"text_generation": True, **dimensions}
    second = copy.deepcopy(registry_data["targets"][2])
    second.update(id="m-two", public_model_alias="m-two")
    registry_data["targets"].append(second)
    registry = Registry(GatewayConfig.model_validate(registry_data))
    transport = httpx.MockTransport(responder)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-gemini-secret",
        registry,
        lambda target, model: HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        ),
    )
    return create_app(settings, service), service


@pytest.mark.asyncio
async def test_openai_gemini_two_turn_signature_roundtrip(registry_data, verified_settings):
    outbound = []

    def respond(request):
        outbound.append(
            (str(request.url), request.headers["x-goog-api-key"], json.loads(request.content))
        )
        return httpx.Response(
            200, json=native([FIRST] if len(outbound) == 1 else [{"text": "Nice is sunny."}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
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
                model="m-one", messages=messages, tools=[TOOL], max_tokens=16
            )
            message = first.choices[0].message
            assert message.tool_calls[0].function.name == "lookup"
            assert first.usage.total_tokens == 35
            assert "synthetic-signature-one" not in message.model_dump_json()
            messages.append(message.model_dump(exclude_none=True))
            messages.append(
                {"role": "tool", "tool_call_id": message.tool_calls[0].id, "content": "sunny"}
            )
            final = await client.chat.completions.create(
                model=first.model, messages=messages, tools=[TOOL], max_tokens=16
            )
            assert final.choices[0].message.content == "Nice is sunny."
    assert len(outbound) == 2
    assert (
        outbound[0][0]
        == "https://generativelanguage.googleapis.com/v1beta/models/gemini-test-model:generateContent"
    )
    assert all(row[1] == "synthetic-gemini-secret" for row in outbound)
    assert all("synthetic-gemini-secret" not in json.dumps(row[2]) for row in outbound)
    contents = outbound[1][2]["contents"]
    assert contents[1] == {"role": "model", "parts": [FIRST]}
    assert contents[2] == {
        "role": "user",
        "parts": [
            {
                "functionResponse": {
                    "name": "lookup",
                    "id": "native-1",
                    "response": {"result": "sunny"},
                }
            }
        ],
    }
    with sqlite3.connect(verified_settings.quota_database) as db:
        rows = db.execute("SELECT id,state FROM reservations ORDER BY created").fetchall()
        assert len(rows) == 2 and len({row[0] for row in rows}) == 2
        assert all(row[1] == "COMMITTED" for row in rows)
        demand = db.execute(
            "SELECT reserved FROM entries WHERE reservation_id=? AND limit_id=?",
            (rows[1][0], "gemini-scope-tokens"),
        ).fetchone()[0]
        assert demand >= len(
            json.dumps(outbound[1][2], ensure_ascii=False, separators=(",", ":")).encode()
        )
        assert b"synthetic-signature-one" not in Path(verified_settings.quota_database).read_bytes()


@pytest.mark.asyncio
async def test_gemini_binding_rejects_tampering_and_cross_target(registry_data, verified_settings):
    outbound = []

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(200, json=native([FIRST] if len(outbound) == 1 else [{"text": "ok"}]))

    app, _ = setup(registry_data, verified_settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    base = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=base)
        assert first.status_code == 200
        assistant = first.json()["choices"][0]["message"]
        valid = copy.deepcopy(base)
        valid["messages"].extend(
            [
                assistant,
                {
                    "role": "tool",
                    "tool_call_id": assistant["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        mutations = []
        changed = copy.deepcopy(valid)
        changed["messages"][1]["tool_calls"][0]["function"]["arguments"] = '{"city":"Paris"}'
        mutations.append(changed)
        changed = copy.deepcopy(valid)
        changed["messages"][0]["content"] = "other conversation"
        mutations.append(changed)
        changed = copy.deepcopy(valid)
        changed["model"] = "m-two"
        mutations.append(changed)
        changed = copy.deepcopy(valid)
        changed["model"] = "o-one"
        mutations.append(changed)
        for changed in mutations:
            response = await client.post("/v1/chat/completions", headers=headers, json=changed)
            assert response.status_code == 400
            assert len(outbound) == 1
        verified_settings.gateway_api_key = SecretStr("gateway-key-rotated")
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-key-rotated"},
            json=valid,
        )
        assert response.status_code == 400 and len(outbound) == 1
        verified_settings.gateway_api_key = SecretStr("gateway-test-secret")
        response = await client.post("/v1/chat/completions", headers=headers, json=valid)
        assert response.status_code == 200 and len(outbound) == 2


@pytest.mark.asyncio
async def test_parallel_same_function_and_sequential_turns_preserve_native_order(
    registry_data, verified_settings
):
    outbound = []
    third = {
        "functionCall": {"name": "lookup", "args": {"city": "Lyon"}},
        "thoughtSignature": "synthetic-signature-two",
    }

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200,
            json=native(
                [FIRST, SECOND]
                if len(outbound) == 1
                else [third]
                if len(outbound) == 2
                else [{"text": "complete"}]
            ),
        )

    app, _ = setup(registry_data, verified_settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        ids = [call["id"] for call in message["tool_calls"]]
        payload["messages"].extend(
            [
                message,
                {"role": "tool", "tool_call_id": ids[1], "content": "Paris result"},
                {"role": "tool", "tool_call_id": ids[0], "content": "Nice result"},
            ]
        )
        second = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert second.status_code == 200
        assert outbound[1]["contents"][1]["parts"] == [FIRST, SECOND]
        responses = outbound[1]["contents"][2]["parts"]
        assert responses == [
            {
                "functionResponse": {
                    "name": "lookup",
                    "id": "native-1",
                    "response": {"result": "Nice result"},
                }
            },
            {
                "functionResponse": {
                    "name": "lookup",
                    "id": "native-2",
                    "response": {"result": "Paris result"},
                }
            },
        ]
        message2 = second.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message2,
                {
                    "role": "tool",
                    "tool_call_id": message2["tool_calls"][0]["id"],
                    "content": "Lyon result",
                },
            ]
        )
        final = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert (
            final.status_code == 200
            and final.json()["choices"][0]["message"]["content"] == "complete"
        )
        assert outbound[2]["contents"][1]["parts"] == [FIRST, SECOND]
        assert outbound[2]["contents"][3]["parts"] == [third]
        assert outbound[2]["contents"][4]["parts"][0]["functionResponse"]["response"] == {
            "result": "Lyon result"
        }
    assert len(outbound) == 3


@pytest.mark.asyncio
async def test_langchain_gemini_tool_workflow(registry_data, verified_settings, monkeypatch):
    pytest.importorskip("langchain_openai")
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_openai import ChatOpenAI

    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    outbound = []

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200, json=native([FIRST] if len(outbound) == 1 else [{"text": "sunny"}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        llm = ChatOpenAI(
            model="m-one",
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_async_client=http,
            max_retries=0,
            max_tokens=16,
        ).bind_tools([TOOL])
        messages = [HumanMessage(content="Weather?")]
        first = await llm.ainvoke(messages)
        assert first.tool_calls[0]["name"] == "lookup"
        messages.extend(
            [first, ToolMessage(content="sunny", tool_call_id=first.tool_calls[0]["id"])]
        )
        final = await llm.ainvoke(messages)
        assert final.content == "sunny"
    assert len(outbound) == 2 and outbound[1]["contents"][1]["parts"] == [FIRST]


@pytest.mark.asyncio
async def test_missing_signature_fails_without_retry_or_leak(
    registry_data, verified_settings, caplog
):
    outbound = []

    def respond(request):
        outbound.append(1)
        return httpx.Response(
            200, json=native([{"functionCall": {"name": "lookup", "args": {"city": "Nice"}}}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    caplog.set_level("INFO", logger="zerocost_gateway.requests")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "sensitive-prompt"}],
                "tools": [TOOL],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 502 and len(outbound) == 1
    assert "sensitive-prompt" not in caplog.text and "synthetic-gemini-secret" not in caplog.text
    assert "synthetic-gemini-secret" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("denial", ["expired_state", "restart", "quota", "expired_evidence"])
async def test_continuation_denials_never_dispatch_again(registry_data, verified_settings, denial):
    from datetime import datetime, timedelta, timezone

    from zerocost_gateway.providers.gemini_continuation import ContinuationStore

    if denial == "quota":
        for limit in registry_data["quota_limits"]:
            if limit["id"] == "gemini-scope-requests":
                limit["capacity"] = 1
    outbound = []

    def respond(request):
        outbound.append(1)
        return httpx.Response(200, json=native([FIRST]))

    app, service = setup(registry_data, verified_settings, respond)
    now = [1.0]
    service.continuations = ContinuationStore(ttl=2, clock=lambda: now[0])
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        if denial == "expired_state":
            now[0] = 3.0
        elif denial == "restart":
            service.continuations = ContinuationStore()
        elif denial == "expired_evidence":
            past = datetime.now(timezone.utc) - timedelta(minutes=1)
            registry_data["verification_evidence"][2]["expires_at"] = past.isoformat()
            service.registry = Registry(GatewayConfig.model_validate(registry_data))
        result = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert (
        result.status_code
        == {"expired_state": 400, "restart": 400, "quota": 429, "expired_evidence": 403}[denial]
    )
    assert len(outbound) == 1


@pytest.mark.asyncio
async def test_parallel_same_name_without_native_ids_keeps_call_order(
    registry_data, verified_settings
):
    first = {
        "functionCall": {"name": "lookup", "args": {"city": "Nice"}},
        "thoughtSignature": "synthetic-signature",
    }
    second = {"functionCall": {"name": "lookup", "args": {"city": "Paris"}}}
    outbound = []

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200, json=native([first, second] if len(outbound) == 1 else [{"text": "ok"}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Hi"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    headers = {"Authorization": "Bearer gateway-test-secret"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert response.status_code == 200
        message = response.json()["choices"][0]["message"]
        one, two = [call["id"] for call in message["tool_calls"]]
        payload["messages"].extend(
            [
                message,
                {"role": "tool", "tool_call_id": two, "content": "Paris"},
                {"role": "tool", "tool_call_id": one, "content": "Nice"},
            ]
        )
        result = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert result.status_code == 200 and len(outbound) == 2
    assert outbound[1]["contents"][1]["parts"] == [first, second]
    responses = outbound[1]["contents"][2]["parts"]
    assert [item["functionResponse"]["response"]["result"] for item in responses] == [
        "Nice",
        "Paris",
    ]
    assert all("id" not in item["functionResponse"] for item in responses)


@pytest.mark.asyncio
async def test_virtual_initial_request_pins_physical_gemini_for_continuation(
    registry_data, verified_settings
):
    for target in registry_data["targets"]:
        target["priority"] = 100 if target["id"] == "m-one" else 1
    registry_data["routing_profiles"] = [
        {"id": "agent-profile", "strategy": "balanced", "weights": {"priority": 1}}
    ]
    registry_data["virtual_models"] = [
        {
            "id": "agent-free",
            "routing_profile_id": "agent-profile",
            "target_ids": ["m-one", "o-one"],
            "enabled": True,
        }
    ]
    outbound = []

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200, json=native([FIRST] if len(outbound) == 1 else [{"text": "sunny"}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "agent-free",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200 and first.json()["model"] == "m-one"
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        denied = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert denied.status_code == 400 and len(outbound) == 1
        payload["model"] = first.json()["model"]
        final = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert final.status_code == 200 and len(outbound) == 2


@pytest.mark.asyncio
async def test_storage_capacity_denies_before_another_provider_call(
    registry_data, verified_settings
):
    from zerocost_gateway.providers.gemini_continuation import ContinuationStore

    calls = []

    def respond(request):
        calls.append(1)
        return httpx.Response(200, json=native([FIRST]))

    app, service = setup(registry_data, verified_settings, respond)
    service.continuations = ContinuationStore(max_entries=1)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        blocked = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert (
        blocked.status_code == 400 and blocked.json()["error"]["code"] == "continuation_unavailable"
    )
    assert len(calls) == 1 and not service.continuations._slots


@pytest.mark.asyncio
async def test_signed_native_parts_preserve_order_and_stay_out_of_public_output(
    registry_data, verified_settings, caplog
):
    parts = [
        {
            "text": "synthetic reasoning",
            "thought": True,
            "thoughtSignature": "synthetic-private-thought",
        },
        {"text": "Checking. "},
        {**FIRST, "partMetadata": {"opaque": "synthetic-private-metadata"}},
    ]
    outbound = []

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(200, json=native(parts if len(outbound) == 1 else [{"text": "done"}]))

    app, _ = setup(registry_data, verified_settings, respond)
    caplog.set_level("INFO", logger="zerocost_gateway.requests")
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200 and "synthetic-private" not in first.text
        message = first.json()["choices"][0]["message"]
        assert message["content"] == "Checking. "
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        follow = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert follow.status_code == 200 and outbound[1]["contents"][1]["parts"] == parts
    assert "synthetic-private" not in caplog.text and "synthetic-gemini-secret" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "signature", ["skip_thought_signature_validator", "context_engineering_is_the_way_to_go"]
)
async def test_signature_bypass_values_are_never_forwarded(
    registry_data, verified_settings, signature
):
    calls = []

    def respond(request):
        calls.append(1)
        return httpx.Response(200, json=native([{**FIRST, "thoughtSignature": signature}]))

    app, _ = setup(registry_data, verified_settings, respond)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 502 and len(calls) == 1
    assert signature not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "metadata, expected_usage",
    [
        (
            {
                "promptTokenCount": 30,
                "candidatesTokenCount": 5,
                "thoughtsTokenCount": 4,
                "totalTokenCount": 39,
            },
            {"prompt_tokens": 30, "completion_tokens": 9, "total_tokens": 39},
        ),
        (
            {
                "promptTokenCount": 30,
                "candidatesTokenCount": 5,
                "toolUsePromptTokenCount": 3,
                "totalTokenCount": 38,
            },
            None,
        ),
        ({"promptTokenCount": 30}, None),
    ],
)
async def test_native_usage_is_never_fabricated(
    registry_data, verified_settings, metadata, expected_usage
):
    def respond(request):
        value = native([FIRST])
        value["usageMetadata"] = metadata
        return httpx.Response(200, json=value)

    app, _ = setup(registry_data, verified_settings, respond)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 200 and response.json()["usage"] == expected_usage


@pytest.mark.asyncio
async def test_gemini_tool_streaming_remains_disabled(registry_data, verified_settings):
    calls = []
    app, service = setup(
        registry_data, verified_settings, lambda request: calls.append(1) or httpx.Response(500)
    )
    model = registry_data["models"][2]
    for key in ("upstream_capabilities", "gateway_capabilities"):
        model[key]["streaming"] = True
        model[key]["tool_call_streaming"] = True
    service.registry = Registry(GatewayConfig.model_validate(registry_data))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
                "stream": True,
            },
        )
    assert response.status_code == 400 and calls == []


@pytest.mark.asyncio
async def test_metadata_expiry_after_reservation_stops_dispatch(
    registry_data, verified_settings, monkeypatch
):
    from zerocost_gateway.providers.gemini_continuation import ContinuationStore

    calls = []

    def respond(request):
        calls.append(1)
        return httpx.Response(200, json=native([FIRST]))

    app, service = setup(registry_data, verified_settings, respond)
    now = [1.0]
    service.continuations = ContinuationStore(ttl=2, clock=lambda: now[0])
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        repository = service._get_quota_manager().repository
        dispatch = repository.dispatch

        def expire_after_dispatch(*args, **kwargs):
            value = dispatch(*args, **kwargs)
            now[0] = 3.0
            return value

        monkeypatch.setattr(repository, "dispatch", expire_after_dispatch)
        denied = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert (
        denied.status_code == 400 and denied.json()["error"]["code"] == "continuation_unavailable"
    )
    assert len(calls) == 1 and not service.continuations._slots


@pytest.mark.asyncio
async def test_explicit_optional_signature_policy_preserves_unsigned_native_calls(
    registry_data, verified_settings
):
    outbound = []
    unsigned = {"functionCall": {"name": "lookup", "args": {"city": "Nice"}}}

    def respond(request):
        outbound.append(json.loads(request.content))
        return httpx.Response(
            200, json=native([unsigned] if len(outbound) == 1 else [{"text": "done"}])
        )

    app, service = setup(registry_data, verified_settings, respond)
    registry_data["models"][2]["gemini_signature_policy"] = "optional"
    service.registry = Registry(GatewayConfig.model_validate(registry_data))
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Weather?"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        final = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert final.status_code == 200 and len(outbound) == 2
    assert outbound[1]["contents"][1]["parts"] == [unsigned]


@pytest.mark.asyncio
async def test_signed_gemini_text_turn_is_preserved_in_followup(registry_data, verified_settings):
    seen = []
    signed_text = {"text": "First answer", "thoughtSignature": "synthetic-text-signature"}

    def respond(request):
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json=native([signed_text] if len(seen) == 1 else [{"text": "Second answer"}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {"model": "m-one", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200 and "synthetic-text-signature" not in first.text
        payload["messages"].extend(
            [first.json()["choices"][0]["message"], {"role": "user", "content": "Follow up"}]
        )
        second = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert second.status_code == 200 and len(seen) == 2
    assert seen[1]["contents"][1] == {"role": "model", "parts": [signed_text]}


@pytest.mark.asyncio
async def test_repeated_identical_native_text_response_succeeds(registry_data, verified_settings):
    parts = [{"text": "Same answer", "thoughtSignature": "synthetic-signature"}]
    app, service = setup(
        registry_data, verified_settings, lambda _: httpx.Response(200, json=native(parts))
    )
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {"model": "m-one", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 16}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        second = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["choices"][0]["message"] == second.json()["choices"][0]["message"]
    assert not service.continuations._slots
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert (
            db.execute("SELECT count(*) FROM reservations WHERE state='COMMITTED'").fetchone()[0]
            == 2
        )


@pytest.mark.asyncio
async def test_native_rate_limit_is_single_attempt_and_releases_store_slot(
    registry_data, verified_settings
):
    seen = []

    def respond(request):
        seen.append(1)
        return httpx.Response(429, headers={"retry-after": "3"})

    app, service = setup(registry_data, verified_settings, respond)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        result = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
            },
        )
    assert result.status_code == 429 and result.headers["retry-after"] == "3"
    assert len(seen) == 1 and not service.continuations._slots


@pytest.mark.asyncio
async def test_missing_native_signature_never_triggers_virtual_fallback(
    registry_data, verified_settings
):
    for target in registry_data["targets"]:
        target["priority"] = 100 if target["id"] == "m-one" else 1
    registry_data["routing_profiles"] = [
        {
            "id": "agent-profile",
            "strategy": "balanced",
            "weights": {"priority": 1},
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["m-one", "o-one"]],
        }
    ]
    registry_data["virtual_models"] = [
        {
            "id": "agent-free",
            "routing_profile_id": "agent-profile",
            "target_ids": ["m-one", "o-one"],
            "enabled": True,
        }
    ]
    seen = []

    def respond(request):
        seen.append(str(request.url))
        return httpx.Response(
            200, json=native([{"functionCall": {"name": "lookup", "args": {"city": "Nice"}}}])
        )

    app, _ = setup(registry_data, verified_settings, respond)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "agent-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "tools": [TOOL],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 502 and len(seen) == 1
    assert seen[0].endswith("/models/gemini-test-model:generateContent")


@pytest.mark.asyncio
async def test_forwarded_native_metadata_obeys_request_size_limit(registry_data, verified_settings):
    settings = verified_settings.model_copy(update={"max_request_bytes": 1024})
    seen = []

    def respond(request):
        seen.append(1)
        return httpx.Response(200, json=native([{**FIRST, "thoughtSignature": "s" * 3000}]))

    app, _ = setup(registry_data, settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}
    payload = {
        "model": "m-one",
        "messages": [{"role": "user", "content": "Hi"}],
        "tools": [TOOL],
        "max_tokens": 16,
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        first = await client.post("/v1/chat/completions", headers=headers, json=payload)
        assert first.status_code == 200
        message = first.json()["choices"][0]["message"]
        payload["messages"].extend(
            [
                message,
                {
                    "role": "tool",
                    "tool_call_id": message["tool_calls"][0]["id"],
                    "content": "sunny",
                },
            ]
        )
        second = await client.post("/v1/chat/completions", headers=headers, json=payload)
    assert (
        second.status_code == 400 and second.json()["error"]["code"] == "continuation_unavailable"
    )
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_clients_sharing_one_gateway_key_cannot_cross_continuations(
    registry_data, verified_settings
):
    """Two applications using one Bearer key keep separate native metadata (M06-V)."""
    import asyncio

    turns = []

    def respond(request):
        body = json.loads(request.content)
        app_name = body["contents"][0]["parts"][0]["text"]
        turns.append((app_name, body))
        if len(body["contents"]) == 1:
            return httpx.Response(
                200,
                json=native(
                    [
                        {
                            "functionCall": {"name": "lookup", "args": {"app": app_name}},
                            "thoughtSignature": f"synthetic-signature-{app_name}",
                        }
                    ]
                ),
            )
        return httpx.Response(200, json=native([{"text": f"done {app_name}"}]))

    app, _ = setup(registry_data, verified_settings, respond)
    headers = {"Authorization": "Bearer gateway-test-secret"}

    def first_payload(name):
        return {
            "model": "m-one",
            "messages": [{"role": "user", "content": name}],
            "tools": [TOOL],
            "max_tokens": 16,
        }

    def continuation(payload, assistant):
        result = copy.deepcopy(payload)
        result["messages"].extend(
            [
                assistant,
                {
                    "role": "tool",
                    "tool_call_id": assistant["tool_calls"][0]["id"],
                    "content": "ok",
                },
            ]
        )
        return result

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        names = [f"app-{index}" for index in range(6)]
        firsts = await asyncio.gather(
            *(
                client.post("/v1/chat/completions", headers=headers, json=first_payload(name))
                for name in names
            )
        )
        assert all(response.status_code == 200 for response in firsts)
        assistants = {
            name: response.json()["choices"][0]["message"]
            for name, response in zip(names, firsts, strict=True)
        }
        calls_after_first_turn = len(turns)

        # Splicing another application's assistant turn onto one's own prefix, or
        # tampering with the call ID, name or content, is denied without dispatch.
        a, b = assistants["app-0"], assistants["app-1"]
        spliced = continuation(first_payload("app-0"), b)
        renamed = copy.deepcopy(a)
        renamed["tool_calls"][0]["id"] = b["tool_calls"][0]["id"]
        wrong_name = copy.deepcopy(a)
        wrong_name["tool_calls"][0]["function"]["name"] = "other"
        with_content = copy.deepcopy(a)
        with_content["content"] = "injected"
        denied = [
            spliced,
            continuation(first_payload("app-0"), renamed),
            continuation(first_payload("app-0"), wrong_name),
            continuation(first_payload("app-0"), with_content),
        ]
        for payload in denied:
            response = await client.post("/v1/chat/completions", headers=headers, json=payload)
            assert response.status_code == 400
            assert response.json()["error"]["code"] == "continuation_unavailable"
        assert len(turns) == calls_after_first_turn

        seconds = await asyncio.gather(
            *(
                client.post(
                    "/v1/chat/completions",
                    headers=headers,
                    json=continuation(first_payload(name), assistants[name]),
                )
                for name in names
            )
        )
        assert all(response.status_code == 200 for response in seconds)
    second_turns = [(name, body) for name, body in turns if len(body["contents"]) > 1]
    assert len(second_turns) == len(names)
    for name, body in second_turns:
        restored = json.dumps(body["contents"][1])
        assert f"synthetic-signature-{name}" in restored
        assert all(
            f"synthetic-signature-{other}" not in json.dumps(body)
            for other in names
            if other != name
        )
