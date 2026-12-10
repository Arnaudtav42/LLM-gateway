"""Bounded evidence-triage worker: a generic hackathon application client (synthetic data).

The LLM-calling part of an application, written as a batch worker that runs next to the
gateway (see docs/hackathon/APP_INTEGRATION_GUIDE.md). It needs only ``openai`` and the
standard library, and never sees a provider key, the ledger or the registry.

    # offline (synthetic gateway): examples/agents/triage_worker_offline.py
    # live (owner only, inside a container sharing the gateway's network namespace):
    GATEWAY_API_KEY=... python triage_worker.py [--input DIR] [--max-requests N]

What it shows:

- **Bounded extracts.** Each input is cut to ``MAX_EXTRACT_BYTES`` before use.
- **Size estimate before submission.** :func:`estimate_reservation` mirrors the gateway's
  conservative reservation (about 1.25 x request bytes + ``max_tokens``). A request that
  could never fit the 8,000 tokens/60 s budget is not sent.
- **Native tool calling.** One allowlisted, validated tool over synthetic data.
- **Physical model affinity.** The first answer's ``model`` pins the task; every later
  turn uses it, and any change stops the task.
- **Local quota exhaustion.** A 429 stops the task (no retry) and records ``Retry-After``.
- **Independent tasks.** Each task is a new conversation with its own budget. After a
  quota stop or an unavailable model, later tasks start on the next *allowed* alias, or
  are deferred; a running task is never moved, and nothing is retried automatically.
"""

import argparse
import asyncio
import json
import math
import os
import sys
from pathlib import Path

BASE_URL = "http://127.0.0.1:8000/v1"
ALIASES = ("agent-groq",)  # physical aliases this application accepts, in preference order
MAX_TOKENS = 1024
TOKENS_PER_MINUTE = 8000  # the local per-minute token limit a single request must fit in
SAFETY_MARGIN = 500  # the gateway's own serialization may differ slightly from ours
MAX_EXTRACT_BYTES = 1500
MAX_REQUESTS_PER_TASK = 4
MAX_TOOL_CALLS_PER_TASK = 3
MAX_ANSWER_CHARS = 400
MAX_RESULT_BYTES = 1024  # a tool result larger than this is replaced by an error object

# Fictional artifacts: no real system, person or case.
ARTIFACTS = {
    "art-001": {"id": "art-001", "kind": "auth-log", "host": "host-a", "failed_logins": 14},
    "art-002": {"id": "art-002", "kind": "proc-list", "host": "host-a", "unsigned": 2},
    "art-003": {"id": "art-003", "kind": "net-flow", "host": "host-b", "external_peers": 5},
}
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "lookup_artifact",
            "description": "Return the parsed metadata of one fictional evidence artifact.",
            "parameters": {
                "type": "object",
                "properties": {"artifact_id": {"type": "string", "pattern": "^art-[0-9]{3}$"}},
                "required": ["artifact_id"],
                "additionalProperties": False,
            },
        },
    }
]
SYSTEM = (
    "You triage fictional evidence extracts. Call lookup_artifact once for the artifact "
    "named in the extract, then answer in at most two sentences."
)
SAMPLE_TASKS = [
    {"id": "task-1", "extract": "Extract from art-001: repeated failed logins on host-a."},
]


def bound_extract(text, limit=MAX_EXTRACT_BYTES):
    """Cut ``text`` to ``limit`` UTF-8 bytes on a character boundary."""
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[: limit - 16].decode("utf-8", "ignore") + " [truncated]"


def estimate_reservation(messages, tools, max_tokens):
    """Upper estimate of the tokens the gateway will reserve for this request."""
    size = sum(len(json.dumps(m, ensure_ascii=False).encode()) + 16 for m in messages) + 8
    if tools:
        size += len(json.dumps(tools, ensure_ascii=False).encode())
    return math.ceil(size * 1.25) + max_tokens


def fits(messages, tools, max_tokens=MAX_TOKENS):
    return estimate_reservation(messages, tools, max_tokens) <= TOKENS_PER_MINUTE - SAFETY_MARGIN


