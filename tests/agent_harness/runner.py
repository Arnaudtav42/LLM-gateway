"""A bounded agent loop over the real gateway, with per-request reservation measurements.

The loop terminates explicitly on every budget: turns, upstream requests, request bytes,
tool calls per turn, tool result size and wall-clock time. It executes only the
allowlisted synthetic tools of :mod:`agent_harness.tools`.
"""

import asyncio
import json
from dataclasses import dataclass, field

import openai

from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.quotas.estimator import ApproximateEstimator

from .tools import ToolError


@dataclass(frozen=True)
class Budgets:
    max_turns: int = 4  # model requests in one task
    max_requests: int = 4  # upstream requests observed at the fake provider
    max_tokens: int | None = 64  # per request; None omits the field
    max_request_bytes: int = 65536  # client-side check before sending
    max_tool_calls_per_turn: int = 4
    timeout_seconds: float = 10.0


@dataclass
class Measurement:
    turn: int
    request_bytes: int
    message_count: int
    tool_declaration_bytes: int
    tool_result_bytes: int
    estimated_input_tokens: int
    reserved_output_tokens: int
    total_reserved_tokens: int
    synthetic_reported_tokens: int | None
    state: str
    remaining_tokens: int
    remaining_requests: int


@dataclass
class AgentRun:
    status: str = "running"  # final | budget:<name> | gateway:<status>:<code> | tool:<code>
    turns: int = 0
    final: str | None = None
    models: list = field(default_factory=list)
    measurements: list = field(default_factory=list)
    messages: list = field(default_factory=list)


class GatewayFailure(Exception):
    def __init__(self, status, code):
        super().__init__(f"{status} {code}")
        self.status, self.code = status, code


class OpenAIDriver:
    """OpenAI Python SDK; the returned message object is appended to history unchanged."""

    def __init__(self, client):
        self.client = client

    async def send(self, body):
        try:
            response = await self.client.chat.completions.create(**body)
        except openai.APIStatusError as exc:
            error = (exc.body or {}) if isinstance(exc.body, dict) else {}
            raise GatewayFailure(exc.status_code, error.get("code")) from None
        message = response.choices[0].message
        calls = [
            (call.id, call.function.name, call.function.arguments)
            for call in message.tool_calls or []
        ]
        return message, message.content, calls, response.model


class HTTPDriver:
    """A direct HTTP client that sends and stores plain JSON."""

    def __init__(self, http, key):
        self.http, self.key = http, key

    async def send(self, body):
        response = await self.http.post(
            "/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {self.key}"}
        )
        data = response.json()
        if response.status_code != 200:
            raise GatewayFailure(response.status_code, data.get("error", {}).get("code"))
        message = data["choices"][0]["message"]
        calls = [
            (call["id"], call["function"]["name"], call["function"]["arguments"])
            for call in message.get("tool_calls") or []
        ]
        entry = {k: message[k] for k in ("role", "content", "tool_calls") if k in message}
        return entry, message.get("content"), calls, data["model"]


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


async def run_agent(
    gateway,
    driver,
    *,
    model,
    task,
    toolbox,
    budgets=Budgets(),
    tool_choice=None,
    response_format=None,
    pin_resolved_model=False,
    estimator=None,
):
    """Run one bounded task. Returns an :class:`AgentRun`; never raises on budgets."""
    run = AgentRun(messages=[{"role": "user", "content": task}])
    estimator = estimator or ApproximateEstimator(gateway.settings.quota_estimation_margin_percent)
    tools = toolbox.definitions()
    current_model = model
    try:
        async with asyncio.timeout(budgets.timeout_seconds):
            while True:
                if run.turns >= budgets.max_turns:
                    run.status = "budget:max_turns"
                    return run
                if len(gateway.upstream.bodies) >= budgets.max_requests:
                    run.status = "budget:max_requests"
                    return run
                body = {"model": current_model, "messages": list(run.messages), "tools": tools}
                if budgets.max_tokens is not None:
                    body["max_tokens"] = budgets.max_tokens
                if tool_choice is not None:
                    body["tool_choice"] = tool_choice
                if response_format is not None and run.turns + 1 == budgets.max_turns:
                    body.pop("tools")
                    body["response_format"] = response_format
                plain = json.loads(json.dumps(body, default=_dump))
                if _size(plain) > budgets.max_request_bytes:
                    run.status = "budget:max_request_bytes"
                    return run
                before = len(gateway.reservations())
                run.turns += 1
                try:
                    entry, content, calls, resolved = await driver.send(body)
                except GatewayFailure as failure:
                    run.status = f"gateway:{failure.status}:{failure.code}"
                    _measure(gateway, run, plain, estimator, before)
                    return run
                run.models.append(resolved)
                _measure(gateway, run, plain, estimator, before)
                if pin_resolved_model:
                    current_model = resolved
                run.messages.append(entry)
                if not calls:
                    run.status, run.final = "final", content
                    return run
                if len(calls) > budgets.max_tool_calls_per_turn:
                    run.status = "budget:max_tool_calls_per_turn"
                    return run
                for call_id, name, arguments in calls:
                    try:
                        result = toolbox.execute(name, arguments)
                    except ToolError as error:
                        if error.code == "result_too_large":
                            run.status = "budget:max_tool_result_bytes"
                            return run
                        result = json.dumps({"error": error.code})
                    run.messages.append(
                        {"role": "tool", "tool_call_id": call_id, "content": result}
                    )
    except TimeoutError:
        run.status = "budget:timeout"
        return run


def _dump(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(exclude_unset=True)
    raise TypeError("unserializable")


def _measure(gateway, run, plain, estimator, before):
    rows = gateway.reservations()
    if len(rows) == before:  # refused before any reservation
        return
    reservation_id, target_id, state, _ = rows[-1]
    entries = gateway.entries(reservation_id)
    tokens = next(v for k, v in entries.items() if k.endswith("-tokens"))
    request = CompletionRequest.model_validate(plain)
    remaining = gateway.remaining(target_id, request)
    tool_results = sum(
        len((m.get("content") or "").encode()) for m in plain["messages"] if m["role"] == "tool"
    )
    run.measurements.append(
        Measurement(
            turn=run.turns,
            request_bytes=len(gateway.app.last_body()),
            message_count=len(plain["messages"]),
            tool_declaration_bytes=_size(plain.get("tools") or []),
            tool_result_bytes=tool_results,
            estimated_input_tokens=estimator.estimate_input(request),
            reserved_output_tokens=request.max_tokens,
            total_reserved_tokens=tokens[0],
            synthetic_reported_tokens=tokens[1],
            state=state,
            remaining_tokens=next(v for k, v in remaining.items() if k.endswith("-tokens")),
            remaining_requests=next(v for k, v in remaining.items() if k.endswith("-requests")),
        )
    )
