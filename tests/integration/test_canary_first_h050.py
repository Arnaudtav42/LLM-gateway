"""H05.0: the owner's first-canary client stops early and prints only sanitized records.

The OpenAI SDK talks to an in-memory ``httpx.MockTransport`` (no socket, no gateway, no
provider). Synthetic data only.
"""

import importlib.util
import io
import json
import sys
from pathlib import Path

import httpx
import openai
import pytest

DIR = Path(__file__).resolve().parents[1] / "container_rehearsal"
sys.path.insert(0, str(DIR.parent))  # agent_harness, as staged next to the script
_spec = importlib.util.spec_from_file_location("canary_first", DIR / "canary_first.py")
canary = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(canary)

CALL_ID = "call_synthetic_7f3a"


def completion(alias, *, tool_args=None, content=None, finish="stop"):
    message = {"role": "assistant", "content": content}
    if tool_args is not None:
        message["tool_calls"] = [
            {
                "id": CALL_ID,
                "type": "function",
                "function": {"name": "lookup_record", "arguments": tool_args},
            }
        ]
    return {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion",
        "created": 1,
        "model": alias,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 120, "completion_tokens": 18, "total_tokens": 138},
    }


def run(responses, alias="agent-groq", *, extra=(), stdin=None):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        status, body = responses[len(seen) - 1]
        return httpx.Response(status, json=body)

    client = openai.OpenAI(
        api_key="synthetic-key",
        base_url="http://127.0.0.1:8000/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return canary.main([alias, *extra], client=client, stdin=stdin), seen


def records(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("alias", ["agent-groq", "agent-gemini"])
def test_two_request_exchange(alias, capsys):
    code, seen = run(
        [
            (200, completion(alias, tool_args='{"record_id":"rec-007"}', finish="tool_calls")),
            (200, completion(alias, content="Record rec-007 is at site delta.")),
        ],
        alias,
    )
    assert code == 0 and len(seen) == 2
    assert all(body["model"] == alias and body["stream"] is False for body in seen)
    assert all(body["max_tokens"] == 1024 for body in seen)
    assert seen[0]["tools"] == seen[1]["tools"]
    assert [t["function"]["name"] for t in seen[0]["tools"]] == ["lookup_record"]
    tool_turn = seen[1]["messages"][-1]
    assert tool_turn["role"] == "tool" and tool_turn["tool_call_id"] == CALL_ID
    assert json.loads(tool_turn["content"])["id"] == "rec-007"
    out = records(capsys)
    assert [r["result"] for r in out] == ["PASS", "PASS"]
    assert out[0]["tool_call_valid"] and out[1]["final_answer_present"]
    assert out[1]["usage"]["total_tokens"] == 138
    text = json.dumps(out)
    assert CALL_ID not in text and "rec-007" not in text and "synthetic-key" not in text


@pytest.mark.parametrize(
    "first",
    [
        completion("agent-groq", content="No tool needed."),  # no tool call
        completion("agent-groq", tool_args='{"record_id":"x"}', finish="tool_calls"),  # invalid
        completion("agent-gemini", tool_args='{"record_id":"rec-007"}', finish="tool_calls"),
    ],
    ids=["no_tool_call", "invalid_arguments", "unexpected_alias"],
)
def test_stops_after_unexpected_first_response(first, capsys):
    code, seen = run([(200, first)])
    assert code == 1 and len(seen) == 1
    assert records(capsys)[0]["result"].startswith("STOP")


def test_error_response_stops_without_retry(capsys):
    refusal = {"error": {"code": "zero_cost_policy", "message": "refused", "type": "policy"}}
    code, seen = run([(403, refusal)])
    assert code == 1 and len(seen) == 1
    out = records(capsys)
    assert out == [
        {
            "alias": "agent-groq",
            "error_code": "zero_cost_policy",
            "latency_ms": out[0]["latency_ms"],
            "request": 1,
            "result": "STOP: error response",
            "status": 403,
        }
    ]


def test_rejects_other_aliases():
    with pytest.raises(SystemExit):
        canary.main(["agent-openrouter"], client=object())


# -- H05.1: explicit owner checkpoint between request 1 and request 2 ---------------------
PAUSE = ("--pause-before-request-2",)
FIRST = completion("agent-groq", tool_args='{"record_id":"rec-007"}', finish="tool_calls")
SECOND = completion("agent-groq", content="Record rec-007 is at site delta.")


class Unreadable:
    """A failing request 1 must never reach the pause: reading stdin fails the test."""

    def readline(self):
        raise AssertionError("stdin read although request 1 did not pass")


class Broken:
    def readline(self):
        raise OSError("closed")


def test_pause_continue_preserves_conversation(capsys):
    code, seen = run([(200, FIRST), (200, SECOND)], extra=PAUSE, stdin=io.StringIO("CONTINUE\n"))
    assert code == 0 and len(seen) == 2
    assert seen[1]["messages"][0] == seen[0]["messages"][0]
    assistant, tool_turn = seen[1]["messages"][1], seen[1]["messages"][2]
    assert assistant["role"] == "assistant" and assistant["tool_calls"][0]["id"] == CALL_ID
    assert tool_turn["role"] == "tool" and tool_turn["tool_call_id"] == CALL_ID
    assert json.loads(tool_turn["content"])["id"] == "rec-007"
    assert seen[0]["tools"] == seen[1]["tools"]
    captured = capsys.readouterr()
    out = [json.loads(line) for line in captured.out.splitlines()]
    assert [r["result"] for r in out] == ["PASS", "PASS"]
    assert "PAUSED after request 1" in captured.err and "PAUSED" not in captured.out


@pytest.mark.parametrize("answer", ["", "\n", "continue\n", "yes\n", "CONTINUE now\n"])
def test_pause_anything_but_continue_stops_before_request_2(answer, capsys):
    code, seen = run([(200, FIRST)], extra=PAUSE, stdin=io.StringIO(answer))
    assert code == 1 and len(seen) == 1
    out = records(capsys)
    assert out[0]["result"] == "PASS"
    assert out[1] == {
        "alias": "agent-groq",
        "request": 2,
        "result": "STOP: not continued by the owner",
        "sent": False,
    }


def test_pause_unreadable_stdin_stops(capsys):
    code, seen = run([(200, FIRST)], extra=PAUSE, stdin=Broken())
    assert code == 1 and len(seen) == 1
    assert records(capsys)[1]["sent"] is False


@pytest.mark.parametrize(
    "status,first",
    [
        (200, completion("agent-groq", content="No tool needed.")),
        (200, completion("agent-groq", tool_args='{"record_id":"x"}', finish="tool_calls")),
        (200, completion("agent-gemini", tool_args='{"record_id":"rec-007"}', finish="tool_calls")),
        (403, {"error": {"code": "zero_cost_policy", "message": "refused", "type": "policy"}}),
        (429, {"error": {"code": "provider_rate_limit", "message": "busy", "type": "rate"}}),
    ],
    ids=["no_tool_call", "invalid_arguments", "unexpected_alias", "policy_403", "rate_429"],
)
def test_pause_failed_request_1_never_reaches_the_pause(status, first, capsys):
    code, seen = run([(status, first)], extra=PAUSE, stdin=Unreadable())
    assert code == 1 and len(seen) == 1
    out = records(capsys)
    assert len(out) == 1 and out[0]["result"].startswith("STOP")


@pytest.mark.parametrize(
    "usage",
    [None, {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 0}],
    ids=["absent", "zero_total"],
)
def test_pause_requires_valid_usage_on_request_1(usage, capsys):
    first = dict(FIRST)
    if usage is None:
        first.pop("usage")
    else:
        first["usage"] = usage
    code, seen = run([(200, first)], extra=PAUSE, stdin=Unreadable())
    assert code == 1 and len(seen) == 1
    assert records(capsys)[0]["result"] == "STOP: missing or invalid usage"


@pytest.mark.parametrize("argv", [["agent-groq", "--pause"], ["agent-groq", "x", "y"]])
def test_rejects_unknown_arguments(argv):
    with pytest.raises(SystemExit):
        canary.main(argv, client=object())
