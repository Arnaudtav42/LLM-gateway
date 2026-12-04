"""Deterministic offline mock engine (M07.1).

The engine is pure: no network, transport, provider adapter, credential, quota
reservation, cooldown, routing statistic, clock, randomness, filesystem access, eval or
tool execution. Every output is a function of the validated request and the fixed
scenario catalog below, which is trusted code: clients cannot add, select or authorize
scenarios other than by naming one of these aliases.

Successful outputs are built as an OpenAI-shaped payload and passed through the same
``normalize_response`` shape validation used for live non-streaming responses; the
``mock-invalid`` scenario feeds that validation a malformed payload, so it exercises the
existing malformed-response path and can never produce a malformed success.
"""

import hashlib
import json
import math
from dataclasses import dataclass
from types import MappingProxyType

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from jsonschema.exceptions import ValidationError as JSONSchemaValidationError

from zerocost_gateway.domain.contracts import (
    CompletionRequest,
    CompletionResult,
    NamedToolChoice,
)
from zerocost_gateway.domain.errors import (
    InvalidRequestError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    UnsupportedCapabilityError,
)

# Gateway-level marking of synthetic output (documented in docs/ARCHITECTURE.md).
SYNTHETIC_HEADER = "X-ZeroCost-Synthetic"
SYNTHETIC_HEADER_VALUE = "mock"
SYNTHETIC_FINGERPRINT = "zerocost-mock-v1"
# Synthetic budget unit: one output "token" is 4 UTF-8 bytes. Never provider usage.
BYTES_PER_SYNTHETIC_TOKEN = 4
MOCK_RETRY_AFTER_SECONDS = 1

TEXT_RESPONSE = "Synthetic response from the ZeroCost mock engine."
TOOL_FINAL_RESPONSE = "Synthetic final answer after the tool result."
TRUNCATION_FILLER = "synthetic "
JSON_OBJECT_RESPONSE = {"result": "synthetic"}

# Structured-output and tool-argument synthesis support only this JSON Schema subset.
SUPPORTED_SCHEMA_KEYWORDS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "enum",
        "const",
        "description",
        "title",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
    }
)
SUPPORTED_TYPES = frozenset({"object", "array", "string", "integer", "number", "boolean", "null"})
MAX_SYNTHETIC_ITEMS = 8
MAX_SYNTHETIC_STRING = 256


@dataclass(frozen=True)
class MockScenario:
    alias: str
    kind: str
    description: str


MOCK_SCENARIOS = MappingProxyType(
    {
        scenario.alias: scenario
        for scenario in (
            MockScenario("mock-text", "text-success", "Deterministic text answer."),
            MockScenario(
                "mock-agent",
                "tool-success",
                "One declared function: a tool call, then a final answer after its result.",
            ),
            MockScenario(
                "mock-json", "structured-output", "JSON object or supported JSON Schema subset."
            ),
            MockScenario("mock-rate-limit", "rate-limit", "Sanitized 429; no cooldown recorded."),
            MockScenario("mock-unavailable", "provider-unavailable", "Sanitized 503."),
            MockScenario("mock-timeout", "timeout", "Sanitized 504 without waiting."),
            MockScenario(
                "mock-invalid", "invalid-response", "Malformed payload rejected as a 502."
            ),
            MockScenario(
                "mock-truncated", "truncated-response", "finish_reason=length at the budget."
            ),
        )
    }
)

_ERROR_KINDS = frozenset({"rate-limit", "provider-unavailable", "timeout", "invalid-response"})


