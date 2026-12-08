"""H05.0 A1: exact-model LiteLLM structured-output check (test-only; offline; nothing is sent).

Run inside the exact gateway image, with no network:

    docker run --rm -i --network none --read-only --tmpfs /tmp --cap-drop ALL \\
      --security-opt no-new-privileges --entrypoint python "$IMAGE" - groq/<model> \\
      < tests/container_rehearsal/a1_model_check.py

It captures the body LiteLLM would send for four request shapes and runs the gateway's own
outbound preflight on each. Exit 0 only if every check passes. An offline pass never
establishes live provider support.
"""

import asyncio
import json
import os
import sys

os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
from zerocost_gateway.domain.contracts import CompletionRequest, RoutingTarget
from zerocost_gateway.domain.errors import ZeroCostPolicyError
from zerocost_gateway.providers import litellm_adapter as a

MODEL = sys.argv[1] if len(sys.argv) > 1 else "groq/openai/gpt-oss-20b"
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
RF = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": NESTED}}
HISTORY = [
    {"role": "user", "content": "Find record 2."},
    {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup_record", "arguments": '{"record_id":"rec-002"}'},
            }
        ],
    },
    {"role": "tool", "tool_call_id": "call_1", "content": '{"site":"gamma"}'},
]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_record",
            "description": "Fictional lookup.",
            "parameters": {
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
                "additionalProperties": False,
            },
        },
    }
]
target = RoutingTarget("groq", "agent-groq", "acct", None, "cred", ("scope",), "REF")


class Stop(Exception):
    pass


async def captured(request):
    litellm, base = a._load_litellm()
    provider = a.LiteLLMProvider(MODEL, 3)
    kwargs, _ = provider._kwargs(request, "synthetic-not-a-key")

    class H(base):
        def __init__(self):
            self.data = None

        async def post(self, url, data=None, headers=None, timeout=None, **kw):
            self.data = json.loads(data)
            raise Stop()

    h = H()
    kwargs["client"] = h
    try:
        await litellm.acompletion(**kwargs)
    except Exception:
        pass
    return h.data


async def main():
    litellm, _ = a._load_litellm()
    import importlib.metadata as m

    print(
        "litellm",
        m.version("litellm"),
        "| supports_response_schema",
        litellm.supports_response_schema(model=MODEL),
        "| supports_function_calling",
        litellm.supports_function_calling(model=MODEL),
    )
    cases = {
        "strict nested json_schema": {
            "model": "agent-groq",
            "messages": [{"role": "user", "content": "x"}],
            "max_tokens": 64,
            "response_format": RF,
        },
        "json_schema after tool history": {
            "model": "agent-groq",
            "messages": HISTORY,
            "max_tokens": 64,
            "response_format": RF,
        },
        "json_object": {
            "model": "agent-groq",
            "messages": [{"role": "user", "content": "x"}],
            "max_tokens": 64,
            "response_format": {"type": "json_object"},
        },
        "tool round": {
            "model": "agent-groq",
            "messages": [{"role": "user", "content": "x"}],
            "max_tokens": 64,
            "tools": TOOLS,
        },
    }
    ok = True
    for name, body in cases.items():
        request = CompletionRequest.model_validate(body)
        sent = await captured(request)
        expected = request.response_format.upstream() if request.response_format else None
        rf = sent.get("response_format")
        checks = {
            "response_format_preserved": rf == expected,
            "strict_preserved": expected is None
            or expected.get("type") != "json_schema"
            or rf["json_schema"].get("strict") is True,
            "nested_not_weakened": expected is None
            or expected.get("type") != "json_schema"
            or rf["json_schema"]["schema"] == expected["json_schema"]["schema"],
            "no_json_tool_call": "json_tool_call" not in json.dumps(sent),
            "tools_exact": sent.get("tools")
            == (
                [t.model_dump(exclude_none=True) for t in request.tools] if request.tools else None
            ),
        }
        try:
            await a.LiteLLMProvider(MODEL, 3).authorize_outbound(
                request, target, "synthetic-not-a-key"
            )
            checks["outbound_contract_authorized"] = True
        except ZeroCostPolicyError:
            checks["outbound_contract_authorized"] = False
        ok &= all(checks.values())
        print(f"{name}: " + ", ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in checks.items()))
    print("A1 RESULT:", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


asyncio.run(main())
