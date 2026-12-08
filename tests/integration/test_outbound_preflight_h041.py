"""H04.1 F1/F3: outbound authorization of LiteLLM requests before durable dispatch.

F1 (found in H04): LiteLLM rewrote a ``json_schema`` request for a Groq model its bundled
map does not list as supporting response schemas. The rewritten request was refused by the
outbound check inside ``complete``, **after** the reservation was DISPATCHED, so it was
accounted UNKNOWN and kept its concurrency slot, although no provider request was sent.

The correction builds and authorizes the exact outbound request while the reservation is
still RESERVED (a preflight with no transport), releases it through the normal
RESERVED -> RELEASED transition when refused, and keeps a byte-identity check at the real
dispatch boundary. Ambiguous outcomes after dispatch stay UNKNOWN.

Every test counts the synthetic transport's actual invocations. Synthetic data only.
"""

import asyncio
import json
import os
import select
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing

import httpx
import pytest
import yaml
from agent_harness import gateway as gw
from agent_harness.upstream import ScriptedModel, Turn, final

from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
from zerocost_gateway.domain.errors import ProviderUnavailableError, ZeroCostPolicyError
from zerocost_gateway.providers import litellm_adapter
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

UNSUPPORTED = "groq/synthetic-h04-model"  # unknown to LiteLLM's bundled map
SUPPORTED = "groq/openai/gpt-oss-20b"  # public ID used throughout the repository docs
DOCUMENTED_UNSUPPORTED = "groq/llama-3.1-8b-instant"  # public ID from the repository docs
CAPS = ("tool_calling", "tool_history", "json_output", "json_schema_output")
NESTED = {
    "type": "object",
    "additionalProperties": False,
    "required": ["site", "note"],
    "$defs": {
        "rec": {
            "type": "object",
            "additionalProperties": False,
            "required": ["k"],
            "properties": {"k": {"type": "string"}},
        }
    },
    "properties": {
        "site": {"$ref": "#/$defs/rec"},
        "note": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
}
SCHEMA = {
    "type": "json_schema",
    "json_schema": {"name": "answer", "strict": True, "schema": NESTED},
}
ANSWER = '{"site":{"k":"gamma"},"note":null}'


def build(registry_data, settings, upstream, *, model=UNSUPPORTED, slots=2):
    gw.configure(registry_data, "groq", CAPS)
    registry_data["models"][0]["external_model_id"] = model
    registry_data["quota_limits"].append(
        {
            "id": "g-shared-slots",
            "scope_id": "g-shared",
            "metric": "CONCURRENT_REQUESTS",
            "capacity": slots,
            "window": {"type": "concurrent"},
            "accounting_basis": "actual",
            "source": "local",
            "enabled": True,
        }
    )
    return gw.build(registry_data, settings, upstream, provider="groq")


def structured(**extra):
    return {
        "model": "g-one",
        "messages": [{"role": "user", "content": "Return the record."}],
        "max_tokens": 64,
        "response_format": SCHEMA,
        **extra,
    }


def text(**extra):
    return {
        "model": "g-one",
        "messages": [{"role": "user", "content": "Say hello."}],
        "max_tokens": 64,
        **extra,
    }


async def post(gateway, body):
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json=body,
        )
    return response.status_code, response.json()


def code(data):
    return data.get("error", {}).get("code")


def held_slots(gateway):
    return sum(1 for _, _, state, inflight in gateway.reservations() if inflight == 1)


class Ambiguous:
    """A transport that is invoked and then fails without a provider answer."""

    def __init__(self, error):
        self.bodies, self.error = [], error

    def transport(self):
        def handler(request):
            self.bodies.append(json.loads(request.content))
            raise self.error("synthetic transport failure", request=request)

        return httpx.MockTransport(handler)


# -- original failure, reproduced -----------------------------------------------------------


