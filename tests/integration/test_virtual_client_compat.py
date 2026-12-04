"""M06-V: virtual-alias response contract and the owner example clients.

Live: ``smoke_groq.py --model smoke-auto`` got HTTP 200 and was accounted on Groq, but
the client reported ``malformed_gateway_response``. These tests confirm the gateway
contract on the real service: a physical request returns the requested alias, and a
virtual request returns the selected physical public alias, never a provider model ID
or target ID. They also check that the examples accept a different alias only from an
explicit allowlist. Mocked HTTP and synthetic credentials only.
"""

import asyncio
import json
import runpy
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from openai.types.chat import ChatCompletion

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import UnsupportedCapabilityError
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider

EXAMPLES = Path(__file__).parents[2] / "examples"
CALL = {
    "id": "call-1",
    "type": "function",
    "function": {"name": "lookup_weather", "arguments": '{"city":"Nice"}'},
}
ALIASES = {
    "g-one": "smoke-groq",
    "g-two": "smoke-groq-2",
    "m-one": "smoke-gemini",
    "o-one": "smoke-openrouter",
}
EXTERNAL = ("groq/openai/gpt-oss-20b", "openai/gpt-oss-20b", "gemini-test-model")


def completion(message, finish):
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12},
    }


def configure(registry_data, tools=False):
    """smoke-auto over Groq, Gemini and OpenRouter; Groq ranks first; one attempt."""
    for target in registry_data["targets"]:
        target["public_model_alias"] = ALIASES[target["id"]]
        target["priority"] = 100 if target["id"] == "g-one" else 1
    if tools:
        for model in registry_data["models"]:
            if model["provider_id"] == "groq":
                model["upstream_capabilities"].update(tool_history=True)
                model["gateway_capabilities"] = {
                    "text_generation": True,
                    "tool_calling": True,
                    "tool_history": True,
                }
    registry_data["routing_profiles"] = [
        {
            "id": "smoke-balanced",
            "strategy": "balanced",
            "max_provider_attempts": 1,
            "weights": {"priority": 1},
        }
    ]
    registry_data["virtual_models"] = [
        {
            "id": "smoke-auto",
            "routing_profile_id": "smoke-balanced",
            "target_ids": ["g-one", "m-one", "o-one"],
            "enabled": True,
        }
    ]
    return Registry(GatewayConfig.model_validate(registry_data))


def service_for(registry, settings, replies):
    calls, queue = [], list(replies)

    def reply(request):
        calls.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json=queue.pop(0))

    transport = httpx.MockTransport(reply)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: (
            LiteLLMProvider(model.external_model_id, 3, transport)
            if target.provider_id == "groq"
            else HTTPProvider(
                target.provider_id,
                model.external_model_id,
                3,
                target.openrouter_provider,
                transport,
            )
        ),
    )
    return service, calls


def ledger(settings):
    if not Path(settings.quota_database).exists():
        return [], set()
    with sqlite3.connect(settings.quota_database) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='reservations'").fetchone():
            return [], set()
        states = db.execute("SELECT state FROM reservations").fetchall()
        scopes = db.execute("SELECT DISTINCT scope_id FROM entries").fetchall()
    return [s for (s,) in states], {s for (s,) in scopes}


def text_request(model):
    return CompletionRequest.model_validate(
        {"model": model, "messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 16}
    )


@pytest.mark.asyncio
async def test_response_model_contract_for_physical_and_virtual_aliases(
    registry_data, verified_settings
):
    registry = configure(registry_data)
    text = completion({"role": "assistant", "content": "Hello!"}, "stop")
    service, calls = service_for(registry, verified_settings, [text, text])
    physical = await service.complete(text_request("smoke-groq"))
    virtual = await service.complete(text_request("smoke-auto"))
    assert physical["model"] == "smoke-groq"
    # Virtual: the selected physical public alias, not the virtual, target or provider ID.
    assert virtual["model"] == "smoke-groq"
    assert virtual["model"] not in {"smoke-auto", "g-one", *EXTERNAL}
    assert [url for url, _ in calls] == [
        "https://api.groq.com/openai/v1/chat/completions"
    ] * 2  # one provider attempt per request
    assert calls[1][1]["model"] == "openai/gpt-oss-20b"  # the provider ID stays upstream
    assert ledger(verified_settings) == (["COMMITTED", "COMMITTED"], {"g-shared"})


def run_smoke(monkeypatch, payload, argv):
    sent = []

    class Response:
        status = 200

        def read(self, _):
            return json.dumps(payload).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Opener:
        def open(self, request, timeout):
            sent.append(json.loads(request.data))
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: Opener())
    monkeypatch.setenv("ZEROCOST_SMOKE_CONFIRM", "I_HAVE_VERIFIED_FREE_BILLING")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setattr(sys, "argv", ["smoke", *argv])
    code = 0
    try:
        runpy.run_path(str(EXAMPLES / "smoke_groq.py"), run_name="__main__")
    except SystemExit as exc:
        code = exc.code
    return code, sent


