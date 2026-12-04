"""M06-V: Gemini (OpenAI-compatible endpoint) streaming termination, accounting, diagnostics.

The gateway streams Gemini through ``/v1beta/openai/chat/completions``. Google's pages do
not show example chunks or say where ``usage`` and ``[DONE]`` appear, so these tests use
the OpenAI streaming conventions the parser implements, plus the plausible variants that
could end a stream after visible text. Validation is unchanged; only local diagnostics
were added. Mocked HTTP and synthetic credentials only.
"""

import json
import logging
import sqlite3

import httpx
import pytest
from openai import APIError, AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app

TEXT = "Hello! How can I help you today?"
SECRET = "synthetic-private-signature"
USAGE = {"prompt_tokens": 9, "completion_tokens": 10, "total_tokens": 19}


def chunk(delta=None, finish=None, usage=None, choices=True, **override):
    data = {
        "id": "chatcmpl-gemini",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gemini-test-model",
        "choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if choices else [],
        **override,
    }
    if usage is not None:
        data["usage"] = usage
    return b"data: " + json.dumps(data).encode() + b"\n\n"


DONE = b"data: [DONE]\n\n"
HEAD = chunk({"role": "assistant", "content": TEXT})


def build(registry_data, settings, content, index=2, provider="gemini"):
    model = registry_data["models"][index]
    assert model["provider_id"] == provider
    model["upstream_capabilities"].update(streaming=True, stream_usage=True)
    model["gateway_capabilities"] = {
        "text_generation": True,
        "streaming": True,
        "stream_usage": True,
    }
    registry = Registry(GatewayConfig.model_validate(registry_data))
    calls = []

    def respond(request):
        calls.append(json.loads(request.content))
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    service = CompletionService(
        settings,
        None,
        lambda _: f"synthetic-{provider}",
        registry=registry,
        stream_transport=httpx.MockTransport(respond),
    )
    return create_app(settings, service), calls


def accounting(settings):
    with sqlite3.connect(settings.quota_database) as db:
        rows = db.execute("SELECT state, inflight FROM reservations").fetchall()
        consumed = db.execute(
            "SELECT limit_id, consumed FROM entries WHERE consumed IS NOT NULL"
        ).fetchall()
    return rows, dict(consumed)


async def consume(app, include_usage, alias="m-one"):
    text, usage = "", None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as h:
        async with AsyncOpenAI(
            api_key="gateway-test-secret", base_url="http://l/v1", http_client=h, max_retries=0
        ) as client:
            options = {"stream_options": {"include_usage": True}} if include_usage else {}
            stream = await client.chat.completions.create(
                model=alias,
                messages=[{"role": "user", "content": "Say hello."}],
                max_tokens=64,
                stream=True,
                **options,
            )
            async for item in stream:
                for choice in item.choices:
                    text += choice.delta.content or ""
                if item.usage:
                    usage = item.usage
    return text, usage


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content, include_usage",
    [
        # Usage on the terminal chunk together with finish_reason.
        (HEAD + chunk({}, "stop", usage=USAGE) + DONE, False),
        # Text and finish_reason in one chunk, then terminal usage in a separate chunk.
        (
            chunk({"role": "assistant", "content": TEXT}, "stop")
            + chunk(choices=False, usage=USAGE)
            + DONE,
            True,
        ),
        # OpenAI include_usage convention: finish chunk, then usage-only chunk.
        (HEAD + chunk({}, "stop") + chunk(choices=False, usage=USAGE) + DONE, True),
    ],
    ids=["usage-on-finish", "content-and-finish-then-usage", "openai-include-usage"],
)
async def test_valid_terminal_sequences_complete_in_sdk_and_commit_once(
    registry_data, verified_settings, caplog, content, include_usage
):
    app, calls = build(registry_data, verified_settings, content)
    text, usage = await consume(app, include_usage)
    assert text == TEXT and len(calls) == 1
    if include_usage:
        assert usage.total_tokens == 19
        assert calls[0]["stream_options"] == {"include_usage": True}
    rows, consumed = accounting(verified_settings)
    assert rows == [("COMMITTED", 0)] and 19 in consumed.values()
    assert not [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]


@pytest.mark.asyncio
async def test_stream_without_usage_completes_for_client_but_stays_unknown(
    registry_data, verified_settings
):
    app, _ = build(registry_data, verified_settings, HEAD + chunk({}, "stop") + DONE)
    text, usage = await consume(app, include_usage=False)
    assert text == TEXT and usage is None
    # Usage is never fabricated: actual token limits cannot be reconciled.
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 0)] and not consumed


