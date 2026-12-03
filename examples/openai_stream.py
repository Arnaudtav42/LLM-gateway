"""Opt-in streaming example against the local gateway; it never executes tools."""

import argparse
import json
import os

from openai import OpenAI, OpenAIError


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--tools", action="store_true")
    args = parser.parse_args()
    key = os.environ.get("ZEROCOST_GATEWAY_API_KEY", "")
    if not args.live or not key:
        parser.error("--live and ZEROCOST_GATEWAY_API_KEY are required")
    client = OpenAI(api_key=key, base_url="http://127.0.0.1:8000/v1", max_retries=0, timeout=30)
    payload = {
        "model": args.model,
        "messages": [{"role": "user", "content": "Say hello."}],
        "max_tokens": 64,
        "stream": True,
    }
    if args.tools:
        payload["messages"] = [{"role": "user", "content": "Call the lookup function."}]
        payload["tool_choice"] = "required"
        payload["tools"] = [
            {
                "type": "function",
                "function": {"name": "lookup", "parameters": {"type": "object", "properties": {}}},
            }
        ]
    calls = {}
    try:
        with client.chat.completions.create(**payload) as stream:
            for chunk in stream:
                for choice in chunk.choices:
                    if choice.delta.content:
                        print(choice.delta.content, end="", flush=True)
                    for call in choice.delta.tool_calls or []:
                        item = calls.setdefault(call.index, {"id": "", "name": "", "arguments": ""})
                        item["id"] += call.id or ""
                        if call.function:
                            item["name"] += call.function.name or ""
                            item["arguments"] += call.function.arguments or ""
                if chunk.usage:
                    print("\nUsage:", chunk.usage.model_dump())
    except OpenAIError:
        raise SystemExit("Stream failed or was interrupted") from None
    for item in calls.values():
        try:
            json.loads(item["arguments"])
        except ValueError:
            raise SystemExit("Invalid streamed tool arguments") from None
        print("\nTool call:", item)
    print()


if __name__ == "__main__":
    main()
