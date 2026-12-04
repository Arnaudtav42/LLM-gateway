"""Opt-in, bounded two-turn example; the local client executes the function."""

import argparse
import json
import os
import re
import time
from ipaddress import ip_address
from urllib.parse import urlparse

from openai import OpenAI

DEFAULT_MAX_TOKENS = 64
# Per inference request (two requests); explicit --max-tokens only. The gateway still
# applies ZEROCOST_MAX_OUTPUT_TOKENS and the target's maximum_output_tokens.
MAX_TOKENS_LIMIT = 1024
# Public gateway aliases only: no "/" (provider model IDs such as "openai/gpt-oss-20b").
PUBLIC_ALIAS = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


def public_alias(text):
    """argparse type for --allow-resolved: one configured physical public alias."""
    if not PUBLIC_ALIAS.fullmatch(text):
        raise argparse.ArgumentTypeError("must be a configured public alias")
    return text


def resolved_alias(requested, returned, allowed):
    """The physical alias to continue on, or SystemExit.

    Without an allowlist (a physical alias) the gateway must return the requested alias.
    With one (a virtual alias) it must return a different, explicitly authorized
    physical alias. This client-side check does not replace the gateway's own
    authorization and continuation binding.
    """
    if not isinstance(returned, str) or (
        returned != requested if not allowed else returned == requested or returned not in allowed
    ):
        raise SystemExit("Unexpected resolved model alias; not continuing")
    return returned


def bounded_tokens(maximum):
    """argparse type: a plain decimal integer from 1 to ``maximum`` (no signs, spaces or _)."""

    def parse(text):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", text) or int(text) > maximum:
            raise argparse.ArgumentTypeError(f"must be an integer from 1 to {maximum}")
        return int(text)

    return parse


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True, help="Configured tool-capable public alias")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    parser.add_argument("--tool-choice", choices=("required", "auto"), default="required")
    parser.add_argument(
        "--live", action="store_true", help="Explicitly authorize two live requests"
    )
    parser.add_argument(
        "--max-tokens",
        type=bounded_tokens(MAX_TOKENS_LIMIT),
        default=DEFAULT_MAX_TOKENS,
        help=f"Output limit per request, 1 to {MAX_TOKENS_LIMIT} (default {DEFAULT_MAX_TOKENS})",
    )
    parser.add_argument(
        "--allow-resolved",
        action="append",
        type=public_alias,
        default=[],
        metavar="ALIAS",
        help="For a virtual --model: a physical public alias it may resolve to (repeatable)",
    )
    args = parser.parse_args()
    allowed = frozenset(args.allow_resolved)
    if args.model in allowed:
        parser.error("--allow-resolved takes physical public aliases other than --model")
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
        max_tokens=args.max_tokens,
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
    # Continue only on the validated physical alias; a virtual alias cannot carry history.
    physical = resolved_alias(args.model, first.model, allowed)
    print("Requested model:", args.model)
    print("Resolved model:", physical)
    print("Tool:", calls[0].function.name, "call ID:", calls[0].id)
    print("Local result:", result)
    print("First request seconds:", round(first_duration, 3))
    if first.usage:
        print("First usage:", first.usage.model_dump())
    messages.append(message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": calls[0].id, "content": result})
    started = time.monotonic()
    final = client.chat.completions.create(
        model=physical,
        messages=messages,
        tools=tools,
        tool_choice="none",
        max_tokens=args.max_tokens,
    )
    resolved_alias(physical, final.model, frozenset())
    print("Final response:", final.choices[0].message.content)
    print("Second request seconds:", round(time.monotonic() - started, 3))
    if final.usage:
        print("Usage:", final.usage.model_dump())


if __name__ == "__main__":
    main()
