"""Opt-in, bounded two-turn example; the local client executes the function."""

import argparse
import json
import os
import time
from ipaddress import ip_address
from urllib.parse import urlparse

from openai import OpenAI


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="Configured tool-capable public alias")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--tool-choice", choices=("required", "auto"), default="required")
    parser.add_argument(
        "--live", action="store_true", help="Explicitly authorize two live requests"
    )
    args = parser.parse_args()
    url = urlparse(args.base_url)
    try:
        local = bool(url.hostname and ip_address(url.hostname).is_loopback)
    except ValueError:
        local = url.hostname == "localhost"
    if not args.live or not local or url.scheme != "http" or url.username or url.password:
        parser.error("--live and a direct local HTTP gateway URL are required")
    gateway_key = os.environ.get("ZEROCOST_GATEWAY_API_KEY", "")
    if not gateway_key:
        parser.error("Set ZEROCOST_GATEWAY_API_KEY in this shell")
    tools = [
        {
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
    ]
    messages = [{"role": "user", "content": "Use lookup_weather for Nice, then report the result."}]
    client = OpenAI(api_key=gateway_key, base_url=args.base_url, max_retries=0, timeout=30)
    started = time.monotonic()
    first = client.chat.completions.create(
        model=args.model,
        messages=messages,
        tools=tools,
        tool_choice=args.tool_choice,
        max_tokens=64,
    )
    first_duration = time.monotonic() - started
    message = first.choices[0].message
    calls = message.tool_calls or []
    if len(calls) != 1 or calls[0].function.name != "lookup_weather":
        raise SystemExit("Expected exactly one allowed tool call")
    try:
        arguments = json.loads(calls[0].function.arguments)
    except (ValueError, RecursionError):
        raise SystemExit("Invalid tool arguments") from None
    if arguments != {"city": "Nice"}:
        raise SystemExit("Tool arguments not permitted")
    result = "Synthetic local lookup: Nice is sunny."
    print("Selected model:", first.model)
    print("Tool:", calls[0].function.name, "call ID:", calls[0].id)
    print("Local result:", result)
    print("First request seconds:", round(first_duration, 3))
    if first.usage:
        print("First usage:", first.usage.model_dump())
    messages.append(message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": calls[0].id, "content": result})
    started = time.monotonic()
    final = client.chat.completions.create(
        model=first.model, messages=messages, tools=tools, tool_choice="none", max_tokens=64
    )
    print("Final response:", final.choices[0].message.content)
    print("Second request seconds:", round(time.monotonic() - started, 3))
    if final.usage:
        print("Usage:", final.usage.model_dump())


if __name__ == "__main__":
    main()