@pytest.mark.asyncio
async def test_virtual_smoke_end_to_end_with_the_real_gateway_response(
    registry_data, verified_settings, monkeypatch, capsys
):
    registry = configure(registry_data)
    text = completion({"role": "assistant", "content": "Hello!"}, "stop")
    service, calls = service_for(registry, verified_settings, [text])
    payload = await service.complete(text_request("smoke-auto"))
    assert len(calls) == 1 and ledger(verified_settings) == (["COMMITTED"], {"g-shared"})

    # The live failure, reproduced: the strict client rejects the virtual response.
    code, sent = run_smoke(monkeypatch, payload, ["--model", "smoke-auto"])
    captured = capsys.readouterr()
    assert code == 1 and "malformed_gateway_response" in captured.err
    assert sent[0]["model"] == "smoke-auto"

    argv = ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"]
    argv += ["--allow-resolved", "smoke-gemini", "--max-tokens", "256"]
    code, sent = run_smoke(monkeypatch, payload, argv)
    out = capsys.readouterr().out
    assert code == 0 and len(sent) == 1 and sent[0]["max_tokens"] == 256
    assert "Requested model: smoke-auto" in out and "Resolved model: smoke-groq" in out
    assert "Result: USABLE_TEXT" in out and "Total tokens: 12" in out
    assert "synthetic-gateway-key" not in out


TEXT = {"role": "assistant", "content": "Hello!"}


@pytest.mark.parametrize(
    "returned, argv, accepted",
    [
        # Physical: exact match only, with or without an allowlist being possible.
        ("smoke-groq", ["--model", "smoke-groq"], True),
        ("smoke-gemini", ["--model", "smoke-groq"], False),
        ("smoke-auto", ["--model", "smoke-groq"], False),
        # Virtual: only a different, explicitly allowed physical alias.
        ("smoke-groq", ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], True),
        ("smoke-openrouter", ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], False),
        ("smoke-auto", ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], False),
        ("g-one", ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], False),
        (
            "openai/gpt-oss-20b",
            ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"],
            False,
        ),
        ("groq/openai/gpt-oss-20b", ["--model", "smoke-auto"], False),
        (None, ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], False),
        (["smoke-groq"], ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], False),
    ],
)
def test_smoke_response_alias_validation(monkeypatch, capsys, returned, argv, accepted):
    payload = {**completion(TEXT, "stop"), "model": returned}
    code, _ = run_smoke(monkeypatch, payload, argv)
    captured = capsys.readouterr()
    if accepted:
        assert code == 0 and f"Resolved model: {returned}" in captured.out
    else:
        assert code == 1 and "malformed_gateway_response" in captured.err
        assert "Resolved model" not in captured.out
        if isinstance(returned, str):
            assert returned not in captured.out + captured.err


@pytest.mark.parametrize(
    "argv",
    [
        ["--model", "smoke-auto", "--allow-resolved", "openai/gpt-oss-20b"],
        ["--model", "smoke-auto", "--allow-resolved", "Smoke Groq"],
        ["--model", "smoke-auto", "--allow-resolved", ""],
    ],
)
def test_smoke_allowlist_refuses_non_alias_values_before_any_request(monkeypatch, argv):
    code, sent = run_smoke(monkeypatch, completion(TEXT, "stop"), argv)
    assert code == 2 and sent == []


def test_smoke_allowlist_cannot_contain_the_requested_alias(monkeypatch):
    argv = ["--model", "smoke-auto", "--allow-resolved", "smoke-auto"]
    code, sent = run_smoke(monkeypatch, completion(TEXT, "stop"), argv)
    assert code not in (0, 1, 2) and sent == []


def test_smoke_malformed_response_still_rejected_with_allowlist(monkeypatch, capsys):
    payload = {"object": "chat.completion", "model": "smoke-groq", "choices": []}
    argv = ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"]
    code, _ = run_smoke(monkeypatch, payload, argv)
    assert code == 1 and "malformed_gateway_response" in capsys.readouterr().err


def run_agent(monkeypatch, service, argv):
    """Run examples/openai_tool_agent.py with its OpenAI client bound to the real service."""
    requested = []

    class Client:
        def __init__(self, **_):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

        @staticmethod
        def create(**kwargs):
            requested.append(kwargs)
            payload = asyncio.run(service.complete(CompletionRequest.model_validate(kwargs)))
            return ChatCompletion.model_validate(payload)

    # Patched before loading: the example binds `from openai import OpenAI` at import.
    monkeypatch.setattr("openai.OpenAI", Client)
    script = runpy.run_path(str(EXAMPLES / "openai_tool_agent.py"), run_name="agent_under_test")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setattr(sys, "argv", ["agent", "--live", "--tool-choice", "auto", *argv])
    return script["main"], requested


