"""H05 first live canary: ONE two-request tool exchange on one physical alias (OWNER-RUN).

Prepared in H05.0; never run by the agent. Live inference: run it only under the owner's
explicit H05 authorization, from the trusted client container that shares the gateway's
network namespace (see docs/hackathon/H05_0_READINESS_REPORT.md, section 9).

    python canary_first.py agent-groq      # then, after review, agent-gemini
    python canary_first.py agent-groq --pause-before-request-2   # H05.1 checkpoint

- H05.1 ``--pause-before-request-2``: after a passing request 1 (which then also needs
  valid usage), the script waits on standard input, with the conversation kept in memory,
  while the owner checks request 1's ledger reservation from another terminal. Only the
  exact line ``CONTINUE`` sends request 2; any other line, end of input or a closed
  standard input stops without sending it. A failing request 1 never reaches the pause.
  The client never sees the ledger.

- Exactly two requests at most, one at a time, OpenAI SDK with ``max_retries=0``, no
  streaming. Request 1 offers one fictional tool (``lookup_record``) on a fictional record;
  request 2 sends the tool result back with the same tool list on the same alias.
- Request 2 is sent only if request 1 returned exactly one valid ``lookup_record`` call
  with ``finish_reason`` ``tool_calls`` on the requested alias. Any error, refusal or
  unexpected shape stops at once: no retry and no fallback.
- One sanitized JSON line per request: alias, HTTP status, finish reason, latency, usage,
  tool-call validation and, on error, the gateway's error code. No prompt, body, tool
  argument, tool-call id or key is printed. The gateway key is read from H05_GATEWAY_KEY.
"""

import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_harness.tools import Toolbox, ToolError  # noqa: E402

ALIASES = ("agent-groq", "agent-gemini")
BASE = "http://127.0.0.1:8000/v1"
MAX_TOKENS = 1024
TOOL = "lookup_record"
PAUSE_FLAG = "--pause-before-request-2"
CONTINUE = "CONTINUE"
PROMPT = (
    "You are testing a tool interface with fictional data. Call the lookup_record tool "
    "exactly once for record rec-007, then answer in one short sentence with its site."
)


def emit(**record):
    print(json.dumps(record, sort_keys=True), flush=True)


def usage_of(reply):
    usage = getattr(reply, "usage", None)
    if usage is None:
        return None
    return {
        "prompt_tokens": usage.prompt_tokens,
        "completion_tokens": usage.completion_tokens,
        "total_tokens": usage.total_tokens,
    }


def send(client, alias, number, messages, tools):
    import openai

    started = time.monotonic()
    try:
        raw = client.chat.completions.with_raw_response.create(
            model=alias, messages=messages, tools=tools, max_tokens=MAX_TOKENS, stream=False
        )
    except openai.APIStatusError as error:
        body = error.body if isinstance(error.body, dict) else {}
        detail = body.get("error", body) if isinstance(body, dict) else {}
        emit(
            request=number,
            alias=alias,
            status=error.status_code,
            error_code=detail.get("code") if isinstance(detail, dict) else None,
            latency_ms=round((time.monotonic() - started) * 1000),
            result="STOP: error response",
        )
        return None
    except openai.APIError as error:
        emit(
            request=number,
            alias=alias,
            status=None,
            error_type=type(error).__name__,
            latency_ms=round((time.monotonic() - started) * 1000),
            result="STOP: no response (treat as ambiguous; review the ledger)",
        )
        return None
    latency = round((time.monotonic() - started) * 1000)
    return raw.http_response.status_code, raw.parse(), latency


def usage_valid(usage):
    """Provider usage reported through the gateway: three non-negative ints, total > 0."""
    return (
        usage is not None
        and all(type(usage[k]) is int and usage[k] >= 0 for k in usage)
        and usage["total_tokens"] > 0
    )


def owner_continues(stdin):
    """H05.1 checkpoint: block until the owner types CONTINUE; anything else stops."""
    print(
        "PAUSED after request 1. Check its ledger reservation from another terminal, then "
        f"type {CONTINUE} and press Enter to send request 2 (anything else stops): ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    try:
        answer = stdin.readline()
    except (OSError, ValueError):
        answer = ""
    return answer.strip() == CONTINUE


def main(argv=None, client=None, stdin=None):
    argv = sys.argv[1:] if argv is None else argv
    alias = argv[0] if len(argv) in (1, 2) else ""
    pause = argv[1:] == [PAUSE_FLAG]
    if alias not in ALIASES or (len(argv) == 2 and not pause):
        sys.exit(f"usage: canary_first.py {{{'|'.join(ALIASES)}}} [{PAUSE_FLAG}]")
    if client is None:
        import openai

        client = openai.OpenAI(
            api_key=os.environ["H05_GATEWAY_KEY"], base_url=BASE, max_retries=0, timeout=120
        )
    box = Toolbox([TOOL], max_result_bytes=2048)
    tools = box.definitions()
    messages = [{"role": "user", "content": PROMPT}]

    sent = send(client, alias, 1, messages, tools)
    if sent is None:
        return 1
    status, reply, latency = sent
    choice = reply.choices[0]
    calls = choice.message.tool_calls or []
    valid = False
    if len(calls) == 1 and calls[0].function.name == TOOL:
        try:
            result = box.execute(TOOL, calls[0].function.arguments)
            valid = True
        except ToolError as error:
            result = json.dumps({"error": error.code})
    usage = usage_of(reply)
    ok = status == 200 and choice.finish_reason == "tool_calls" and valid
    ok = ok and reply.model == alias
    if ok and pause and not usage_valid(usage):
        verdict = "STOP: missing or invalid usage"
        ok = False
    else:
        verdict = "PASS" if ok else "STOP: unexpected tool-call behaviour"
    emit(
        request=1,
        alias=alias,
        status=status,
        model=reply.model,
        finish_reason=choice.finish_reason,
        tool_calls=len(calls),
        tool_call_valid=valid,
        usage=usage,
        latency_ms=latency,
        result=verdict,
    )
    if not ok:
        return 1
    # The conversation (messages, tools, the validated tool result) stays in this process.
    if pause and not owner_continues(sys.stdin if stdin is None else stdin):
        emit(request=2, alias=alias, sent=False, result="STOP: not continued by the owner")
        return 1

    messages.append(choice.message.model_dump(exclude_none=True))
    messages.append({"role": "tool", "tool_call_id": calls[0].id, "content": result})
    sent = send(client, alias, 2, messages, tools)
    if sent is None:
        return 1
    status, reply, latency = sent
    choice = reply.choices[0]
    final = bool((choice.message.content or "").strip())
    ok = status == 200 and choice.finish_reason == "stop" and final
    ok = ok and not choice.message.tool_calls and reply.model == alias
    emit(
        request=2,
        alias=alias,
        status=status,
        model=reply.model,
        finish_reason=choice.finish_reason,
        tool_calls=len(choice.message.tool_calls or []),
        final_answer_present=final,
        usage=usage_of(reply),
        latency_ms=latency,
        result="PASS" if ok else "STOP: unexpected final completion",
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
