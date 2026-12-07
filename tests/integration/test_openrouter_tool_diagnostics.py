"""M06-V: OpenRouter tool-calling response variants, accounting and sanitized diagnostics.

Synthetic upstream responses over a mocked HTTP transport; synthetic credentials. The
documented shape follows OpenRouter's API reference example (choice ``index``,
``logprobs``, ``native_finish_reason``; message ``refusal``, ``reasoning``,
``reasoning_details``; tool calls ``{id, type, function}``). Validation stays strict:
the variants that are refused here were refused before this change too.
"""

import json
import logging
import sqlite3

import httpx
import pytest
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import HTTPProvider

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
ARGUMENTS = '{"city":"Nice"}'
CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "lookup_weather", "arguments": ARGUMENTS},
}
REASONING = "synthetic-private-reasoning-text"
REQUEST = {
    "model": "o-one",
    "messages": [{"role": "user", "content": "Use lookup_weather for Nice."}],
    "tools": [TOOL],
    "tool_choice": "auto",
    "max_tokens": 256,
}


def documented(message, finish="tool_calls", usage=None, **choice):
    return {
        "id": "gen-synthetic",
        "object": "chat.completion",
        "created": 1,
        "model": "synthetic/model:free",
        "provider": "Synthetic",
        "choices": [
            {
                "index": 0,
                "logprobs": None,
                "finish_reason": finish,
                "native_finish_reason": finish,
                "message": message,
                **choice,
            }
        ],
        "usage": usage or {"prompt_tokens": 40, "completion_tokens": 20, "total_tokens": 60},
    }


def tool_message(**extra):
    return {"role": "assistant", "content": None, "tool_calls": [CALL], **extra}


def build(registry_data, settings, replies, extra_capabilities=None):
    for model in registry_data["models"]:
        if model["provider_id"] == "openrouter":
            model["gateway_capabilities"] = {
                "text_generation": True,
                "tool_calling": True,
                "tool_history": True,
                **(extra_capabilities or {}),
            }
            model["upstream_capabilities"].update(tool_history=True, **(extra_capabilities or {}))
            model["maximum_output_tokens"] = 256
    registry = Registry(GatewayConfig.model_validate(registry_data))
    bodies, queue = [], list(replies)

    def reply(request):
        bodies.append(json.loads(request.content))
        status, payload = queue.pop(0)
        if isinstance(payload, bytes):
            return httpx.Response(status, content=payload)
        return httpx.Response(status, json=payload)

    transport = httpx.MockTransport(reply)

    def factory(target, model):
        return HTTPProvider(
            target.provider_id, model.external_model_id, 3, target.openrouter_provider, transport
        )

    service = CompletionService(settings, None, lambda _: "synthetic", registry, factory)
    return create_app(settings, service), bodies


def rows(settings):
    with sqlite3.connect(settings.quota_database) as db:
        return db.execute("SELECT state, inflight FROM reservations ORDER BY created").fetchall()