@pytest.mark.asyncio
async def test_original_f1_failure_is_reproduced_without_the_preflight(
    registry_data, verified_settings, monkeypatch
):
    """Without the preflight, the rewritten request is refused only after DISPATCHED."""

    class NotLiteLLM:  # the service no longer recognizes the adapter: pre-H04.1 path
        pass

    monkeypatch.setattr("zerocost_gateway.core.service.LiteLLMProvider", NotLiteLLM)
    upstream = ScriptedModel([final(ANSWER)])
    gateway = build(registry_data, verified_settings, upstream)
    first = await post(gateway, structured())
    second = await post(gateway, structured())
    third = await post(gateway, text())
    assert (first[0], code(first[1])) == (503, "provider_unavailable")
    assert (second[0], code(second[1])) == (503, "provider_unavailable")
    # The H04 observation: both slots of the cap of 2 are held, the next request is refused.
    assert (third[0], code(third[1])) == (429, "local_quota_exhausted")
    assert gateway.states() == {"UNKNOWN": 2}
    assert held_slots(gateway) == 2
    # The dispatch-boundary check still stopped every byte: nothing reached the transport.
    assert upstream.bodies == []


# -- outbound rejection before network I/O ------------------------------------------------


@pytest.mark.asyncio
async def test_rewritten_request_is_refused_before_dispatch_and_released(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final(ANSWER)])
    gateway = build(registry_data, verified_settings, upstream)
    status, data = await post(gateway, structured())
    assert (status, code(data)) == (403, "zero_cost_policy")
    assert gateway.states() == {"RELEASED": 1}
    assert held_slots(gateway) == 0
    assert upstream.bodies == []  # proof: zero transport invocations
    ((rid, *_),) = gateway.reservations()
    # A released reservation no longer counts in any window.
    request = CompletionRequest.model_validate(text())
    remaining = gateway.remaining("g-one", request)
    assert remaining["g-shared-slots"] == 2
    assert remaining["g-shared-requests"] == 1000


@pytest.mark.asyncio
async def test_two_local_rejections_under_a_cap_of_two_then_an_authorized_request(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final("Hello.")])
    gateway = build(registry_data, verified_settings, upstream, slots=2)
    for _ in range(2):
        status, data = await post(gateway, structured())
        assert (status, code(data)) == (403, "zero_cost_policy")
    status, data = await post(gateway, text())
    assert status == 200, data
    assert data["choices"][0]["message"]["content"] == "Hello."
    assert gateway.states() == {"RELEASED": 2, "COMMITTED": 1}
    assert held_slots(gateway) == 0
    assert len(upstream.bodies) == 1  # only the authorized request reached the transport


@pytest.mark.asyncio
async def test_preflight_itself_never_invokes_a_transport(registry_data, verified_settings):
    calls = []

    def handler(request):
        calls.append(request)
        raise AssertionError("no transport may be used during the preflight")

    provider = LiteLLMProvider(SUPPORTED, 3, httpx.MockTransport(handler))
    target = RoutingTarget("groq", "g-one", "g-acct", None, "g-key-1", ("g-shared",), "REF")
    request = CompletionRequest.model_validate({**structured(), "model": "g-one"})
    token = await provider.authorize_outbound(request, target, "synthetic-provider-secret")
    assert isinstance(token, litellm_adapter.AuthorizedOutbound)
    assert set(vars(token)) == {"url", "body_digest", "headers_digest"}  # digests only
    unsupported = LiteLLMProvider(UNSUPPORTED, 3, httpx.MockTransport(handler))
    with pytest.raises(ZeroCostPolicyError) as refused:
        await unsupported.authorize_outbound(request, target, "synthetic-provider-secret")
    assert refused.value.reason == "outbound_request_denied"
    assert calls == []


@pytest.mark.asyncio
async def test_dispatch_boundary_sends_only_the_byte_identical_authorized_request():
    calls = []

    def handler(request):
        calls.append(request)
        raise AssertionError("a non-authorized request must never be sent")

    provider = LiteLLMProvider(SUPPORTED, 3, httpx.MockTransport(handler))
    target = RoutingTarget("groq", "g-one", "g-acct", None, "g-key-1", ("g-shared",), "REF")
    request = CompletionRequest.model_validate(text())
    token = await provider.authorize_outbound(request, target, "synthetic-provider-secret")
    other = CompletionRequest.model_validate(text(messages=[{"role": "user", "content": "x"}]))
    for changed_request, credential in ((other, "synthetic-provider-secret"), (request, "other")):
        with pytest.raises(ProviderUnavailableError):
            await provider.complete(changed_request, target, credential, authorized=token)
    assert calls == []


