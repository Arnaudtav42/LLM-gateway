"""H05.0: the owner's first-canary client stops early and prints only sanitized records.

The OpenAI SDK talks to an in-memory ``httpx.MockTransport`` (no socket, no gateway, no
provider). Synthetic data only.
"""

import importlib.util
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


def run(responses, alias="agent-groq"):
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
    return canary.main([alias], client=client), seen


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
