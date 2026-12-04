import json

import httpx
import pytest

from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider


@pytest.fixture
def request_and_target():
    return (
        CompletionRequest(
            model="alias",
            messages=[{"role": "user", "content": "Hi"}],
            max_tokens=16,
            temperature=0.5,
        ),
        RoutingTarget("groq", "alias", "acct", None, "cred", (), "TEST_KEY"),
    )


def successful_response(include_usage=True):
    data = {
        "id": "chatcmpl-upstream",
        "created": 123,
        "model": "openai/gpt-oss-20b",
        "object": "chat.completion",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "hello"},
                "finish_reason": "stop",
            }
        ],
    }
    if include_usage:
        data["usage"] = {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10}
    return data


@pytest.mark.asyncio
async def test_real_litellm_path_single_transport_call(request_and_target):
    captured = []

    def respond(request):
        captured.append(request)
        return httpx.Response(200, json=successful_response())

    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, httpx.MockTransport(respond))
    result = await adapter.complete(*request_and_target, "synthetic-provider-secret")
    assert result.content == "hello"
    assert result.usage.total_tokens == 10
    assert len(captured) == 1
    sent = captured[0]
    assert str(sent.url) == "https://api.groq.com/openai/v1/chat/completions"
    assert sent.headers["authorization"] == "Bearer synthetic-provider-secret"
    body = json.loads(sent.content)
    assert body["model"] == "openai/gpt-oss-20b"
    assert body["max_tokens"] == 16
    assert body["temperature"] == 0.5
    assert set(body) <= {
        "model",
        "messages",
        "max_tokens",
        "temperature",
        "stream",
        "include_reasoning",
    }
    assert body["include_reasoning"] is False


@pytest.mark.asyncio
async def test_real_litellm_path_does_not_invent_usage(request_and_target):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json=successful_response(False))
    )
    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, transport)
    assert (await adapter.complete(*request_and_target, "synthetic-secret")).usage is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "condition,expected",
    [
        ("connect", ProviderUnavailableError),
        ("read", ProviderUnavailableError),
        ("timeout", ProviderTimeoutError),
        ("rate", ProviderRateLimitError),
        ("auth", ProviderAuthenticationError),
        ("unavailable", ProviderUnavailableError),
    ],
)
async def test_real_litellm_failure_never_retries(request_and_target, condition, expected):
    calls = []

    def respond(request):
        calls.append(request)
        if condition == "connect":
            raise httpx.ConnectError("sensitive-upstream-exception", request=request)
        if condition == "timeout":
            raise httpx.ReadTimeout("sensitive-upstream-exception", request=request)
        if condition == "read":
            raise httpx.ReadError("connection closed after request", request=request)
        return httpx.Response(
            {"rate": 429, "auth": 401, "unavailable": 503}[condition],
            json={"error": {"message": "sensitive-upstream-exception", "type": "error"}},
        )

    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, httpx.MockTransport(respond))
    with pytest.raises(expected) as exc:
        await adapter.complete(*request_and_target, "synthetic-provider-secret")
    assert len(calls) == 1
    assert "sensitive" not in str(exc.value)
    assert "secret" not in str(exc.value)


@pytest.mark.asyncio
async def test_adapter_missing_usage_and_malformed_response(monkeypatch, request_and_target):
    import litellm

    async def no_usage(**kwargs):
        return successful_response(include_usage=False)

    monkeypatch.setattr(litellm, "acompletion", no_usage)
    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0)
    assert (await adapter.complete(*request_and_target, "synthetic-secret")).usage is None

    async def malformed(**kwargs):
        return {"choices": []}

    monkeypatch.setattr(litellm, "acompletion", malformed)
    with pytest.raises(ProviderResponseError):
        await adapter.complete(*request_and_target, "synthetic-secret")


@pytest.mark.asyncio
async def test_real_transport_rejects_malformed_response(request_and_target):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": []}))
    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, transport)
    with pytest.raises(ProviderResponseError):
        await adapter.complete(*request_and_target, "synthetic-secret")


@pytest.mark.asyncio
async def test_real_transport_preserves_safe_retry_after(request_and_target):
    def respond(request):
        return httpx.Response(
            429, headers={"retry-after": "8"}, json={"error": {"message": "rate limit"}}
        )

    adapter = LiteLLMProvider("groq/openai/gpt-oss-20b", 3.0, httpx.MockTransport(respond))
    with pytest.raises(ProviderRateLimitError) as exc:
        await adapter.complete(*request_and_target, "synthetic-secret")
    assert exc.value.retry_after == 8


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "message, finish, accepted",
    [
        ({"role": "assistant", "content": "", "reasoning": "synthetic"}, "length", True),
        ({"role": "assistant", "reasoning": "synthetic"}, "length", True),
        ({"role": "assistant", "content": ""}, "stop", False),
        ({"role": "assistant"}, "stop", False),
    ],
)
async def test_reasoning_truncation_is_a_completed_response(
    request_and_target, message, finish, accepted
):
    data = successful_response()
    data["choices"][0].update(message=message, finish_reason=finish)
    adapter = LiteLLMProvider(
        "groq/openai/gpt-oss-20b",
        3.0,
        httpx.MockTransport(lambda _: httpx.Response(200, json=data)),
    )
    if accepted:
        result = await adapter.complete(*request_and_target, "synthetic-secret")
        assert result.finish_reason == "length" and not result.content
        assert result.usage.total_tokens == 10
    else:
        with pytest.raises(ProviderResponseError):
            await adapter.complete(*request_and_target, "synthetic-secret")


def test_transport_message_comparison_is_narrow():
    from zerocost_gateway.providers.litellm_adapter import _canonical_messages as canon

    call = [{"id": "c", "type": "function", "function": {"name": "f", "arguments": "{}"}}]
    with_null = [{"role": "assistant", "tool_calls": call, "content": None}]
    absent = [{"role": "assistant", "tool_calls": call}]
    assert canon(with_null) == canon(absent)
    # Anything else must still match exactly.
    assert canon([{"role": "assistant", "tool_calls": call, "content": ""}]) != canon(absent)
    assert canon([{"role": "assistant", "content": None}]) != canon([{"role": "assistant"}])
    assert canon([{"role": "user", "content": None}]) != canon([{"role": "user"}])
    other = [{"id": "d", "type": "function", "function": {"name": "f", "arguments": "{}"}}]
    assert canon([{"role": "assistant", "tool_calls": other}]) != canon(absent)
    assert canon(absent + [{"role": "tool", "tool_call_id": "c", "content": "x"}]) != canon(absent)
    assert canon("not-a-list") is None
