"""M06-V: gateway-requested upstream usage for Gemini text streams.

Live: a Gemini stream completed (exit 0) but its reservation stayed UNKNOWN because no
usage arrived; the client had not sent ``stream_options``. Google documents
``stream_options.include_usage`` for its OpenAI-compatible endpoint. The gateway now
always asks Gemini for usage, for its own accounting. Usage reaches the client only when
the client asked for it. Usage validation is unchanged. Mocked HTTP and synthetic
credentials only.
"""

import json
import logging

import httpx
import pytest
from openai import APIError
from test_gemini_stream_diagnostics import (
    DONE,
    HEAD,
    TEXT,
    USAGE,
    accounting,
    build,
    chunk,
    consume,
)

AUTH = {"Authorization": "Bearer gateway-test-secret"}
SIGNATURE = "synthetic-opaque-thought-signature"
META = {"google": {"thought_signature": SIGNATURE}}
FINAL = HEAD + chunk({"extra_content": META}, "stop") + chunk(choices=False, usage=USAGE) + DONE


def diagnostics(caplog):
    return [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]


async def raw(app, alias="m-one", **extra):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        return await c.post(
            "/v1/chat/completions",
            headers=AUTH,
            json={
                "model": alias,
                "messages": [{"role": "user", "content": "Say hello."}],
                "max_tokens": 64,
                "stream": True,
                **extra,
            },
        )


@pytest.mark.asyncio
async def test_gemini_outbound_body_always_requests_usage(registry_data, verified_settings):
    app, calls = build(registry_data, verified_settings, FINAL)
    response = await raw(app)
    assert response.status_code == 200 and len(calls) == 1
    assert calls[0] == {
        "model": "gemini-test-model",
        "messages": [{"role": "user", "content": "Say hello."}],
        "max_tokens": 64,
        "stream": True,
        "stream_options": {"include_usage": True},
    }


@pytest.mark.asyncio
async def test_client_without_usage_option_gets_no_usage_but_gateway_commits(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, FINAL)
    response = await raw(app)
    assert TEXT in response.text and response.text.rstrip().endswith("data: [DONE]")
    # The client did not ask: no usage chunk and no provider metadata reach it.
    assert '"usage"' not in response.text and '"choices": []' not in response.text
    assert '"choices":[]' not in response.text
    for leaked in (SIGNATURE, "extra_content", "google"):
        assert leaked not in response.text
    rows, consumed = accounting(verified_settings)
    assert rows == [("COMMITTED", 0)] and 19 in consumed.values()
    assert len(calls) == 1 and not diagnostics(caplog)


@pytest.mark.asyncio
@pytest.mark.parametrize("include_usage", [False, True], ids=["sdk-plain", "sdk-include-usage"])
async def test_openai_sdk_completes_with_exact_accounting(
    registry_data, verified_settings, include_usage
):
    app, calls = build(registry_data, verified_settings, FINAL)
    text, usage = await consume(app, include_usage)
    assert text == TEXT and len(calls) == 1
    assert calls[0]["stream_options"] == {"include_usage": True}
    if include_usage:
        assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (9, 10, 19)
    else:
        assert usage is None
    rows, consumed = accounting(verified_settings)
    assert rows == [("COMMITTED", 0)] and 19 in consumed.values()


@pytest.mark.asyncio
async def test_usage_requested_by_gateway_but_absent_stays_unknown(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, HEAD + chunk({}, "stop") + DONE)
    text, usage = await consume(app, include_usage=False)
    assert text == TEXT and usage is None and len(calls) == 1
    # Nothing is fabricated: the reservation stays UNKNOWN (completed, not inflight).
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 0)] and not consumed
    assert not diagnostics(caplog)


@pytest.mark.asyncio
async def test_usage_requested_by_client_but_absent_still_fails(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, HEAD + chunk({}, "stop") + DONE)
    with pytest.raises(APIError):
        await consume(app, include_usage=True)
    assert len(calls) == 1
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)] and not consumed
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == "missing_usage"


INVALID = [
    (
        "usage-on-every-chunk",
        chunk({"role": "assistant", "content": "Hello!"}, usage=USAGE)
        + chunk({"content": " How can I help you today?"}, "stop", usage=USAGE)
        + DONE,
        "usage_before_finish",
    ),
    (
        "duplicate-terminal-usage",
        HEAD + chunk({}, "stop", usage=USAGE) + chunk(choices=False, usage=USAGE) + DONE,
        "duplicate_usage",
    ),
    (
        "non-integer-usage",
        HEAD + chunk({}, "stop", usage={**USAGE, "total_tokens": 19.0}) + DONE,
        "invalid_usage",
    ),
    (
        "negative-usage",
        HEAD + chunk({}, "stop", usage={**USAGE, "prompt_tokens": -1}) + DONE,
        "invalid_usage",
    ),
    ("usage-not-object", HEAD + chunk({}, "stop", usage=[19]) + DONE, "invalid_usage"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("content, reason", [i[1:] for i in INVALID], ids=[i[0] for i in INVALID])
@pytest.mark.parametrize("include_usage", [False, True], ids=["plain", "include-usage"])
async def test_invalid_usage_is_still_rejected_without_retry(
    registry_data, verified_settings, caplog, content, reason, include_usage
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, content)
    with pytest.raises(APIError):
        await consume(app, include_usage)
    assert len(calls) == 1
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)] and not consumed
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == reason


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "index, provider, alias", [(0, "groq", "g-one"), (3, "openrouter", "o-one")]
)
async def test_other_providers_request_usage_only_when_the_client_asks(
    registry_data, verified_settings, index, provider, alias
):
    content = HEAD + chunk({}, "stop", usage=USAGE) + DONE
    app, calls = build(registry_data, verified_settings, content, index=index, provider=provider)
    plain = await raw(app, alias)
    asked = await raw(app, alias, stream_options={"include_usage": True})
    assert plain.status_code == asked.status_code == 200 and len(calls) == 2
    assert "stream_options" not in calls[0]
    assert calls[1]["stream_options"] == {"include_usage": True}
    rows, _ = accounting(verified_settings)
    assert rows == [("COMMITTED", 0), ("COMMITTED", 0)]