def run_tool(name, arguments):
    """Run the one allowlisted tool; anything else is refused and never executed."""
    try:
        args = json.loads(arguments)
    except (TypeError, ValueError):
        return json.dumps({"error": "invalid_arguments"}), False
    if name != "lookup_artifact" or not isinstance(args, dict) or set(args) != {"artifact_id"}:
        return json.dumps({"error": "refused"}), False
    artifact = ARTIFACTS.get(args["artifact_id"])
    if artifact is None:
        return json.dumps({"error": "unknown_artifact"}), False
    text = json.dumps(artifact, separators=(",", ":"), sort_keys=True)
    if len(text.encode()) > MAX_RESULT_BYTES:
        return json.dumps({"error": "result_too_large"}), False
    return text, True


def _error_code(error):
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict):
            return inner.get("code")
    return None


async def run_task(client, task, alias, *, accepted=ALIASES, max_requests=MAX_REQUESTS_PER_TASK):
    """One independent task on one physical alias. Returns a sanitized result dict."""
    import openai

    result = {"task": task["id"], "alias": alias, "requests": 0, "tool_calls": 0}
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": bound_extract(task["extract"])},
    ]
    pinned = None
    for _ in range(max_requests):
        if not fits(messages, TOOLS):
            return {**result, "status": "too_large"}  # never sent
        result["requests"] += 1
        try:
            reply = await client.chat.completions.create(
                model=pinned or alias, messages=messages, tools=TOOLS, max_tokens=MAX_TOKENS
            )
        except openai.RateLimitError as error:
            retry = error.response.headers.get("retry-after") if error.response else None
            return {
                **result,
                "status": "quota_exhausted",
                "code": _error_code(error),
                "retry_after": retry,
            }
        except openai.APIStatusError as error:
            status = "policy_refused" if error.status_code in (401, 403) else "refused"
            if error.status_code >= 500:
                status = "unavailable"  # ambiguous: may have reached the provider; no retry
            return {
                **result,
                "status": status,
                "http": error.status_code,
                "code": _error_code(error),
            }
        except (openai.APIConnectionError, openai.APITimeoutError):
            return {**result, "status": "unavailable"}
        if pinned is None:
            if reply.model not in accepted:
                return {**result, "status": "unexpected_model"}
            pinned = result["pinned"] = reply.model
        elif reply.model != pinned:
            return {**result, "status": "affinity_lost"}
        choice = reply.choices[0]
        if choice.finish_reason == "length":
            return {**result, "status": "length"}
        calls = choice.message.tool_calls or []
        if not calls:
            answer = (choice.message.content or "").strip()
            return {
                **result,
                "status": "final" if answer else "empty",
                "answer": answer[:MAX_ANSWER_CHARS],
            }
        if result["tool_calls"] + len(calls) > MAX_TOOL_CALLS_PER_TASK:
            return {**result, "status": "tool_budget"}
        messages.append(choice.message.model_dump(exclude_none=True))
        for call in calls:
            content, ok = run_tool(call.function.name, call.function.arguments)
            result["tool_calls"] += 1
            messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
    return {**result, "status": "request_budget"}


async def run_tasks(client, tasks, aliases=ALIASES, **kwargs):
    """Independent tasks in order. An alias that ran out of quota or became unavailable is
    not used for later tasks; when none is left, the remaining tasks are deferred."""
    usable, results = list(aliases), []
    for task in tasks:
        if not usable:
            results.append({"task": task["id"], "status": "deferred", "requests": 0})
            continue
        outcome = await run_task(client, task, usable[0], accepted=tuple(aliases), **kwargs)
        results.append(outcome)
        if outcome["status"] in {"quota_exhausted", "unavailable"}:
            usable.pop(0)
    return results


def load_tasks(directory):
    tasks = []
    for path in sorted(Path(directory).glob("*.txt"))[:20]:
        tasks.append({"id": path.stem[:64], "extract": path.read_text("utf-8", "replace")})
    return tasks


def main(argv=None):
    import openai

    parser = argparse.ArgumentParser(description="bounded evidence-triage worker")
    parser.add_argument("--input", help="directory of .txt extracts (default: built-in sample)")
    parser.add_argument(  # may lower the per-task budget, never raise it
        "--max-requests",
        type=int,
        default=MAX_REQUESTS_PER_TASK,
        choices=range(1, MAX_REQUESTS_PER_TASK + 1),
    )
    args = parser.parse_args(argv)
    tasks = load_tasks(args.input) if args.input else SAMPLE_TASKS
    client = openai.AsyncOpenAI(
        api_key=os.environ["GATEWAY_API_KEY"], base_url=BASE_URL, max_retries=0, timeout=120
    )
    for outcome in asyncio.run(run_tasks(client, tasks, max_requests=args.max_requests)):
        print(json.dumps(outcome, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
