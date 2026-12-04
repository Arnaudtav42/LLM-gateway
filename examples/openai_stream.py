"""Opt-in streaming example against the local gateway; it never executes tools."""

import argparse
import json
import os
import re

from openai import OpenAI, OpenAIError

DEFAULT_MAX_TOKENS = 64
MAX_TOKENS_LIMIT = 256  # explicit --max-tokens only; the gateway still applies its own caps


def bounded_tokens(maximum):
    """argparse type: a plain decimal integer from 1 to ``maximum`` (no signs, spaces or _)."""

    def parse(text):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", text) or int(text) > maximum:
            raise argparse.ArgumentTypeError(f"must be an integer from 1 to {maximum}")
        return int(text)

    return parse


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--tools", action="store_true")
    parser.add_argument(
        "--max-tokens",
        type=bounded_tokens(MAX_TOKENS_LIMIT),
        default=DEFAULT_MAX_TOKENS,
        help=f"Output token limit, 1 to {MAX_TOKENS_LIMIT} (default {DEFAULT_MAX_TOKENS})",
    )
    args = parser.parse_args()
    key = os.environ.get("ZEROCOST_GATEWAY_API_KEY", "")
    if not args.live or not key:
        parser.error("--live and ZEROCOST_GATEWAY_API_KEY are required")
    client = OpenAI(api_key=key, base_url="http://127.0.0.1:8000/v1", max_retries=0, timeout=30)
    payload = {
        "model": args.model,
        "messages": [{"role": "user", "content": "Say hello."}],
        "max_tokens": args.max_tokens,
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
