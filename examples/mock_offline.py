"""M07.1 offline example: five deterministic mock scenarios through a local gateway.

Run a gateway in MOCK mode (the default) with only a gateway key, then:

    ZEROCOST_GATEWAY_API_KEY=... python examples/mock_offline.py [--client langchain]

No provider key is used or needed. Before any completion the example checks that the
gateway marks its responses as synthetic (``X-ZeroCost-Synthetic: mock``) and stops
otherwise, so it cannot spend a live request by mistake. Clients never retry.
"""

import argparse
import json
import os
import re
from ipaddress import ip_address
from urllib.parse import urlparse

from openai import APIStatusError, OpenAI

DEFAULT_MAX_TOKENS = 64
MAX_TOKENS_LIMIT = 256
SYNTHETIC_HEADER = "x-zerocost-synthetic"
SYNTHETIC_FINGERPRINT = "zerocost-mock-v1"
REQUIRED_ALIASES = ("mock-text", "mock-agent", "mock-json", "mock-rate-limit", "mock-unavailable")
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_weather",
        "description": "Look up synthetic weather",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}
ANSWER_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}, "confidence": {"type": "number"}},
            "required": ["answer", "confidence"],
            "additionalProperties": False,
        },
    },
}


def bounded_tokens(maximum):
    """argparse type: a plain decimal integer from 1 to ``maximum`` (no signs, spaces or _)."""

    def parse(text):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", text) or int(text) > maximum:
            raise argparse.ArgumentTypeError(f"must be an integer from 1 to {maximum}")
        return int(text)

    return parse


def lookup_weather(city):
    """The local tool: deterministic, no I/O. The gateway never executes tools."""
    return f"Synthetic local lookup: {city} is sunny."


def require_synthetic(headers):
    if headers.get(SYNTHETIC_HEADER) != "mock":
        raise SystemExit("Gateway response is not marked synthetic; refusing to continue")


def expect_error(label, status, call):
    try:
        call()
    except APIStatusError as error:
        require_synthetic(error.response.headers)
        if error.status_code != status:
            raise SystemExit(f"{label}: unexpected HTTP {error.status_code}") from None
        code = (error.body or {}).get("code") if isinstance(error.body, dict) else None
        retry_after = error.response.headers.get("retry-after")
        print(f"{label}: HTTP {status} code={code} retry-after={retry_after} (no retry)")
        return
    raise SystemExit(f"{label}: expected HTTP {status}")


def run_openai(client, max_tokens):
    def create(**kwargs):
        raw = client.chat.completions.with_raw_response.create(max_tokens=max_tokens, **kwargs)
        require_synthetic(raw.headers)
        completion = raw.parse()
        if completion.system_fingerprint != SYNTHETIC_FINGERPRINT:
            raise SystemExit("Completion is not marked synthetic; refusing to continue")
        return completion

    text = create(model="mock-text", messages=[{"role": "user", "content": "Hello"}])
    print("text:", text.choices[0].finish_reason, repr(text.choices[0].message.content))

    messages = [{"role": "user", "content": "Use lookup_weather for Nice, then report."}]
    first = create(model="mock-agent", messages=messages, tools=[TOOL], tool_choice="required")
    calls = first.choices[0].message.tool_calls or []
    if len(calls) != 1 or calls[0].function.name != "lookup_weather":
        raise SystemExit("Expected exactly one lookup_weather call")
    arguments = json.loads(calls[0].function.arguments)
    result = lookup_weather(arguments["city"])
    messages.append(first.choices[0].message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": calls[0].id, "content": result})
    final = create(model="mock-agent", messages=messages, tools=[TOOL], tool_choice="none")
    print("tools: call", calls[0].id, "->", repr(final.choices[0].message.content))

    structured = create(
        model="mock-json",
        messages=[{"role": "user", "content": "Answer in JSON."}],
        response_format=ANSWER_FORMAT,
    )
    print("json:", json.loads(structured.choices[0].message.content))

    for alias, status in (("mock-rate-limit", 429), ("mock-unavailable", 503)):
        expect_error(
            alias,
            status,
            lambda alias=alias: client.chat.completions.create(
                model=alias, messages=[{"role": "user", "content": "Hello"}], max_tokens=max_tokens
            ),
        )


def run_langchain(key, base_url, max_tokens):
    os.environ["LANGSMITH_TRACING"] = "false"
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_openai import ChatOpenAI

    def model(alias):
        return ChatOpenAI(
            model=alias, api_key=key, base_url=base_url, max_retries=0, max_tokens=max_tokens
        )

    def synthetic(message):
        if message.response_metadata.get("system_fingerprint") != SYNTHETIC_FINGERPRINT:
            raise SystemExit("Completion is not marked synthetic; refusing to continue")
        return message

    text = synthetic(model("mock-text").invoke([HumanMessage(content="Hello")]))
    print("text:", repr(text.content))

    messages = [HumanMessage(content="Use lookup_weather for Nice, then report.")]
    first = synthetic(
        model("mock-agent").bind_tools([TOOL], tool_choice="required").invoke(messages)
    )
    if len(first.tool_calls) != 1 or first.tool_calls[0]["name"] != "lookup_weather":
        raise SystemExit("Expected exactly one lookup_weather call")
    call = first.tool_calls[0]
    messages += [
        first,
        ToolMessage(content=lookup_weather(call["args"]["city"]), tool_call_id=call["id"]),
    ]
    final = synthetic(model("mock-agent").bind_tools([TOOL], tool_choice="none").invoke(messages))
    print("tools: call", call["id"], "->", repr(final.content))

    structured = synthetic(
        model("mock-json").invoke(
            [HumanMessage(content="Answer in JSON.")], response_format=ANSWER_FORMAT
        )
    )
    print("json:", json.loads(structured.content))

    for alias, status in (("mock-rate-limit", 429), ("mock-unavailable", 503)):
        expect_error(
            alias, status, lambda alias=alias: model(alias).invoke([HumanMessage(content="Hello")])
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--client", choices=("openai", "langchain"), default="openai")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument(
        "--max-tokens",
        type=bounded_tokens(MAX_TOKENS_LIMIT),
        default=DEFAULT_MAX_TOKENS,
        help=f"Synthetic output budget, 1 to {MAX_TOKENS_LIMIT} (default {DEFAULT_MAX_TOKENS})",
    )
    args = parser.parse_args()
    url = urlparse(args.base_url)
    try:
        local = bool(url.hostname and ip_address(url.hostname).is_loopback)
    except ValueError:
        local = url.hostname == "localhost"
    if not local or url.scheme != "http" or url.username or url.password:
        parser.error("a direct local HTTP gateway URL is required")
    key = os.environ.get("ZEROCOST_GATEWAY_API_KEY", "")
    if not key:
        parser.error("Set ZEROCOST_GATEWAY_API_KEY (the gateway key; never a provider key)")
    client = OpenAI(api_key=key, base_url=args.base_url, max_retries=0, timeout=10)
    # Preflight: prove MOCK mode before sending any completion.
    listed = client.models.with_raw_response.list()
    require_synthetic(listed.headers)
    available = {model.id for model in listed.parse().data}
    missing = [alias for alias in REQUIRED_ALIASES if alias not in available]
    if missing:
        raise SystemExit(f"Mock aliases not offered: {', '.join(missing)}")
    if args.client == "openai":
        run_openai(client, args.max_tokens)
    else:
        run_langchain(key, args.base_url, args.max_tokens)
    print("mock_offline: PASS (synthetic, offline, no provider key)")


if __name__ == "__main__":
    main()