FAILURES = [
    ("missing-done", HEAD + chunk({}, "stop", usage=USAGE), "missing_done", None),
    ("eof-before-finish", HEAD, "unexpected_eof", None),
    ("done-without-finish", HEAD + DONE, "missing_finish_reason", None),
    (
        # A valid signature is accepted since section 24, but not in an unknown wrapper.
        "signature-in-unknown-wrapper",
        HEAD
        + chunk({"content": "", "extra_content": {"vendor": {"thought_signature": SECRET}}})
        + chunk({}, "stop", usage=USAGE)
        + DONE,
        "invalid_provider_metadata",
        "other",
    ),
    (
        "event-after-finish",
        HEAD + chunk({}, "stop") + chunk({}, "stop", usage=USAGE) + DONE,
        "event_after_finish",
        None,
    ),
    (
        "usage-every-chunk",
        chunk({"role": "assistant", "content": "Hello!"}, usage=USAGE)
        + chunk({"content": " How can I help you today?"}, "stop", usage=USAGE)
        + DONE,
        "usage_before_finish",
        None,
    ),
    (
        "duplicate-usage",
        HEAD + chunk({}, "stop", usage=USAGE) + chunk(choices=False, usage=USAGE) + DONE,
        "duplicate_usage",
        None,
    ),
    (
        "created-changes",
        HEAD + chunk({}, "stop", usage=USAGE, created=2) + DONE,
        "event_identity_changed",
        "created",
    ),
    (
        "unsupported-finish",
        HEAD + chunk({}, "STOP", usage=USAGE) + DONE,
        "unsupported_finish_reason",
        "other",
    ),
    (
        "invalid-usage",
        HEAD + chunk({}, "stop", usage={"prompt_tokens": "9"}) + DONE,
        "invalid_usage",
        None,
    ),
    ("invalid-json", HEAD + b"data: {" + SECRET.encode() + b"\n\n", "invalid_event_json", None),
    ("truncated-event", HEAD + b"data: {", "truncated_event", None),
    ("bad-framing", HEAD + b"event: " + SECRET.encode() + b"\n\n", "invalid_event_framing", None),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content, reason, detail",
    [item[1:] for item in FAILURES],
    ids=[item[0] for item in FAILURES],
)
async def test_failed_streams_stay_unknown_and_log_one_sanitized_reason(
    registry_data, verified_settings, caplog, content, reason, detail
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    app, calls = build(registry_data, verified_settings, content)
    with pytest.raises(APIError):
        await consume(app, include_usage=True)
    assert len(calls) == 1  # never retried
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)] and not consumed
    records = [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]
    assert len(records) == 1
    logged = json.loads(records[0].getMessage())
    assert logged["event"] == "provider_stream_failed"
    assert logged["provider"] == "gemini" and logged["target_id"] == "m-one"
    assert logged["reason"] == reason and logged["detail"] == detail
    assert logged["code"] == "provider_unavailable" and logged["accounting"] == "unknown"
    # A chunk rejected before its text is forwarded delivers no content.
    assert logged["content_delivered"] is (reason != "usage_before_finish")
    assert logged["events"] >= 1
    message = records[0].getMessage()
    for leaked in (SECRET, "Hello", "help", "Say hello", "gateway-test-secret", "Bearer"):
        assert leaked not in message


@pytest.mark.asyncio
async def test_public_stream_error_event_is_unchanged(registry_data, verified_settings):
    app, _ = build(registry_data, verified_settings, HEAD + chunk({}, "stop", usage=USAGE))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://l") as c:
        response = await c.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "Say hello."}],
                "max_tokens": 64,
                "stream": True,
            },
        )
    assert TEXT in response.text and "data: [DONE]" not in response.text
    assert '"code": "provider_unavailable"' in response.text or (
        '"code":"provider_unavailable"' in response.text
    )
    # Internal diagnostic codes never reach the client.
    assert "missing_done" not in response.text and '"detail"' not in response.text


class Interrupted(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield HEAD
        raise httpx.ReadError("synthetic interruption")


@pytest.mark.asyncio
async def test_transport_interruption_after_text_is_unknown_and_not_retried(
    registry_data, verified_settings, caplog
):
    caplog.set_level(logging.WARNING, logger="zerocost_gateway.diagnostics")
    build(registry_data, verified_settings, b"")  # applies the streaming capabilities
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
        )

    registry = Registry(GatewayConfig.model_validate(registry_data))
    app = create_app(
        verified_settings,
        CompletionService(
            verified_settings,
            None,
            lambda _: "synthetic-gemini",
            registry=registry,
            stream_transport=httpx.MockTransport(respond),
        ),
    )
    with pytest.raises(APIError):
        await consume(app, include_usage=False)
    assert len(calls) == 1
    rows, consumed = accounting(verified_settings)
    assert rows == [("UNKNOWN", 1)] and not consumed
    records = [r for r in caplog.records if r.name == "zerocost_gateway.diagnostics"]
    logged = json.loads(records[-1].getMessage())
    assert logged["reason"] == "transport_interrupted" and logged["content_delivered"] is True
    assert "synthetic interruption" not in records[-1].getMessage()