@pytest.mark.asyncio
async def test_documented_tool_shape_two_turn_workflow_and_outbound_body(
    registry_data, verified_settings, caplog
):
    replies = [
        (
            200,
            documented(
                tool_message(refusal=None, reasoning=None),
            ),
        ),
        (
            200,
            documented({"role": "assistant", "content": "Nice is sunny.", "refusal": None}, "stop"),
        ),
    ]
    app, bodies = build(registry_data, verified_settings, replies)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as h:
        async with AsyncOpenAI(
            api_key="gateway-test-secret", base_url="http://l/v1", http_client=h, max_retries=0
        ) as client:
            messages = list(REQUEST["messages"])
            first = await client.chat.completions.create(
                model="o-one", messages=messages, tools=[TOOL], tool_choice="auto", max_tokens=256
            )
            message = first.choices[0].message
            messages += [
                message.model_dump(exclude_none=True),
                {"role": "tool", "tool_call_id": "call-1", "content": "Nice is sunny."},
            ]
            final = await client.chat.completions.create(
                model=first.model,
                messages=messages,
                tools=[TOOL],
                tool_choice="none",
                max_tokens=256,
            )
    assert final.choices[0].message.content == "Nice is sunny."
    assert len(bodies) == 2
    first_body = bodies[0]
    assert first_body["provider"] == {
        "only": first_body["provider"]["only"],
        "allow_fallbacks": False,
        "require_parameters": True,
        "max_price": {"prompt": 0, "completion": 0, "request": 0},
    }
    pinned = next(t["openrouter_provider"] for t in registry_data["targets"] if t["id"] == "o-one")
    assert first_body["provider"]["only"] == [pinned]
    assert first_body["tools"] == [TOOL] and first_body["tool_choice"] == "auto"
    assert first_body["max_tokens"] == 256 and first_body["stream"] is False
    assert "include_reasoning" not in first_body and "reasoning" not in first_body
    assert rows(verified_settings) == [("COMMITTED", 0), ("COMMITTED", 0)]
    assert not [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status, payload, reason, upstream_status, detail, state",
    [
        # Reasoning returned next to tool calls (documented as default output): refused.
        (
            200,
            documented(
                tool_message(
                    reasoning=REASONING,
                    reasoning_details=[{"type": "reasoning.text", "text": REASONING}],
                )
            ),
            "tool_calls_with_provider_metadata",
            200,
            "reasoning,reasoning_details",
            ("UNKNOWN", 0),
        ),
        (
            200,
            documented(tool_message(reasoning_details=[], other_field=REASONING)),
            "tool_calls_with_provider_metadata",
            200,
            "other,reasoning_details",
            ("UNKNOWN", 0),
        ),
        # No endpoint accepted the request (routing constraints): rejected upstream.
        (
            404,
            {"error": {"message": REASONING, "code": 404}},
            "upstream_http_rejection",
            404,
            None,
            ("UNKNOWN", 0),
        ),
        (
            400,
            {"error": {"message": REASONING, "code": 400}},
            "upstream_http_rejection",
            400,
            None,
            ("UNKNOWN", 0),
        ),
        (200, b"{not json " + REASONING.encode(), "malformed_json", 200, None, ("UNKNOWN", 0)),
        (200, {"choices": "x"}, "unsupported_response_schema", 200, None, ("UNKNOWN", 0)),
        (
            200,
            documented(tool_message(), finish="error"),
            "unsupported_finish_reason",
            200,
            "error",
            ("UNKNOWN", 0),
        ),
        (
            200,
            documented(tool_message(), finish="stop"),
            "finish_reason_mismatch",
            200,
            "stop",
            ("UNKNOWN", 0),
        ),
        (
            200,
            documented(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{**CALL, "index": 0}],
                }
            ),
            "invalid_tool_call",
            200,
            "call_unexpected_field",  # H02: sanitized ToolCall rule code
            ("UNKNOWN", 0),
        ),
        (
            200,
            documented(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {**CALL, "function": {"name": "lookup_weather", "arguments": "{"}}
                    ],
                }
            ),
            "invalid_tool_call",
            200,
            "arguments_not_json",  # H02: sanitized ToolCall rule code
            ("UNKNOWN", 0),
        ),
        (
            200,
            documented(
                tool_message(),
                usage={"prompt_tokens": "40", "completion_tokens": 1, "total_tokens": 41},
            ),
            "invalid_usage",
            200,
            None,
            ("UNKNOWN", 0),
        ),
        # Structurally valid but not an allowed tool: refused after usage is reconciled.
        (
            200,
            documented(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {**CALL, "function": {"name": "other_tool", "arguments": ARGUMENTS}}
                    ],
                }
            ),
            "post_check_tool_calls",
            None,
            None,
            ("COMMITTED", 0),
        ),
    ],
)
async def test_failure_classes_accounting_and_sanitized_diagnostics(
    registry_data,
    verified_settings,
    caplog,
    status,
    payload,
    reason,
    upstream_status,
    detail,
    state,
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, bodies = build(registry_data, verified_settings, [(status, payload)])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post("/v1/chat/completions", headers=AUTH, json=REQUEST)
    assert len(bodies) == 1  # exactly one upstream request, no retry or fallback
    assert response.status_code == 502
    assert response.json() == {
        "error": {
            "message": "Provider returned an invalid response.",
            "type": "provider_error",
            "code": "provider_response",
            "param": None,
        }
    }
    assert rows(verified_settings) == [state]
    records = [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]
    assert len(records) == 1 and records[0].levelno == logging.WARNING
    logged = json.loads(records[0].getMessage())
    assert logged["event"] == "provider_response_rejected"
    assert logged["provider"] == "openrouter" and logged["target_id"] == "o-one"
    assert logged["reason"] == reason and logged["upstream_status"] == upstream_status
    assert logged["detail"] == detail
    assert logged["accounting"] == ("committed" if state[0] == "COMMITTED" else "unknown")
    text = records[0].getMessage() + response.text
    for leaked in (REASONING, "Nice", "synthetic", "gateway-test-secret", "Bearer", "city"):
        assert leaked not in text


def test_diagnostics_reach_stderr_under_the_uvicorn_logging_configuration():
    import subprocess
    import sys

    code = (
        "import logging.config, uvicorn.config;"
        "logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG);"
        "import zerocost_gateway.core.service as s;"
        "s.diagnostics.warning('diagnostic-probe')"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True
    )
    assert "diagnostic-probe" in result.stderr


def test_provider_response_error_fields_are_sanitized():
    from zerocost_gateway.domain.errors import ProviderResponseError

    error = ProviderResponseError("not-a-reason", 999, "Bearer sk-secret")
    assert (error.reason, error.upstream_status, error.detail) == ("unspecified", None, None)
    assert ProviderResponseError("malformed_json", True).upstream_status is None
    assert ProviderResponseError("invalid_tool_call", detail="x" * 97).detail is None
    assert ProviderResponseError("invalid_tool_call", detail="reasoning,other").detail == (
        "reasoning,other"
    )
    assert error.message == "Provider returned an invalid response."


@pytest.mark.asyncio
async def test_litellm_groq_path_carries_the_same_reasons():
    from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
    from zerocost_gateway.domain.errors import ProviderResponseError
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

    body = documented(tool_message(reasoning=REASONING))
    adapter = LiteLLMProvider(
        "groq/openai/gpt-oss-20b",
        3,
        httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
    )
    request = CompletionRequest.model_validate(
        {**REQUEST, "model": "alias", "max_tokens": 16, "tool_choice": "auto"}
    )
    target = RoutingTarget("groq", "alias", "acct", None, "cred", (), "TEST_KEY")
    with pytest.raises(ProviderResponseError) as exc:
        await adapter.complete(request, target, "synthetic-secret")
    assert exc.value.reason == "tool_calls_with_provider_metadata"
    assert exc.value.detail == "reasoning" and exc.value.upstream_status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool_choice",
    [
        "auto",
        "none",
        "required",
        {"type": "function", "function": {"name": "lookup_weather"}},
        None,
    ],
)
async def test_openrouter_tool_choice_is_forwarded_exactly_with_require_parameters(
    registry_data, verified_settings, tool_choice
):
    """No adapter rewrite: OpenRouter does not document a tool_choice default (M06-V §21)."""
    caps = {"required_tool_selection": True, "named_tool_selection": True}
    if tool_choice == "none":
        reply = documented({"role": "assistant", "content": "No tool."}, "stop")
    else:
        reply = documented(tool_message())
    app, bodies = build(registry_data, verified_settings, [(200, reply)], caps)
    request = {k: v for k, v in REQUEST.items() if k != "tool_choice"}
    if tool_choice is not None:
        request["tool_choice"] = tool_choice
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        await c.post("/v1/chat/completions", headers=AUTH, json=request)
    assert len(bodies) == 1
    body = bodies[0]
    assert body["provider"]["require_parameters"] is True
    assert body["provider"]["allow_fallbacks"] is False and len(body["provider"]["only"]) == 1
    if tool_choice is None:
        assert "tool_choice" not in body
    else:
        assert body["tool_choice"] == tool_choice
