"""RECORD and REPLAY contracts (M07.3): scope, request identity and response marking.

Framework-independent and free of I/O. The service composes these with the M07.2
``ProtectedStore``; nothing here touches providers, credentials, quotas or the network.

Recordable scope (v0.1.0): a non-streaming chat completion whose request declares no tool,
carries no tool history and selects text, ``json_object`` or ``json_schema`` output, and
whose response is complete text (``finish_reason`` ``stop``) with no tool call, validated
by the gateway and accounted as ``COMMITTED``. Everything else is refused or not stored.

Request identity: ``canonical_request`` turns the validated request into one canonical
UTF-8 JSON document. The service keys it with the M07.2 HMAC fingerprint (principal- and
category-bound), so only the 32-byte keyed digest is ever persisted: never the prompt,
the canonical bytes or the raw request.
"""

import json

from zerocost_gateway.domain.contracts import ChatMessage, CompletionRequest, CompletionResult
from zerocost_gateway.domain.errors import RecordingUnsupportedError

RECORDING_CATEGORY = "recording"
# Version of the canonical request document; bump it when the identity contract changes.
RECORDING_IDENTITY_VERSION = 1
# The request contract the identity covers (the gateway's validated CompletionRequest).
REQUEST_CONTRACT = "zerocost/chat.completions/v1"

# Gateway-controlled response marking (documented in docs/ARCHITECTURE.md).
REPLAY_HEADER_VALUE = "replay"  # sent as X-ZeroCost-Synthetic on every REPLAY response
REPLAY_FINGERPRINT = "zerocost-replay-v1"
RECORDING_HEADER = "X-ZeroCost-Recording"
RECORDING_REASON_HEADER = "X-ZeroCost-Recording-Reason"
RECORDED, NOT_RECORDED = "recorded", "not_recorded"
NOT_RECORDED_REASONS = frozenset(
    {
        "response_ineligible",
        "accounting_unconfirmed",
        "recording_exists",
        "payload_too_large",
        "storage_budget_exhausted",
        "storage_unavailable",
    }
)

# Every request and message field, and how the identity treats it. A field added to the
# contract without a decision here makes recording fail closed instead of being ignored.
REQUEST_FIELDS = frozenset(
    {
        "model",
        "messages",
        "temperature",
        "top_p",
        "max_tokens",
        "stop",
        "stream",
        "stream_options",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "response_format",
    }
)
MESSAGE_FIELDS = frozenset({"role", "content", "tool_calls", "tool_call_id", "name"})
# nonce (12) + GCM tag (16): the stored size of an entry beyond its plaintext.
ENVELOPE_OVERHEAD_BYTES = 28


def check_recordable_request(request: CompletionRequest) -> None:
    """Refuse, before any dispatch or lookup, a request outside the recordable scope."""
    if (
        set(CompletionRequest.model_fields) != REQUEST_FIELDS
        or set(ChatMessage.model_fields) != MESSAGE_FIELDS
    ):
        raise RecordingUnsupportedError()  # the identity contract is out of date
    if (
        request.stream
        or request.stream_options is not None
        or request.tools is not None
        or request.tool_choice is not None
        or request.parallel_tool_calls is not None
        or request.uses_tools()
        or any(m.tool_calls is not None or m.tool_call_id is not None for m in request.messages)
        # H02: the identity covers role and content only; a named message is not recorded.
        or any(m.name is not None for m in request.messages)
    ):
        raise RecordingUnsupportedError()


def _number(value):
    # Explicit values keep their numeric value (1 and 1.0 are the same parameter); an
    # omitted parameter stays null, because the provider then applies its own default.
    return None if value is None else float(value)


def canonical_request(request: CompletionRequest) -> bytes:
    """Deterministic, unambiguous identity bytes of a recordable request.

    Covered: the requested public alias; every message in order with its role and exact
    content (no Unicode or whitespace normalization); ``temperature`` and ``top_p``
    (omitted is distinct from explicit); ``max_tokens`` (the gateway always sends it, so
    the default 128 and an explicit 128 are the same request); ``stop`` in its exact form
    (a string differs from a one-item list); ``response_format`` with its full schema
    (omitted differs from ``{"type": "text"}``). Streaming and tools are refused before
    this point. Unencodable strings (lone surrogates) are refused.
    """
    check_recordable_request(request)
    response_format = request.response_format
    document = {
        "identity_version": RECORDING_IDENTITY_VERSION,
        "contract": REQUEST_CONTRACT,
        "model": request.model,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        "temperature": _number(request.temperature),
        "top_p": _number(request.top_p),
        "max_tokens": request.max_tokens,
        "stop": request.stop,
        "stream": False,
        "response_format": (
            None
            if response_format is None
            else response_format.model_dump(mode="json", by_alias=True)
        ),
    }
    try:
        return json.dumps(
            document, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
    except (ValueError, TypeError, UnicodeEncodeError, RecursionError):
        raise RecordingUnsupportedError() from None


def ineligibility(result: CompletionResult) -> str | None:
    """Why a completed live result must not be recorded, or ``None`` if it may be."""
    if (
        result.tool_calls
        or result.finish_reason != "stop"
        or not isinstance(result.content, str)
        or not result.content
    ):
        return "response_ineligible"
    if result.usage is None or result.accounting != "COMMITTED":
        return "accounting_unconfirmed"
    return None
