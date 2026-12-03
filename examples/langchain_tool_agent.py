"""Opt-in local LangChain tool workflow; no tool is executed by the gateway."""

import argparse
import os


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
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
            max_tokens=64,
        ).bind_tools([tool], tool_choice=choice)

    messages = [HumanMessage(content="Use lookup_weather for Nice, then report the result.")]
    first = model(args.model, "required").invoke(messages)
    if (
        len(first.tool_calls) != 1
        or first.tool_calls[0]["name"] != "lookup_weather"
        or first.tool_calls[0]["args"] != {"city": "Nice"}
    ):
        raise SystemExit("Expected one allowed tool call with permitted arguments")
    physical = first.response_metadata.get("model_name")
    if not isinstance(physical, str) or not physical:
        raise SystemExit("No physical model alias returned; cannot safely continue")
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
    print("Selected model:", physical)
    print("Tool:", first.tool_calls[0]["name"])
    print("Final response:", final.content)


if __name__ == "__main__":
    main()
