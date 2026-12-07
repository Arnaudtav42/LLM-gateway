"""Scripted fake providers: deterministic upstream behaviour behind the real adapters.

The script decides the next answer from the conversation the gateway actually sent
upstream (the number of assistant turns already in it), so a request that skips or
reorders history is visible to the test. Usage values are **synthetic**: they are a
fixed function of the outbound body size, not provider token counts.
"""

import asyncio
import json
import math
from dataclasses import dataclass, field

import httpx


@dataclass(frozen=True)
class Turn:
    """One scripted model answer.

    ``calls`` is a sequence of ``(name, arguments_json)``. ``text`` is a final answer.
    ``finish`` overrides the finish reason. ``raw_message`` and ``raw_calls`` replace the
    generated message or tool-call objects verbatim (malformed-response scenarios).
    ``fault`` is one of ``timeout``, ``http_429``, ``http_500``, ``http_404``,
    ``malformed_json`` or ``hang`` (waits until cancelled). ``raw_response`` (H02) replaces
    the whole JSON response body verbatim.
    """

    calls: tuple = ()
    text: str | None = None
    finish: str | None = None
    raw_message: dict | None = None
    raw_calls: list | None = None
    fault: str | None = None
    extra_message_fields: dict = field(default_factory=dict)
    raw_response: dict | None = None


def tool_turn(*calls):
    return Turn(calls=tuple(calls))


def final(text="Synthetic final answer."):
    return Turn(text=text)


def synthetic_usage(body_bytes, completion_tokens):
    prompt = math.ceil(body_bytes / 4)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt + completion_tokens,
    }


