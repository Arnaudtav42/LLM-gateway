"""M06-V: bounded, explicitly selected output budgets in the owner-run examples.

No example reaches a network: the OpenAI and LangChain clients are replaced by recording
stubs, and the smoke client's opener is stubbed.
"""

import json
import runpy
import sys
import types
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).parents[2] / "examples"


def load(name):
    return runpy.run_path(str(EXAMPLES / f"{name}.py"), run_name="example_under_test")


@pytest.mark.parametrize(
    "name, default, maximum",
    [
        ("smoke_groq", 16, 256),
        ("openai_stream", 64, 256),
        ("openai_tool_agent", 64, 1024),
        ("langchain_tool_agent", 64, 1024),
    ],
)
def test_budget_constants_and_parser(name, default, maximum):
    module = load(name)
    assert module["DEFAULT_MAX_TOKENS"] == default and module["MAX_TOKENS_LIMIT"] == maximum
    parse = module["bounded_tokens"](maximum)
    assert parse("1") == 1 and parse(str(maximum)) == maximum
    for invalid in ("0", str(maximum + 1), "-1", "+64", " 64", "64 ", "1_0", "0x10", "6.4", ""):
        with pytest.raises(Exception) as exc:
            parse(invalid)
        assert type(exc.value).__name__ == "ArgumentTypeError"


class RecordingOpenAI:
    created = []
    instances = 0

    def __init__(self, **kwargs):
        RecordingOpenAI.instances += 1
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        RecordingOpenAI.created.append(kwargs)
        raise SystemExit("stub stops after recording")


@pytest.fixture
def recording_openai(monkeypatch):
    RecordingOpenAI.created, RecordingOpenAI.instances = [], 0
    monkeypatch.setattr("openai.OpenAI", RecordingOpenAI)
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    return RecordingOpenAI


def run(monkeypatch, name, args):
    monkeypatch.setattr(sys, "argv", [name, *args])
    with pytest.raises(SystemExit) as exc:
        load(name)["main"]()
    return exc.value


@pytest.mark.parametrize(
    "name, extra, default, maximum",
    [
        ("openai_stream", ["--live"], 64, 256),
        ("openai_tool_agent", ["--live"], 64, 1024),
    ],
)
def test_openai_examples_default_explicit_and_rejected_budgets(
    monkeypatch, recording_openai, name, extra, default, maximum
):
    run(monkeypatch, name, ["--model", "smoke-groq", *extra])
    assert recording_openai.created[-1]["max_tokens"] == default
    run(monkeypatch, name, ["--model", "smoke-groq", *extra, "--max-tokens", str(maximum)])
    assert recording_openai.created[-1]["max_tokens"] == maximum
    sent = len(recording_openai.created)
    for invalid in (str(maximum + 1), "0", "abc"):
        error = run(monkeypatch, name, ["--model", "smoke-groq", *extra, "--max-tokens", invalid])
        assert error.code == 2  # argparse usage error, before any client exists
    assert len(recording_openai.created) == sent


def test_tool_agent_applies_the_budget_to_both_requests(monkeypatch):
    created = []

    def response(message):
        return types.SimpleNamespace(
            model="smoke-groq", usage=None, choices=[types.SimpleNamespace(message=message)]
        )

    call = types.SimpleNamespace(
        id="call-1",
        function=types.SimpleNamespace(name="lookup_weather", arguments='{"city": "Nice"}'),
    )
    first = types.SimpleNamespace(
        tool_calls=[call], model_dump=lambda **_: {"role": "assistant", "content": None}
    )
    final = types.SimpleNamespace(content="Nice is sunny.")

    class Client:
        def __init__(self, **kwargs):
            self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

        def create(self, **kwargs):
            created.append(kwargs)
            return response(first if len(created) == 1 else final)

    monkeypatch.setattr("openai.OpenAI", Client)
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setattr(
        sys, "argv", ["agent", "--model", "smoke-groq", "--live", "--max-tokens", "1024"]
    )
    load("openai_tool_agent")["main"]()
    assert [item["max_tokens"] for item in created] == [1024, 1024]


def test_langchain_example_budget(monkeypatch):
    recorded = []

    class ChatOpenAI:
        def __init__(self, **kwargs):
            recorded.append(kwargs)

        def bind_tools(self, *args, **kwargs):
            return self

        def invoke(self, messages):
            raise SystemExit("stub stops after recording")

    fake = types.ModuleType("langchain_openai")
    fake.ChatOpenAI = ChatOpenAI
    monkeypatch.setitem(sys.modules, "langchain_openai", fake)
    pytest.importorskip("langchain_core")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    run(monkeypatch, "langchain_tool_agent", ["--model", "smoke-groq", "--live"])
    assert recorded[-1]["max_tokens"] == 64
    run(
        monkeypatch,
        "langchain_tool_agent",
        ["--model", "smoke-groq", "--live", "--max-tokens", "1024"],
    )
    assert recorded[-1]["max_tokens"] == 1024
    count = len(recorded)
    assert (
        run(
            monkeypatch,
            "langchain_tool_agent",
            ["--model", "smoke-groq", "--live", "--max-tokens", "1025"],
        ).code
        == 2
    )
    assert len(recorded) == count


def test_smoke_client_cli_budget(monkeypatch, capsys):
    sent = []

    class Response:
        status = 200

        def read(self, _):
            return json.dumps(
                {
                    "object": "chat.completion",
                    "model": "smoke-openrouter",
                    "choices": [
                        {"message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}
                    ],
                    "usage": None,
                }
            ).encode()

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
    for argv, expected in (
        (["--model", "smoke-openrouter"], 16),
        (["--model", "smoke-openrouter", "--max-tokens", "256"], 256),
    ):
        monkeypatch.setattr(sys, "argv", ["smoke", *argv])
        runpy.run_path(str(EXAMPLES / "smoke_groq.py"), run_name="__main__")
        assert sent[-1]["max_tokens"] == expected
    monkeypatch.setattr(
        sys, "argv", ["smoke", "--model", "smoke-openrouter", "--max-tokens", "257"]
    )
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(EXAMPLES / "smoke_groq.py"), run_name="__main__")
    assert exc.value.code == 2 and len(sent) == 2
    assert "synthetic-gateway-key" not in capsys.readouterr().out