AGENT_REPLIES = [
    completion({"role": "assistant", "content": None, "tool_calls": [CALL]}, "tool_calls"),
    completion({"role": "assistant", "content": "Nice is sunny."}, "stop"),
]


def test_virtual_agent_continues_on_the_validated_physical_alias(
    registry_data, verified_settings, monkeypatch, capsys
):
    registry = configure(registry_data, tools=True)
    service, calls = service_for(registry, verified_settings, AGENT_REPLIES)
    main, requested = run_agent(
        monkeypatch, service, ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"]
    )
    main()
    out = capsys.readouterr().out
    assert [r["model"] for r in requested] == ["smoke-auto", "smoke-groq"]
    assert "Requested model: smoke-auto" in out and "Resolved model: smoke-groq" in out
    assert "Final response: Nice is sunny." in out
    # Both turns ran on the selected target only; one provider attempt each.
    assert [url for url, _ in calls] == ["https://api.groq.com/openai/v1/chat/completions"] * 2
    assert ledger(verified_settings) == (["COMMITTED", "COMMITTED"], {"g-shared"})


@pytest.mark.parametrize(
    "argv",
    [
        ["--model", "smoke-auto"],
        ["--model", "smoke-auto", "--allow-resolved", "smoke-openrouter"],
    ],
    ids=["no-allowlist", "selected-not-allowed"],
)
def test_virtual_agent_stops_before_continuation_on_an_unauthorized_alias(
    registry_data, verified_settings, monkeypatch, capsys, argv
):
    registry = configure(registry_data, tools=True)
    service, calls = service_for(registry, verified_settings, AGENT_REPLIES)
    main, requested = run_agent(monkeypatch, service, argv)
    with pytest.raises(SystemExit) as exc:
        main()
    assert "Unexpected resolved model alias" in str(exc.value)
    assert len(requested) == len(calls) == 1  # no continuation request
    assert "smoke-groq" not in capsys.readouterr().out


def test_physical_agent_keeps_exact_alias_validation(
    registry_data, verified_settings, monkeypatch, capsys
):
    registry = configure(registry_data, tools=True)
    service, calls = service_for(registry, verified_settings, AGENT_REPLIES)
    main, requested = run_agent(monkeypatch, service, ["--model", "smoke-groq"])
    main()
    assert [r["model"] for r in requested] == ["smoke-groq", "smoke-groq"]
    assert "Resolved model: smoke-groq" in capsys.readouterr().out
    assert len(calls) == 2


def test_agent_refuses_requested_alias_in_allowlist(monkeypatch):
    main, requested = run_agent(
        monkeypatch, None, ["--model", "smoke-auto", "--allow-resolved", "smoke-auto"]
    )
    with pytest.raises(SystemExit):
        main()
    assert requested == []


@pytest.mark.asyncio
async def test_gateway_still_refuses_tool_history_on_a_virtual_alias(
    registry_data, verified_settings
):
    """Client pinning complements, not replaces, the gateway's own refusal."""
    registry = configure(registry_data, tools=True)
    service, calls = service_for(registry, verified_settings, [])
    request = CompletionRequest.model_validate(
        {
            "model": "smoke-auto",
            "messages": [
                {"role": "user", "content": "x"},
                {"role": "assistant", "content": None, "tool_calls": [CALL]},
                {"role": "tool", "tool_call_id": "call-1", "content": "sunny"},
            ],
            "max_tokens": 16,
        }
    )
    with pytest.raises(UnsupportedCapabilityError):
        await service.complete(request)
    assert calls == [] and ledger(verified_settings) == ([], set())


# --- examples/langchain_tool_agent.py (M06.2) ----------------------------------------


def run_langchain(monkeypatch, service, argv, *, model_name=None):
    """Run the LangChain example; its HTTP client is bridged to the real service.

    ``model_name`` optionally overrides the response ``model`` (malformed-alias cases).
    """
    pytest.importorskip("langchain_openai")
    import langchain_openai

    real = langchain_openai.ChatOpenAI
    requested = []

    def bridge(request):
        body = json.loads(request.content)
        requested.append(body)
        payload = asyncio.run(service.complete(CompletionRequest.model_validate(body)))
        if model_name is not None:
            payload["model"] = model_name
        return httpx.Response(200, json=payload)

    def chat(**kwargs):
        assert kwargs["max_retries"] == 0  # no automatic client retries
        return real(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(bridge)))

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", chat)
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setattr(sys, "argv", ["langchain", "--live", *argv])
    script = runpy.run_path(str(EXAMPLES / "langchain_tool_agent.py"), run_name="lc_under_test")
    return script["main"], requested


