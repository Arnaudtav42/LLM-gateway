"""M06-V: Gemini text-stream ``extra_content.google.thought_signature`` compatibility.

Live evidence: a Gemini text stream was rejected with ``unexpected_delta_field`` /
``extra_content``. Google documents ``extra_content.google.thought_signature`` as an
opaque value and states that signatures on non-function-call parts are optional to return.
On text-only Gemini streams the gateway therefore validates and discards exactly that
structure. Every other shape, provider or tool context is still refused. Mocked HTTP,
synthetic credentials and synthetic signatures only.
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

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.streaming import MAX_GEMINI_SIGNATURE_CHARS

SIGNATURE = "synthetic-opaque-thought-signature-c2lnbmF0dXJl"
META = {"google": {"thought_signature": SIGNATURE}}
AUTH = {"Authorization": "Bearer gateway-test-secret"}


def diagnostics(caplog):
    return [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]


async def raw_stream(app, alias="m-one", **extra):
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


VALID = [
    (
        "text-with-metadata",
        chunk({"role": "assistant", "content": TEXT, "extra_content": META})
        + chunk({}, "stop", usage=USAGE)
        + DONE,
    ),
    (
        "metadata-only-empty-text",
        HEAD
        + chunk({"content": "", "extra_content": META})
        + chunk({}, "stop", usage=USAGE)
        + DONE,
    ),
    (
        "metadata-only-no-text",
        HEAD + chunk({"extra_content": META}) + chunk({}, "stop", usage=USAGE) + DONE,
    ),
    (
        "terminal-delta-with-metadata",
        HEAD + chunk({"extra_content": META}, "stop", usage=USAGE) + DONE,
    ),
    (
        "terminal-text-and-metadata-then-usage",
        chunk({"role": "assistant", "content": TEXT, "extra_content": META}, "stop")
        + chunk(choices=False, usage=USAGE)
        + DONE,
    ),
    (
        "null-metadata",
        chunk({"role": "assistant", "content": TEXT, "extra_content": None})
        + chunk({}, "stop", usage=USAGE)
        + DONE,
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [v[1] for v in VALID], ids=[v[0] for v in VALID])
@pytest.mark.parametrize("include_usage", [False, True], ids=["plain", "include-usage"])
async def test_recognized_metadata_completes_in_sdk_and_commits_exact_usage(
    registry_data, verified_settings, caplog, content, include_usage
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, content)
    text, usage = await consume(app, include_usage)
    assert text == TEXT and len(calls) == 1
    if include_usage:
        assert (usage.prompt_tokens, usage.completion_tokens, usage.total_tokens) == (9, 10, 19)
    rows, consumed = accounting(verified_settings)
    assert rows == [("COMMITTED", 0)] and 19 in consumed.values()
    assert not diagnostics(caplog)


@pytest.mark.asyncio
async def test_metadata_never_reaches_the_client(registry_data, verified_settings):
    content = (
        chunk({"role": "assistant", "content": TEXT, "extra_content": META})
        + chunk({"extra_content": META}, "stop", usage=USAGE)
        + DONE
    )
    app, _ = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert response.status_code == 200 and TEXT in response.text
    assert response.text.rstrip().endswith("data: [DONE]")
    for leaked in (SIGNATURE, "extra_content", "thought_signature", "google"):
        assert leaked not in response.text


INVALID = [
    ("extra-content-string", "opaque", "extra_content"),
    ("extra-content-empty", {}, "extra_content"),
    ("extra-content-list", [META], "extra_content"),
    ("extra-sibling-key", {**META, "openai": {}}, "other"),
    ("google-not-object", {"google": SIGNATURE}, "google"),
    ("google-empty", {"google": {}}, "google"),
    ("thought-flag", {"google": {"thought_signature": SIGNATURE, "thought": True}}, "thought"),
    ("thought-only", {"google": {"thought": False}}, "thought"),
    ("parts", {"google": {"thought_signature": SIGNATURE, "parts": []}}, "parts"),
    ("unknown-google-key", {"google": {"thought_signature": SIGNATURE, "x": 1}}, "other"),
    ("signature-int", {"google": {"thought_signature": 7}}, "thought_signature"),
    ("signature-empty", {"google": {"thought_signature": ""}}, "thought_signature"),
    (
        "signature-dummy",
        {"google": {"thought_signature": "skip_thought_signature_validator"}},
        "thought_signature",
    ),
    (
        "signature-oversized",
        {"google": {"thought_signature": "A" * (MAX_GEMINI_SIGNATURE_CHARS + 1)}},
        "thought_signature",
    ),
]


def nested(depth):
    value = SIGNATURE
    for _ in range(depth):
        value = {"x": value}
    return {"google": {"thought_signature": value}}


INVALID.append(("signature-deeply-nested", nested(64), "thought_signature"))


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata, detail", [i[1:] for i in INVALID], ids=[i[0] for i in INVALID])
async def test_unrecognized_metadata_is_refused_with_structural_diagnostics_only(
    registry_data, verified_settings, caplog, metadata, detail
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    content = HEAD + chunk({"content": "", "extra_content": metadata}) + chunk({}, "stop") + DONE
    app, calls = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert len(calls) == 1 and "data: [DONE]" not in response.text
    assert "provider_unavailable" in response.text
    for leaked in (SIGNATURE, "extra_content", "thought_signature"):
        assert leaked not in response.text
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)] and not consumed
    [record] = diagnostics(caplog)
    logged = json.loads(record.getMessage())
    assert (logged["reason"], logged["detail"]) == ("invalid_provider_metadata", detail)
    assert SIGNATURE not in record.getMessage() and "AAAA" not in record.getMessage()


@pytest.mark.asyncio
async def test_oversized_line_is_still_refused_before_metadata_parsing(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    huge = {"google": {"thought_signature": "A" * 2_000_000}}
    content = HEAD + chunk({"extra_content": huge}, "stop", usage=USAGE) + DONE
    app, _ = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert "data: [DONE]" not in response.text
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == "line_too_long"


@pytest.mark.asyncio
async def test_identical_metadata_from_groq_is_still_refused(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    content = (
        chunk({"role": "assistant", "content": TEXT, "extra_content": META})
        + chunk({}, "stop", usage=USAGE)
        + DONE
    )
    app, calls = build(registry_data, verified_settings, content, index=0, provider="groq")
    with pytest.raises(APIError):
        await consume(app, include_usage=False, alias="g-one")
    assert len(calls) == 1
    rows, _ = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)]
    [record] = diagnostics(caplog)
    logged = json.loads(record.getMessage())
    assert logged["provider"] == "groq"
    assert (logged["reason"], logged["detail"]) == ("unexpected_delta_field", "extra_content")
    assert SIGNATURE not in record.getMessage()


TOOL_CALL = {
    "index": 0,
    "id": "call-1",
    "type": "function",
    "function": {"name": "lookup_weather", "arguments": "{}"},
}


@pytest.mark.parametrize(
    "delta, reason",
    [
        # Delta-level signature next to a tool call on a text-only request.
        (
            {"role": "assistant", "tool_calls": [TOOL_CALL], "extra_content": META},
            "invalid_tool_call_delta",
        ),
        # Signature on the tool call entry itself (the documented tool-call placement).
        (
            {"role": "assistant", "tool_calls": [{**TOOL_CALL, "extra_content": META}]},
            "invalid_tool_call_delta",
        ),
    ],
    ids=["delta-metadata-with-tool-call", "tool-call-metadata"],
)
@pytest.mark.asyncio
async def test_metadata_never_hides_an_unexpected_tool_call(
    registry_data, verified_settings, caplog, delta, reason
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    content = chunk(delta) + chunk({}, "tool_calls", usage=USAGE) + DONE
    app, calls = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert len(calls) == 1 and "data: [DONE]" not in response.text
    assert "lookup_weather" not in response.text and SIGNATURE not in response.text
    rows, _ = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)]
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == reason


@pytest.mark.asyncio
async def test_metadata_after_finish_still_breaks_ordering(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    content = HEAD + chunk({}, "stop") + chunk({"extra_content": META}, usage=USAGE) + DONE
    app, _ = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert "data: [DONE]" not in response.text
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == "event_after_finish"


@pytest.mark.asyncio
async def test_metadata_does_not_relax_identity_or_finish_checks(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    content = HEAD + chunk({"extra_content": META}) + DONE
    app, _ = build(registry_data, verified_settings, content)
    response = await raw_stream(app)
    assert "data: [DONE]" not in response.text
    [record] = diagnostics(caplog)
    assert json.loads(record.getMessage())["reason"] == "missing_finish_reason"


@pytest.mark.asyncio
async def test_gemini_tool_streaming_stays_unsupported(registry_data, verified_settings):
    app, calls = build(registry_data, verified_settings, b"")
    tool = {
        "type": "function",
        "function": {"name": "lookup_weather", "parameters": {"type": "object"}},
    }
    response = await raw_stream(app, tools=[tool])
    assert response.status_code == 400 and calls == []
    assert accounting(verified_settings)[0] == []


class InterruptedAfterMetadata(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield chunk({"role": "assistant", "content": TEXT, "extra_content": META})
        raise httpx.ReadError(SIGNATURE)


@pytest.mark.asyncio
async def test_interruption_after_metadata_stays_unknown(registry_data, verified_settings, caplog):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    build(registry_data, verified_settings, b"")  # applies the streaming capabilities
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=InterruptedAfterMetadata()
        )

    app = create_app(
        verified_settings,
        CompletionService(
            verified_settings,
            None,
            lambda _: "synthetic-gemini",
            registry=Registry(GatewayConfig.model_validate(registry_data)),
            stream_transport=httpx.MockTransport(respond),
        ),
    )
    response = await raw_stream(app)
    assert len(calls) == 1 and TEXT in response.text and "data: [DONE]" not in response.text
    assert SIGNATURE not in response.text
    assert accounting(verified_settings) == ([("UNKNOWN", 1)], {})
    [record] = diagnostics(caplog)
    logged = json.loads(record.getMessage())
    assert logged["reason"] == "transport_interrupted" and logged["content_delivered"] is True
    assert SIGNATURE not in record.getMessage()
