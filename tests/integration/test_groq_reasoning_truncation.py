"""M06-V regression: a GPT-OSS response truncated during reasoning is a completed response.

Groq returns GPT-OSS reasoning in ``message.reasoning``; with a small ``max_tokens`` the
whole output budget can be spent on reasoning, leaving empty visible content and
``finish_reason: "length"``. Such a response is billed upstream and carries usage, so it
must be returned and reconciled (COMMITTED), not turned into an ambiguous UNKNOWN failure.
All upstreams here are mocked; credentials are synthetic.
"""

import json
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider


def groq_reasoning_response(message, finish="length"):
    return {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion",
        "created": 1764000000,
        "model": "openai/gpt-oss-20b",
        "choices": [{"index": 0, "message": message, "logprobs": None, "finish_reason": finish}],
        "usage": {
            "queue_time": 0.01,
            "prompt_tokens": 75,
            "prompt_time": 0.01,
            "completion_tokens": 16,
            "completion_time": 0.02,
            "total_tokens": 91,
            "total_time": 0.03,
            "completion_tokens_details": {"reasoning_tokens": 16},
        },
        "usage_breakdown": None,
        "system_fingerprint": "fp_synthetic",
        "x_groq": {"id": "req_synthetic"},
        "service_tier": "on_demand",
    }


def build(registry_data, verified_settings, upstream):
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def reply(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json=upstream)

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-groq",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
    )
    return create_app(verified_settings, service), calls


def reservations(settings):
    with sqlite3.connect(settings.quota_database) as db:
        rows = db.execute("SELECT id, state, inflight FROM reservations").fetchall()
        consumed = db.execute(
            "SELECT limit_id, consumed FROM entries WHERE consumed IS NOT NULL"
        ).fetchall()
    return rows, dict(consumed)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message",
    [
        {"role": "assistant", "content": "", "reasoning": "The user says hello. We"},
        {"role": "assistant", "reasoning": "The user says hello. We"},
    ],
    ids=["empty-content", "absent-content"],
)
async def test_reasoning_truncated_response_is_returned_and_committed(
    registry_data, verified_settings, message
):
    app, calls = build(registry_data, verified_settings, groq_reasoning_response(message))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        async with AsyncOpenAI(
            api_key="gateway-test-secret", base_url="http://local/v1", http_client=http
        ) as client:
            response = await client.chat.completions.create(
                model="g-one", messages=[{"role": "user", "content": "Say hello."}], max_tokens=16
            )
    assert len(calls) == 1 and calls[0]["max_tokens"] == 16
    choice = response.choices[0]
    assert choice.finish_reason == "length" and not choice.message.content
    assert response.model == "g-one" and response.usage.total_tokens == 91
    # Upstream reasoning text is never forwarded to the client.
    assert "reasoning" not in response.model_dump_json()
    rows, consumed = reservations(verified_settings)
    assert [(row[1], row[2]) for row in rows] == [("COMMITTED", 0)]
    assert 91 in consumed.values()


@pytest.mark.asyncio
async def test_empty_response_without_length_truncation_still_fails_closed(
    registry_data, verified_settings
):
    upstream = groq_reasoning_response({"role": "assistant", "content": ""}, finish="stop")
    app, calls = build(registry_data, verified_settings, upstream)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={"model": "g-one", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert len(calls) == 1
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "provider_response"
    rows, _ = reservations(verified_settings)
    # A completed-but-rejected response is UNKNOWN and not in flight.
    assert [(row[1], row[2]) for row in rows] == [("UNKNOWN", 0)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, body, code, inflight, cooldown",
    [
        (401, {"error": {"message": "synthetic"}}, "provider_authentication", 0, False),
        (429, {"error": {"message": "synthetic"}}, "provider_rate_limit", 0, True),
        (400, {"error": {"message": "synthetic"}}, "provider_unavailable", 1, False),
        (404, {"error": {"message": "synthetic"}}, "provider_unavailable", 1, False),
        (500, {"error": {"message": "synthetic"}}, "provider_unavailable", 1, False),
        (200, {"choices": []}, "provider_response", 0, False),
    ],
)
async def test_read_only_triage_signals_for_unknown_reservations(
    registry_data, verified_settings, status, body, code, inflight, cooldown
):
    """The owner runbook triages an UNKNOWN reservation from `inflight` and cooldowns."""
    registry = Registry(GatewayConfig.model_validate(registry_data))
    headers = {"retry-after": "7"} if status == 429 else {}
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json=body, headers=headers))
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-groq",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={"model": "g-one", "messages": [{"role": "user", "content": "Hi"}]},
        )
    assert response.json()["error"]["code"] == code
    assert "synthetic" not in response.json()["error"]["message"]
    rows, consumed = reservations(verified_settings)
    assert [(row[1], row[2]) for row in rows] == [("UNKNOWN", inflight)] and not consumed
    with sqlite3.connect(verified_settings.quota_database) as db:
        assert bool(db.execute("SELECT count(*) FROM cooldowns").fetchone()[0]) is cooldown