class ScriptedModel:
    """Serves ``turns`` in order, chosen by the number of prior assistant turns."""

    def __init__(self, turns, *, wire="openai", completion_tokens=12, stream=False):
        if wire not in {"openai", "gemini"}:
            raise ValueError("unknown wire format")
        self.turns = list(turns)
        self.wire, self.completion_tokens, self.stream = wire, completion_tokens, stream
        self.bodies = []
        self.urls = []
        self.started = asyncio.Event()

    # -- request inspection ----------------------------------------------------------
    def turn_index(self, body):
        if self.wire == "gemini":
            return sum(1 for item in body.get("contents", []) if item.get("role") == "model")
        return sum(1 for item in body.get("messages", []) if item.get("role") == "assistant")

    def _turn(self, body):
        index = self.turn_index(body)
        if index >= len(self.turns):
            raise AssertionError(f"script exhausted at turn {index + 1}")
        return index, self.turns[index]

    # -- transport -------------------------------------------------------------------
    async def __call__(self, request):
        body = json.loads(request.content)
        self.bodies.append(body)
        self.urls.append(str(request.url))
        self.started.set()
        index, turn = self._turn(body)
        if turn.fault == "hang":
            await asyncio.sleep(3600)
        if turn.fault == "timeout":
            raise httpx.ReadTimeout("synthetic timeout", request=request)
        if turn.fault in {"http_429", "http_500", "http_404"}:
            status = int(turn.fault[5:])
            return httpx.Response(status, json={"error": {"message": "synthetic"}})
        if turn.fault == "malformed_json":
            return httpx.Response(200, content=b"{not json", headers={"content-type": "json"})
        if turn.raw_response is not None:
            return httpx.Response(200, json=turn.raw_response)
        usage = synthetic_usage(len(request.content), self.completion_tokens)
        if self.wire == "gemini":
            return httpx.Response(200, json=self._gemini(index, turn, usage))
        if self.stream:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=httpx.ByteStream(self._sse(index, turn, usage)),
            )
        return httpx.Response(200, json=self._openai(index, turn, usage))

    def transport(self):
        return httpx.MockTransport(self)

    # -- OpenAI-compatible JSON ------------------------------------------------------
    def _calls(self, index, turn):
        if turn.raw_calls is not None:
            return turn.raw_calls
        return [
            {
                "id": f"call_{index + 1:02d}_{n}",
                "type": "function",
                "function": {"name": name, "arguments": arguments},
            }
            for n, (name, arguments) in enumerate(turn.calls)
        ]

    def _openai(self, index, turn, usage):
        if turn.raw_message is not None:
            message = turn.raw_message
        elif turn.calls or turn.raw_calls is not None:
            message = {"role": "assistant", "content": None, "tool_calls": self._calls(index, turn)}
        else:
            message = {"role": "assistant", "content": turn.text}
        message = {**message, **turn.extra_message_fields}
        finish = turn.finish or ("tool_calls" if message.get("tool_calls") else "stop")
        return {
            "id": f"chatcmpl-synthetic-{index + 1}",
            "created": 1,
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage,
        }

    # -- OpenAI-compatible SSE -------------------------------------------------------
    def _sse(self, index, turn, usage):
        def event(delta, finish=None):
            chunk = {
                "id": f"chatcmpl-synthetic-{index + 1}",
                "object": "chat.completion.chunk",
                "created": 1,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            return b"data: " + json.dumps(chunk).encode() + b"\n\n"

        parts = [event({"role": "assistant"})]
        if turn.calls:
            for n, call in enumerate(self._calls(index, turn)):
                arguments = call["function"]["arguments"]
                middle = len(arguments) // 2
                head = {
                    "index": n,
                    "id": call["id"],
                    "type": "function",
                    "function": {"name": call["function"]["name"], "arguments": arguments[:middle]},
                }
                parts.append(event({"tool_calls": [head]}))
                tail = {"index": n, "function": {"arguments": arguments[middle:]}}
                parts.append(event({"tool_calls": [tail]}))
            parts.append(event({}, turn.finish or "tool_calls"))
        else:
            text = turn.text or ""
            for start in range(0, len(text), 8):
                parts.append(event({"content": text[start : start + 8]}))
            parts.append(event({}, turn.finish or "stop"))
        usage_chunk = {
            "id": f"chatcmpl-synthetic-{index + 1}",
            "object": "chat.completion.chunk",
            "created": 1,
            "choices": [],
            "usage": usage,
        }
        parts.append(b"data: " + json.dumps(usage_chunk).encode() + b"\n\n")
        parts.append(b"data: [DONE]\n\n")
        return b"".join(parts)

    # -- Gemini native generateContent -----------------------------------------------
    def _gemini(self, index, turn, usage):
        if turn.raw_message is not None:
            parts = turn.raw_message["parts"]
        elif turn.calls:
            parts = []
            for n, (name, arguments) in enumerate(turn.calls):
                part = {
                    "functionCall": {
                        "name": name,
                        "args": json.loads(arguments),
                        "id": f"native-{index + 1}-{n}",
                    }
                }
                if n == 0:
                    part["thoughtSignature"] = f"synthetic-signature-{index + 1}"
                parts.append(part)
        else:
            parts = [{"text": turn.text or ""}]
        return {
            "candidates": [
                {
                    "content": {"role": "model", "parts": parts},
                    "finishReason": turn.finish or "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": usage["prompt_tokens"],
                "candidatesTokenCount": usage["completion_tokens"],
                "totalTokenCount": usage["total_tokens"],
            },
        }


def loop_script(turns, *, tool="lookup_record", calls_per_turn=1, final_text=None):
    """A ``turns``-request loop: ``turns - 1`` tool rounds, then a final answer."""
    script = []
    for index in range(turns - 1):
        calls = []
        for n in range(calls_per_turn):
            record = f"rec-{((index * calls_per_turn + n) % 32) + 1:03d}"
            calls.append((tool, json.dumps({"record_id": record}, separators=(",", ":"))))
        script.append(Turn(calls=tuple(calls)))
    script.append(final(final_text or f"Synthetic answer after {turns - 1} tool rounds."))
    return script