def _digest(request: CompletionRequest) -> str:
    canonical = json.dumps(
        request.model_dump(mode="json", by_alias=True),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(b"zerocost-mock-v1\0" + canonical.encode()).hexdigest()


def _budget_bytes(request: CompletionRequest) -> int:
    return request.max_tokens * BYTES_PER_SYNTHETIC_TOKEN


def _fit(text: str, budget: int) -> tuple[str, str]:
    """Cut ``text`` to ``budget`` UTF-8 bytes; report ``length`` when it was cut."""
    data = text.encode()
    if len(data) <= budget:
        return text, "stop"
    return data[:budget].decode(errors="ignore"), "length"


def synthesize(schema, depth=0):
    """A deterministic instance of a schema in the supported subset, or ValueError."""
    if not isinstance(schema, dict) or depth > 16:
        raise ValueError("unsupported schema")
    if set(schema) - SUPPORTED_SCHEMA_KEYWORDS:
        raise ValueError("unsupported schema keyword")
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        if not isinstance(schema["enum"], list) or not schema["enum"]:
            raise ValueError("unsupported enum")
        return schema["enum"][0]
    kind = schema.get("type")
    if not isinstance(kind, str) or kind not in SUPPORTED_TYPES:
        raise ValueError("unsupported type")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        if not isinstance(properties, dict) or not isinstance(required, list):
            raise ValueError("unsupported object")
        if schema.get("additionalProperties", False) not in (True, False):
            raise ValueError("unsupported additionalProperties")
        if any(name not in properties for name in required):
            raise ValueError("required property is not declared")
        return {name: synthesize(properties[name], depth + 1) for name in required}
    if kind == "array":
        count = schema.get("minItems", 0)
        if type(count) is not int or not 0 <= count <= MAX_SYNTHETIC_ITEMS:
            raise ValueError("unsupported array size")
        if count and "items" not in schema:
            raise ValueError("array items are not declared")
        return [synthesize(schema["items"], depth + 1) for _ in range(count)]
    if kind == "string":
        minimum, maximum = schema.get("minLength", 0), schema.get("maxLength")
        if type(minimum) is not int or not 0 <= minimum <= MAX_SYNTHETIC_STRING:
            raise ValueError("unsupported string length")
        value = "mock" if minimum <= 4 else "m" * minimum
        if maximum is not None:
            if type(maximum) is not int or maximum < minimum:
                raise ValueError("unsupported string length")
            value = value[:maximum]
        return value
    if kind in ("integer", "number"):
        low, high = schema.get("minimum"), schema.get("maximum")
        for bound in (low, high):
            if bound is not None and (type(bound) not in (int, float) or not math.isfinite(bound)):
                raise ValueError("unsupported numeric bound")
        value = 0
        if low is not None and low > 0:
            value = math.ceil(low)
        elif high is not None and high < 0:
            value = math.floor(high)
        return value
    if kind == "boolean":
        return False
    return None


def _instance(schema, budget_bytes) -> str:
    try:
        value = synthesize(schema)
        Draft202012Validator(schema).validate(value)
    except (ValueError, TypeError, RecursionError, SchemaError, JSONSchemaValidationError):
        raise UnsupportedCapabilityError() from None
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    if len(text.encode()) > budget_bytes:
        # A cut JSON document would be a malformed success; refuse instead.
        raise UnsupportedCapabilityError()
    return text


class MockEngine:
    """Answers only aliases in ``MOCK_SCENARIOS``; capability checks stay explicit."""

    def __init__(self, settings):
        self.settings = settings

    @staticmethod
    def aliases() -> list[str]:
        return list(MOCK_SCENARIOS)

    def complete(self, request: CompletionRequest) -> CompletionResult:
        scenario = MOCK_SCENARIOS[request.model]
        from zerocost_gateway.security.dispatch import enforce_request_limits

        if request.stream:
            # Synthetic streaming is not part of M07.1.
            raise UnsupportedCapabilityError()
        if not 1 <= request.max_tokens <= self.settings.max_output_tokens:
            raise InvalidRequestError()
        enforce_request_limits(self.settings, request)
        kind = scenario.kind
        structured = request.response_format is not None and request.response_format.type in {
            "json_object",
            "json_schema",
        }
        if kind not in _ERROR_KINDS:
            if kind == "tool-success":
                final_turn = request.messages[-1].role == "tool"
                if (
                    structured
                    or len(request.tools or []) != 1
                    or (request.tool_choice == "none" and not final_turn)
                ):
                    raise UnsupportedCapabilityError()
            elif kind == "structured-output":
                if not structured:
                    raise UnsupportedCapabilityError()
            elif request.uses_tools() or structured:
                raise UnsupportedCapabilityError()
        if kind == "rate-limit":
            raise ProviderRateLimitError(retry_after=MOCK_RETRY_AFTER_SECONDS)
        if kind == "provider-unavailable":
            raise ProviderUnavailableError()
        if kind == "timeout":
            raise ProviderTimeoutError()
        digest = _digest(request)
        identity = {"id": f"chatcmpl-mock-{digest[:24]}", "created": 0}
        if kind == "invalid-response":
            return self._normalize({**identity, "choices": []})
        budget = _budget_bytes(request)
        message = {"role": "assistant", "content": None}
        if kind == "text-success":
            message["content"], finish = _fit(TEXT_RESPONSE, budget)
        elif kind == "truncated-response":
            repeats = budget // len(TRUNCATION_FILLER) + 1
            message["content"], finish = (TRUNCATION_FILLER * repeats)[:budget], "length"
        elif kind == "structured-output":
            if request.response_format.type == "json_schema":
                schema = request.response_format.json_schema.schema_definition
                message["content"] = _instance(schema, budget)
            else:
                message["content"] = json.dumps(JSON_OBJECT_RESPONSE, separators=(",", ":"))
                if len(message["content"]) > budget:
                    raise UnsupportedCapabilityError()
            finish = "stop"
        elif request.messages[-1].role == "tool":
            if request.tool_choice == "required" or isinstance(
                request.tool_choice, NamedToolChoice
            ):
                # The final turn answers in text; a forced tool call cannot be honoured.
                raise UnsupportedCapabilityError()
            message["content"], finish = _fit(TOOL_FINAL_RESPONSE, budget)
        else:
            function = request.tools[0].function
            arguments = _instance(
                function.parameters, min(budget, self.settings.max_tool_arguments_bytes)
            )
            message["tool_calls"] = [
                {
                    "id": f"call_mock_{digest[:16]}",
                    "type": "function",
                    "function": {"name": function.name, "arguments": arguments},
                }
            ]
            finish = "tool_calls"
        return self._normalize(
            {**identity, "choices": [{"index": 0, "message": message, "finish_reason": finish}]}
        )

    @staticmethod
    def _normalize(payload) -> CompletionResult:
        from zerocost_gateway.providers.litellm_adapter import (
            ResponseShapeError,
            normalize_response,
        )

        try:
            return normalize_response(payload)
        except ResponseShapeError as exc:
            raise ProviderResponseError(exc.reason, None, exc.detail) from None