# -- ambiguous outcomes after dispatch stay UNKNOWN -----------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "turn, status, error, inflight",
    [
        (Turn(fault="timeout"), 504, "provider_timeout", 1),
        (Turn(fault="malformed_json"), 502, "provider_response", 0),
        (Turn(fault="http_500"), 503, "provider_unavailable", 1),
    ],
)
async def test_provider_failures_after_dispatch_stay_unknown(
    registry_data, verified_settings, turn, status, error, inflight
):
    upstream = ScriptedModel([turn])
    gateway = build(registry_data, verified_settings, upstream, model=SUPPORTED)
    got, data = await post(gateway, text())
    assert (got, code(data)) == (status, error)
    ((_, _, state, slot),) = gateway.reservations()
    assert (state, slot) == ("UNKNOWN", inflight)
    assert len(upstream.bodies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [httpx.RemoteProtocolError, httpx.ConnectError])
async def test_transport_exceptions_are_ambiguous_and_keep_the_slot(
    registry_data, verified_settings, error
):
    """Even a connection error is not proof that nothing was sent: never inferred."""
    upstream = Ambiguous(error)
    gateway = build(registry_data, verified_settings, upstream, model=SUPPORTED)
    status, data = await post(gateway, text())
    assert (status, code(data)) == (503, "provider_unavailable")
    ((_, _, state, slot),) = gateway.reservations()
    assert (state, slot) == ("UNKNOWN", 1)
    assert len(upstream.bodies) == 1


# -- cancellation ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_cancellation_during_the_preflight_releases_without_a_provider_call(
    registry_data, verified_settings, monkeypatch
):
    upstream = ScriptedModel([final("Hello.")])
    gateway = build(registry_data, verified_settings, upstream, model=SUPPORTED)
    entered = asyncio.Event()
    original = LiteLLMProvider.authorize_outbound

    async def slow_preflight(self, *args):
        token = await original(self, *args)
        entered.set()
        await asyncio.sleep(3600)  # cancelled here: authorized, never dispatched
        return token

    monkeypatch.setattr(LiteLLMProvider, "authorize_outbound", slow_preflight)
    task = asyncio.create_task(gateway.service.complete(CompletionRequest.model_validate(text())))
    await asyncio.wait_for(entered.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gateway.states() == {"RELEASED": 1}
    assert held_slots(gateway) == 0
    assert upstream.bodies == []


@pytest.mark.asyncio
async def test_cancellation_during_dispatch_stays_unknown(registry_data, verified_settings):
    upstream = ScriptedModel([Turn(fault="hang")])
    gateway = build(registry_data, verified_settings, upstream, model=SUPPORTED)
    task = asyncio.create_task(gateway.service.complete(CompletionRequest.model_validate(text())))
    await asyncio.wait_for(upstream.started.wait(), 30)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    ((_, _, state, slot),) = gateway.reservations()
    assert (state, slot) == ("UNKNOWN", 1)
    assert len(upstream.bodies) == 1


# -- concurrency, routing, audit and metrics ----------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_reservations_and_releases_stay_consistent(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final("Hello.")])
    gateway = build(registry_data, verified_settings, upstream, slots=2)
    bodies = [structured() for _ in range(6)] + [text() for _ in range(4)]
    results = await asyncio.gather(*(post(gateway, body) for body in bodies))
    outcomes = [(status, code(data)) for status, data in results]
    assert set(outcomes) <= {(200, None), (403, "zero_cost_policy"), (429, "local_quota_exhausted")}
    assert all(outcome != (200, None) for outcome in outcomes[:6])  # never sent
    states = gateway.states()
    assert set(states) <= {"RELEASED", "COMMITTED"}
    assert states.get("RELEASED", 0) == outcomes.count((403, "zero_cost_policy"))
    assert states.get("COMMITTED", 0) == outcomes.count((200, None)) == len(upstream.bodies)
    assert held_slots(gateway) == 0
    status, _ = await post(gateway, text())
    assert status == 200


@pytest.mark.asyncio
async def test_virtual_routing_tries_the_next_target_after_a_pre_dispatch_refusal(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final(ANSWER)])
    registry_data["models"][1]["external_model_id"] = SUPPORTED
    gw.configure(registry_data, "groq", CAPS)
    model_two = registry_data["models"][1]
    model_two.update(
        upstream_capabilities=dict(registry_data["models"][0]["upstream_capabilities"]),
        gateway_capabilities=dict(registry_data["models"][0]["gateway_capabilities"]),
        context_window=131072,
        maximum_output_tokens=1024,
    )
    gw.add_virtual_alias(registry_data, "auto-json", ["g-one", "g-two"])
    gateway = build(registry_data, verified_settings, upstream)
    status, data = await post(gateway, structured(model="auto-json"))
    assert status == 200, data
    assert json.loads(data["choices"][0]["message"]["content"]) == json.loads(ANSWER)
    states = sorted((target, state) for _, target, state, _ in gateway.reservations())
    assert states == [("g-one", "RELEASED"), ("g-two", "COMMITTED")]
    assert len(upstream.bodies) == 1  # the refused candidate sent nothing


