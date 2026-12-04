"""Opt-in local LangChain tool workflow; no tool is executed by the gateway."""

import argparse
import os
import re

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
    """The physical alias to continue on, or SystemExit (same contract as openai_tool_agent).

    Without an allowlist (a physical alias) the gateway must return the requested alias.
    With one (a virtual alias) it must return a different, explicitly authorized
    physical alias. The rejected value is never printed. This client-side check does not
    replace the gateway's own authorization and continuation binding.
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
    parser.add_argument("--model", required=True)
    parser.add_argument("--live", action="store_true")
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
    key = os.environ.get("ZEROCOST_GATEWAY_API_KEY", "")
    if not args.live or not key:
        parser.error("--live and ZEROCOST_GATEWAY_API_KEY are required")
    # Disable optional tracing before importing the framework.
    os.environ["LANGSMITH_TRACING"] = "false"
    from langchain_core.messages import HumanMessage, ToolMessage
    from langchain_openai import ChatOpenAI

    tool = {
        "type": "function",
        "function": {
            "name": "lookup_weather",
            "description": "Synthetic local lookup",
            "parameters": {
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
                "additionalProperties": False,
            },
        },
    }

    def model(alias, choice):
        return ChatOpenAI(
            model=alias,
            api_key=key,
            base_url="http://127.0.0.1:8000/v1",
            max_retries=0,
            max_tokens=args.max_tokens,
        ).bind_tools([tool], tool_choice=choice)

    messages = [HumanMessage(content="Use lookup_weather for Nice, then report the result.")]
    first = model(args.model, "required").invoke(messages)
    if (
        len(first.tool_calls) != 1
        or first.tool_calls[0]["name"] != "lookup_weather"
        or first.tool_calls[0]["args"] != {"city": "Nice"}
    ):
        raise SystemExit("Expected one allowed tool call with permitted arguments")
    # Validate the selected alias before running the local tool; continue only on it.
    # A virtual alias never receives tool history (the gateway refuses it as well).
    physical = resolved_alias(args.model, first.response_metadata.get("model_name"), allowed)
    messages.extend(
        [
            first,
            ToolMessage(
                content="Synthetic local lookup: Nice is sunny.",
                tool_call_id=first.tool_calls[0]["id"],
            ),
        ]
    )
    final = model(physical, "none").invoke(messages)
    resolved_alias(physical, final.response_metadata.get("model_name"), frozenset())
    print("Requested model:", args.model)
    print("Resolved model:", physical)
    print("Tool:", first.tool_calls[0]["name"])
    print("Final response:", final.content)


if __name__ == "__main__":
    main()