def required_tools(registry_data):
    """The LangChain example uses tool_choice "required" on turn one."""
    configure(registry_data, tools=True)  # sets aliases, routing and tool capabilities
    for model in registry_data["models"]:
        if model["provider_id"] == "groq":
            model["upstream_capabilities"]["required_tool_selection"] = True
            model["gateway_capabilities"]["required_tool_selection"] = True
    return Registry(GatewayConfig.model_validate(registry_data))


def test_langchain_physical_workflow_keeps_exact_alias(
    registry_data, verified_settings, monkeypatch, capsys
):
    service, calls = service_for(required_tools(registry_data), verified_settings, AGENT_REPLIES)
    main, requested = run_langchain(monkeypatch, service, ["--model", "smoke-groq"])
    main()
    out = capsys.readouterr().out
    assert [r["model"] for r in requested] == ["smoke-groq", "smoke-groq"]
    assert "Resolved model: smoke-groq" in out and "Final response: Nice is sunny." in out
    assert len(calls) == 2 and ledger(verified_settings) == (
        ["COMMITTED", "COMMITTED"],
        {"g-shared"},
    )


def test_langchain_virtual_workflow_pins_the_validated_physical_alias(
    registry_data, verified_settings, monkeypatch, capsys
):
    service, calls = service_for(required_tools(registry_data), verified_settings, AGENT_REPLIES)
    argv = ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"]
    main, requested = run_langchain(monkeypatch, service, argv)
    main()
    out = capsys.readouterr().out
    # Turn two (with tool history) goes to the physical alias, never the virtual one.
    assert [r["model"] for r in requested] == ["smoke-auto", "smoke-groq"]
    assert any(m["role"] == "tool" for m in requested[1]["messages"])
    assert "Requested model: smoke-auto" in out and "Resolved model: smoke-groq" in out
    assert [url for url, _ in calls] == ["https://api.groq.com/openai/v1/chat/completions"] * 2
    assert ledger(verified_settings) == (["COMMITTED", "COMMITTED"], {"g-shared"})


@pytest.mark.parametrize(
    "argv, model_name",
    [
        (["--model", "smoke-auto"], None),  # virtual without an allowlist
        (["--model", "smoke-auto", "--allow-resolved", "smoke-openrouter"], None),
        (["--model", "smoke-groq"], "smoke-gemini"),  # physical mismatch
        (["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], "smoke-auto"),
        (["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], "openai/gpt-oss-20b"),
        (["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], "g-one"),
        (["--model", "smoke-auto", "--allow-resolved", "smoke-groq"], ""),
    ],
    ids=[
        "no-allowlist",
        "not-allowed",
        "physical-mismatch",
        "virtual-echo",
        "provider-id",
        "target-id",
        "empty",
    ],
)
def test_langchain_rejected_alias_stops_before_the_tool_and_second_request(
    registry_data, verified_settings, monkeypatch, capsys, argv, model_name
):
    service, calls = service_for(required_tools(registry_data), verified_settings, AGENT_REPLIES)
    main, requested = run_langchain(monkeypatch, service, argv, model_name=model_name)
    with pytest.raises(SystemExit) as exc:
        main()
    assert "Unexpected resolved model alias" in str(exc.value)
    assert len(requested) == len(calls) == 1  # no continuation request
    out = capsys.readouterr().out
    assert "Resolved model" not in out and "Final response" not in out
    for leaked in ("openai/gpt-oss-20b", "g-one", "smoke-gemini"):
        assert leaked not in out and leaked not in str(exc.value)


def test_langchain_final_response_must_match_the_pinned_alias(
    registry_data, verified_settings, monkeypatch
):
    service, calls = service_for(required_tools(registry_data), verified_settings, AGENT_REPLIES)
    argv = ["--model", "smoke-auto", "--allow-resolved", "smoke-groq"]
    main, requested = run_langchain(monkeypatch, service, argv)
    seen = []
    original = service.complete

    async def tampered(request, *args, **kwargs):
        payload = await original(request, *args, **kwargs)
        seen.append(payload["model"])
        if len(seen) == 2:
            payload["model"] = "smoke-gemini"
        return payload

    service.complete = tampered
    with pytest.raises(SystemExit):
        main()
    assert len(requested) == 2 and seen == ["smoke-groq", "smoke-groq"]


@pytest.mark.parametrize(
    "argv",
    [
        ["--model", "smoke-auto", "--allow-resolved", "smoke-auto"],
        ["--model", "smoke-auto", "--allow-resolved", "openai/gpt-oss-20b"],
    ],
)
def test_langchain_allowlist_arguments_are_validated_before_any_request(monkeypatch, argv):
    main, requested = run_langchain(monkeypatch, None, argv)
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2 and requested == []