@pytest.mark.asyncio
async def test_audit_history_records_the_release_transactionally(
    registry_data, verified_settings, tmp_path
):
    settings = verified_settings.model_copy(
        update={
            "audit_enabled": True,
            "audit_database": str(tmp_path / "audit" / "audit.sqlite3"),
        }
    )
    upstream = ScriptedModel([final("Hello.")])
    gateway = build(registry_data, settings, upstream)
    gateway.service.audit.startup()
    status, _ = await post(gateway, structured())
    assert status == 403
    status, _ = await post(gateway, text())
    assert status == 200
    assert gateway.service.audit.drain()["failure"] is None
    store = gateway.service.audit.open()
    with closing(sqlite3.connect(store.path)) as db:
        history = db.execute(
            "SELECT reservation_id, kind, from_state, to_state, reason FROM events "
            "ORDER BY source_seq"
        ).fetchall()
    released, committed = (rid for rid, *_ in gateway.reservations())
    assert [row[1:] for row in history if row[0] == released] == [
        ("reservation_created", None, "RESERVED", "admitted"),
        ("reservation_released", "RESERVED", "RELEASED", "released_before_dispatch"),
    ]
    assert [row[1] for row in history if row[0] == committed] == [
        "reservation_created",
        "reservation_dispatched",
        "reservation_committed",
    ]


@pytest.mark.asyncio
async def test_metrics_agree_with_the_ledger(registry_data, verified_settings):
    upstream = ScriptedModel([final("Hello.")])
    gateway = build(registry_data, verified_settings, upstream)
    await post(gateway, structured())
    await post(gateway, structured())
    await post(gateway, text())
    snapshot = gateway.service.metrics.snapshot()
    assert snapshot["zerocost_quota_reservations_total"] == {(): 3}
    transitions = snapshot["zerocost_quota_transitions_total"]
    assert transitions.get(("RELEASED",)) == 2
    assert transitions.get(("DISPATCHED",)) == 1
    assert transitions.get(("COMMITTED",)) == 1
    assert transitions.get(("UNKNOWN",)) is None
    # Exactly one provider attempt is observed: refused preflights are not attempts.
    attempts = snapshot["zerocost_provider_attempts_total"]
    assert sum(attempts.values()) == 1 and attempts[("groq", "success")] == 1


# -- F3: exact-model behaviour of the locked LiteLLM ---------------------------------------


def test_bundled_litellm_map_for_the_documented_groq_models():
    litellm, _ = litellm_adapter._load_litellm()
    assert litellm.supports_response_schema(model=SUPPORTED) is True
    assert litellm.supports_response_schema(model=DOCUMENTED_UNSUPPORTED) is False
    assert litellm.supports_response_schema(model=UNSUPPORTED) is False


class Capture(Exception):
    pass


async def litellm_body(model, response_format):
    """The body LiteLLM would send (captured offline; no transport exists)."""
    litellm, handler_base = litellm_adapter._load_litellm()

    class Handler(handler_base):
        def __init__(self):
            self.data = None

        async def post(self, url, data=None, headers=None, timeout=None, **kwargs):
            self.data = json.loads(data)
            raise Capture()

    handler = Handler()
    try:
        await litellm.acompletion(
            model=model,
            messages=[{"role": "user", "content": "x"}],
            api_key="synthetic-not-a-key",
            api_base=litellm_adapter.GROQ_ENDPOINT,
            client=handler,
            num_retries=0,
            max_retries=0,
            stream=False,
            max_tokens=64,
            response_format=response_format,
        )
    except Exception:
        pass
    assert handler.data is not None
    return handler.data


@pytest.mark.asyncio
async def test_litellm_rewrites_json_schema_for_models_without_response_schema_support():
    body = await litellm_body(DOCUMENTED_UNSUPPORTED, SCHEMA)
    assert "response_format" not in body
    (tool,) = body["tools"]
    assert body["tool_choice"] == {"type": "function", "function": {"name": "json_tool_call"}}
    assert tool["function"]["name"] == "json_tool_call"
    # The nested schema survives, but strictness does not: the forced tool has no ``strict``.
    assert tool["function"]["parameters"] == NESTED
    assert "strict" not in tool["function"]
    # Supported model: forwarded unchanged, ``strict`` included.
    assert (await litellm_body(SUPPORTED, SCHEMA))["response_format"] == SCHEMA
    # ``json_object`` is never rewritten.
    for model in (SUPPORTED, DOCUMENTED_UNSUPPORTED):
        assert (await litellm_body(model, {"type": "json_object"}))["response_format"] == {
            "type": "json_object"
        }


@pytest.mark.asyncio
async def test_documented_unsupported_model_is_refused_before_dispatch(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final(ANSWER)])
    gateway = build(registry_data, verified_settings, upstream, model=DOCUMENTED_UNSUPPORTED)
    status, data = await post(gateway, structured())
    assert (status, code(data)) == (403, "zero_cost_policy")
    assert gateway.states() == {"RELEASED": 1}
    assert upstream.bodies == []


@pytest.mark.asyncio
async def test_supported_model_sends_the_strict_nested_schema_unchanged(
    registry_data, verified_settings
):
    upstream = ScriptedModel([final(ANSWER)])
    gateway = build(registry_data, verified_settings, upstream, model=SUPPORTED)
    status, data = await post(gateway, structured())
    assert status == 200, data
    (sent,) = upstream.bodies
    # Exactly the gateway's authorized form: local ``$defs`` inlined by the gateway (H02),
    # ``strict`` kept, nothing rewritten by LiteLLM.
    expected = CompletionRequest.model_validate(structured()).response_format.upstream()
    assert sent["response_format"] == expected
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "$defs" not in json.dumps(sent) and "anyOf" in json.dumps(sent)
    assert "tools" not in sent and "tool_choice" not in sent
    assert gateway.states() == {"COMMITTED": 1}


# -- process interruption around the durable DISPATCHED boundary ---------------------------

TIMEOUT = 60  # seconds; every child process and wait is bounded
CHILD = """
import socket
def _denied(*args, **kwargs):
    raise OSError("network access is denied in this H04.1 child")
socket.socket.connect = _denied
socket.socket.connect_ex = _denied
socket.create_connection = _denied
socket.getaddrinfo = _denied
import asyncio, json, sys
import httpx
def pause(marker):
    print(marker, flush=True)
    sys.stdin.read()
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.settings import Settings
config_path, stage, calls = sys.argv[1], sys.argv[2], sys.argv[3]
with open(config_path) as handle:
    settings = Settings(_env_file=None, **json.load(handle))
ANSWER = json.loads(sys.argv[4])

def handler(request):
    with open(calls, "a") as handle:
        handle.write("call\\n")
    if stage == "transport":
        pause("in-transport")  # the request reached the transport
    return httpx.Response(200, json=ANSWER)

if stage == "preflight":
    authorize = LiteLLMProvider.authorize_outbound
    async def preflight(self, *args):
        token = await authorize(self, *args)
        pause("after-preflight")  # authorized while RESERVED; not DISPATCHED
        return token
    LiteLLMProvider.authorize_outbound = preflight
if stage == "dispatched":
    dispatch = QuotaRepository.dispatch
    def dispatched(self, *args, **kwargs):
        result = dispatch(self, *args, **kwargs)
        pause("after-dispatch")  # DISPATCHED committed; nothing sent yet
        return result
    QuotaRepository.dispatch = dispatched
provider = LiteLLMProvider("groq/openai/gpt-oss-20b", 3, httpx.MockTransport(handler))
service = CompletionService(settings, provider, lambda ref: "synthetic-provider-secret")
request = CompletionRequest(model="example-model",
    messages=[{"role": "user", "content": "crash"}], max_tokens=16)
asyncio.run(service.complete(request))
print("completed", flush=True)
"""
OPENAI_ANSWER = {
    "id": "chatcmpl-h041",
    "object": "chat.completion",
    "created": 1,
    "model": "openai/gpt-oss-20b",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
}
CRASH_STAGES = {
    # stage: (marker, transport calls, state after the kill, state after restart, slot kept)
    "preflight": ("after-preflight", 0, "RESERVED", "RESERVED", 0),
    # No proof that nothing was sent once DISPATCHED is durable: conservative UNKNOWN.
    "dispatched": ("after-dispatch", 0, "DISPATCHED", "UNKNOWN", 1),
    "transport": ("in-transport", 1, "DISPATCHED", "UNKNOWN", 1),
}


def _ledger_rows(path):
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        return {
            rid: (state, inflight)
            for rid, state, inflight in db.execute("SELECT id, state, inflight FROM reservations")
        }


def _slots_policy(tmp_path):
    limits = [
        {
            "id": f"legacy-{metric.lower()}",
            "scope_id": "legacy",
            "metric": metric,
            "capacity": capacity,
            "window": window,
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity, window in (
            ("REQUESTS", 1000, {"type": "rolling", "duration_seconds": 60}),
            ("TOKENS", 1_000_000, {"type": "rolling", "duration_seconds": 60}),
            ("CONCURRENT_REQUESTS", 2, {"type": "concurrent"}),
        )
    ]
    path = tmp_path / "policy-slots.yaml"
    path.write_text(yaml.safe_dump({"quota_limits": limits}))
    return str(path)


def _expect(process, marker):
    buffer, fd = b"", process.stdout.fileno()
    deadline = time.monotonic() + TIMEOUT
    while marker.encode() not in buffer:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            process.kill()
            raise AssertionError(f"child did not reach {marker!r}")
        ready, _, _ = select.select([fd], [], [], remaining)
        if ready:
            chunk = os.read(fd, 4096)
            if not chunk:
                process.wait(TIMEOUT)
                raise AssertionError(process.stderr.read().decode()[-2000:])
            buffer += chunk


@pytest.mark.parametrize("stage", list(CRASH_STAGES))
def test_process_killed_around_the_dispatch_boundary(verified_settings, tmp_path, stage):
    marker, calls, crashed, restarted, slot = CRASH_STAGES[stage]
    settings = verified_settings.model_copy(update={"quota_policy_file": _slots_policy(tmp_path)})
    config = settings.model_dump(mode="json")
    config["gateway_api_key"] = "synthetic-h041-key"
    config_path, calls_path = tmp_path / "settings.json", tmp_path / "calls"
    config_path.write_text(json.dumps(config))
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(config_path), stage, str(calls_path)]
        + [json.dumps(OPENAI_ANSWER)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"},
    )
    try:
        _expect(child, marker)
    finally:
        child.send_signal(signal.SIGKILL)
        assert child.wait(TIMEOUT) == -signal.SIGKILL
    sent = calls_path.read_text().count("call") if calls_path.exists() else 0
    assert sent == calls
    ((rid, (state, _)),) = _ledger_rows(settings.quota_database).items()
    assert state == crashed
    # Restart: a new gateway process admits a new request; admission recovers orphans.
    restarted_calls = []

    def handler(request):
        restarted_calls.append(request)
        return httpx.Response(200, json=OPENAI_ANSWER)

    provider = LiteLLMProvider("groq/openai/gpt-oss-20b", 3, httpx.MockTransport(handler))
    service = CompletionService(settings, provider, lambda ref: "synthetic-provider-secret")
    request = CompletionRequest.model_validate(
        {"model": "example-model", "messages": [{"role": "user", "content": "x"}], "max_tokens": 16}
    )
    asyncio.run(service.complete(request))
    assert len(restarted_calls) == 1  # the new request only: nothing was retried
    rows = _ledger_rows(settings.quota_database)
    assert rows[rid] == (restarted, slot)
    assert sorted(state for state, _ in rows.values()) == sorted([restarted, "COMMITTED"])
