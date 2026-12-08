"""Groq adapter; LiteLLM is loaded lazily after policy checks."""

import hashlib
import json
import logging
import os
from dataclasses import dataclass, replace
from typing import Any

import httpx
from pydantic import ValidationError

from zerocost_gateway.domain.contracts import (
    CompletionRequest,
    CompletionResult,
    RoutingTarget,
    TokenUsage,
    ToolCall,
)
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    ZeroCostPolicyError,
)
from zerocost_gateway.providers.bounded import BoundedTransport, ResponseRefused
from zerocost_gateway.providers.groq_reasoning import groq_reasoning_controls
from zerocost_gateway.providers.rate_limits import groq_cooldown

GROQ_ENDPOINT = "https://api.groq.com/openai/v1"


class LiteLLMProvider:
    def __init__(self, provider_model: str, timeout: float, transport=None):
        self.provider_model = provider_model
        self.timeout = timeout
        self.transport = transport

    async def authorize_outbound(
        self, request: CompletionRequest, target: RoutingTarget, credential: str
    ) -> "AuthorizedOutbound":
        """H04.1: build and authorize the exact outbound request before durable dispatch.

        LiteLLM transforms the request (for example, a ``json_schema`` response format can
        be rewritten into a forced tool call for a model its bundled map does not list as
        supporting response schemas). This preflight runs that transformation with a
        handler that has **no transport and no HTTP client**: no provider request can be
        attempted in this phase, whatever LiteLLM does. The captured request must pass the
        same outbound check as at dispatch; otherwise ``ZeroCostPolicyError`` is raised while
        the reservation is still RESERVED, so the caller releases it through the ledger's
        normal RESERVED -> RELEASED transition. Only digests of the authorized URL, body and
        headers are kept; ``complete`` then sends a request only if it is byte-identical.
        """
        if target.provider_id != "groq":
            raise ProviderUnavailableError()
        if not isinstance(credential, str) or not credential.strip():
            raise ProviderAuthenticationError()
        litellm, async_handler = _load_litellm()
        kwargs, controls = self._kwargs(request, credential)
        model = self.provider_model

        class PreflightHandler(async_handler):
            def __init__(self):
                # Deliberately no ``super().__init__()``, no ``client`` and no
                # ``http_client``: any attempt to send fails before reaching a socket.
                self.calls = 0
                self.authorized = None

            async def post(self, url, data=None, headers=None, timeout=None, **kwargs):
                self.calls += 1
                if self.calls == 1 and _outbound_authorized(
                    url, data, headers, request, credential, model, controls
                ):
                    self.authorized = AuthorizedOutbound.of(url, data, headers)
                raise _PreflightComplete()

        handler = PreflightHandler()
        kwargs["client"] = handler
        try:
            await litellm.acompletion(**kwargs)
        except Exception:
            pass  # LiteLLM wraps the sentinel; the handler's own state is authoritative.
        if handler.calls != 1 or handler.authorized is None:
            raise ZeroCostPolicyError("outbound_request_denied")
        return handler.authorized

    async def complete(
        self,
        request: CompletionRequest,
        target: RoutingTarget,
        credential: str,
        authorized: "AuthorizedOutbound | None" = None,
    ) -> CompletionResult:
        if target.provider_id != "groq":
            raise ProviderUnavailableError()
        if not isinstance(credential, str) or not credential.strip():
            raise ProviderAuthenticationError()
        litellm, async_handler = _load_litellm()
        kwargs, controls = self._kwargs(request, credential)
        self_model = self.provider_model

        class SingleAttemptHandler(async_handler):
            def __init__(self, client):
                self.http_client = client
                self.calls = 0
                self.raw_response = None
                self.timed_out = False
                self.malformed = False
                self.malformed_reason = None
                self.retry_after = None
                self.cooldown = None

            async def post(self, url, data=None, headers=None, timeout=None, **kwargs):
                self.calls += 1
                # Final outbound check at the dispatch boundary: the full request check
                # again and, when preflighted (H04.1), byte-identity with what was authorized.
                if (
                    self.calls != 1
                    or not _outbound_authorized(
                        url, data, headers, request, credential, self_model, controls
                    )
                    or (authorized is not None and not authorized.matches(url, data, headers))
                ):
                    raise RuntimeError("Provider request denied")
                try:
                    response = await self.http_client.post(
                        url, content=data, headers=headers, timeout=timeout
                    )
                except httpx.TimeoutException:
                    self.timed_out = True
                    raise
                except ResponseRefused as refused:
                    self.malformed = True
                    self.malformed_reason = (refused.reason, None)
                    raise ValueError("Upstream response refused") from None
                self.cooldown = groq_cooldown(response.headers)
                retry_after = response.headers.get("retry-after", "")
                if response.status_code == 429 and retry_after.isascii() and retry_after.isdigit():
                    value = int(retry_after)
                    if 0 <= value <= 3600:
                        self.retry_after = value
                response.raise_for_status()
                try:
                    self.raw_response = response.json()
                    result = normalize_response(self.raw_response)
                    if result.tool_calls and not request.tools:
                        raise ValueError("unexpected tool calls")
                except ResponseShapeError as exc:
                    self.malformed = True
                    self.malformed_reason = (exc.reason, exc.detail)
                    raise ValueError("Invalid upstream JSON") from None
                except (ValueError, TypeError, KeyError, IndexError, AttributeError):
                    self.malformed = True
                    self.malformed_reason = ("malformed_json", None)
                    raise ValueError("Invalid upstream JSON") from None
                # LiteLLM 1.111.1 expects this optional field even when Groq omits it.
                # The original response is retained for usage and public normalization.
                if "service_tier" not in self.raw_response:
                    body = {**self.raw_response, "service_tier": None}
                    response = httpx.Response(
                        response.status_code, json=body, request=response.request
                    )
                return response

        handler = None
        try:
            async with httpx.AsyncClient(
                transport=BoundedTransport(
                    self.transport
                    or httpx.AsyncHTTPTransport(retries=0, trust_env=False, verify=True)
                ),
                trust_env=False,
                follow_redirects=False,
                verify=True,
                timeout=self.timeout,
            ) as client:
                handler = SingleAttemptHandler(client)
                kwargs["client"] = handler
                response = await litellm.acompletion(**kwargs)
        except Exception as exc:
            if handler is not None and handler.malformed:
                reason, detail = handler.malformed_reason or ("unspecified", None)
                status = None if reason in ResponseRefused.REASONS else 200
                raise ProviderResponseError(reason, status, detail) from None
            if handler is not None and handler.timed_out:
                raise ProviderTimeoutError() from None
            if isinstance(exc, litellm.AuthenticationError):
                raise ProviderAuthenticationError() from None
            if isinstance(exc, litellm.RateLimitError):
                raise ProviderRateLimitError(
                    handler.retry_after if handler else None, handler.cooldown if handler else None
                ) from None
            if isinstance(exc, (litellm.Timeout, TimeoutError)):
                raise ProviderTimeoutError() from None
            raise ProviderUnavailableError() from None
        try:
            data = (
                handler.raw_response if handler and handler.raw_response is not None else response
            )
            data = data.model_dump() if hasattr(data, "model_dump") else data
            return replace(
                normalize_response(data), cooldown_seconds=handler.cooldown if handler else None
            )
        except (KeyError, IndexError, TypeError, ValueError, AttributeError):
            raise ProviderResponseError() from None

    def _kwargs(self, request: CompletionRequest, credential: str):
        """The LiteLLM call arguments, built identically for preflight and dispatch."""
        kwargs: dict[str, Any] = {
            "model": self.provider_model,
            "messages": [m.upstream() for m in request.messages],
            "api_key": credential,
            "api_base": GROQ_ENDPOINT,
            "headers": {"Content-Type": "application/json"},
            "timeout": self.timeout,
            "num_retries": 0,
            "max_retries": 0,
            "stream": False,
            "max_tokens": request.max_tokens,
        }
        for name in ("temperature", "top_p", "stop"):
            value = getattr(request, name)
            if value is not None:
                kwargs[name] = value
        if request.tools:
            kwargs["tools"] = [t.model_dump(exclude_none=True) for t in request.tools]
        if request.tool_choice is not None:
            kwargs["tool_choice"] = (
                request.tool_choice.model_dump()
                if hasattr(request.tool_choice, "model_dump")
                else request.tool_choice
            )
        if request.parallel_tool_calls is not None:
            kwargs["parallel_tool_calls"] = request.parallel_tool_calls
        if request.response_format is not None:
            kwargs["response_format"] = request.response_format.upstream()
        controls = groq_reasoning_controls("groq", self.provider_model.removeprefix("groq/"))
        if controls:
            kwargs["extra_body"] = dict(controls)
        return kwargs, controls


class _PreflightComplete(Exception):
    """Ends the LiteLLM preflight at its first send attempt; never leaves the adapter."""


def _digest(value) -> bytes:
    if isinstance(value, str):
        value = value.encode()
    if not isinstance(value, bytes):
        raise TypeError("unsupported request body")
    return hashlib.sha256(value).digest()


def _headers_digest(headers) -> bytes:
    items = sorted((str(k).lower(), str(v)) for k, v in (headers or {}).items())
    return hashlib.sha256(json.dumps(items, separators=(",", ":")).encode()).digest()


@dataclass(frozen=True)
class AuthorizedOutbound:
    """Digests of one authorized outbound request (no body, header or key is retained)."""

    url: str
    body_digest: bytes
    headers_digest: bytes

    @classmethod
    def of(cls, url, data, headers) -> "AuthorizedOutbound":
        return cls(url, _digest(data), _headers_digest(headers))

    def matches(self, url, data, headers) -> bool:
        try:
            return (
                url == self.url
                and _digest(data) == self.body_digest
                and _headers_digest(headers) == self.headers_digest
            )
        except (TypeError, ValueError, AttributeError):
            return False


def _load_litellm():
    """Import LiteLLM with every network-, logging- and callback-related default off."""
    # Avoid automatic .env discovery and remote pricing-map fetch on first import.
    os.environ["LITELLM_MODE"] = "PRODUCTION"
    os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
    os.environ["LITELLM_TELEMETRY"] = "False"
    import litellm
    from litellm.llms.custom_httpx.http_handler import AsyncHTTPHandler

    litellm.telemetry = False
    litellm.turn_off_message_logging = True
    litellm.set_verbose = False
    litellm.suppress_debug_info = True
    litellm.callbacks = []
    litellm.input_callback = []
    litellm.success_callback = []
    litellm.failure_callback = []
    litellm.service_callback = []
    litellm.audit_log_callbacks = []
    litellm._async_input_callback = []
    litellm._async_success_callback = []
    litellm._async_failure_callback = []
    litellm.log_raw_request_response = False
    for logger_name in ("LiteLLM", "LiteLLM Proxy", "LiteLLM Router"):
        logging.getLogger(logger_name).disabled = True
    return litellm, AsyncHTTPHandler


def _outbound_authorized(url, data, headers, request, credential, model, controls) -> bool:
    """The outbound request check: exact endpoint, headers and fields of the request."""
    if url != GROQ_ENDPOINT + "/chat/completions":
        return False
    try:
        payload = json.loads(data)
        safe_headers = {str(k).lower(): v for k, v in (headers or {}).items()}
        allowed = {"authorization", "content-type", "accept", "user-agent"}
        fields = {
            "model",
            "messages",
            "max_tokens",
            "stream",
            "temperature",
            "top_p",
            "stop",
            "tools",
            "tool_choice",
            "parallel_tool_calls",
            "response_format",
        } | set(controls)
        return bool(
            set(safe_headers) <= allowed
            and safe_headers.get("authorization") == f"Bearer {credential}"
            and isinstance(payload, dict)
            and set(payload) <= fields
            and payload.get("model") == model.removeprefix("groq/")
            and _canonical_messages(payload.get("messages"))
            == _canonical_messages([m.upstream() for m in request.messages])
            and payload.get("max_tokens") == request.max_tokens
            and payload.get("stream", False) is False
            and all(
                payload.get(key) == getattr(request, key)
                for key in ("temperature", "top_p", "stop")
            )
            and payload.get("tools")
            == ([t.model_dump(exclude_none=True) for t in request.tools] if request.tools else None)
            and payload.get("tool_choice")
            == (
                request.tool_choice.model_dump()
                if hasattr(request.tool_choice, "model_dump")
                else request.tool_choice
            )
            and payload.get("parallel_tool_calls") == request.parallel_tool_calls
            and payload.get("response_format")
            == (request.response_format.upstream() if request.response_format else None)
            # Gateway-fixed provider controls: exactly these keys and values.
            and all(key in payload and payload[key] is value for key, value in controls.items())
        )
    except (TypeError, ValueError, AttributeError):
        return False


def _canonical_messages(messages):
    """Treat an absent and a null ``content`` as equal only on assistant tool-call messages.

    LiteLLM omits ``"content": null`` from such messages for Groq; both forms mean the
    same to the OpenAI-compatible API. Every other field must still match exactly.
    """
    if not isinstance(messages, list):
        return None
    canonical = []
    for message in messages:
        if (
            isinstance(message, dict)
            and message.get("role") == "assistant"
            and message.get("tool_calls")
            and "content" in message
            and message["content"] is None
        ):
            message = {key: value for key, value in message.items() if key != "content"}
        canonical.append(message)
    return canonical


# Field names that may be named in local diagnostics; anything else is reported as "other".
_KNOWN_MESSAGE_FIELDS = frozenset(
    {"reasoning", "reasoning_details", "reasoning_content", "refusal", "annotations", "audio"}
)
_SAFE_FINISH = frozenset(
    {"stop", "length", "content_filter", "tool_calls", "error", "function_call", "end_turn"}
)


# H02: closed set of sanitized sub-reasons (the ``detail`` of ``invalid_tool_call``) naming
# the ToolCall rule that refused a provider tool call. Built only from the validation
# error's location and type: never from the call's id, name, arguments or other content.
TOOL_CALL_DETAILS = frozenset(
    {
        "tool_calls_not_list",
        "call_not_object",
        "call_unexpected_field",
        "id_missing",
        "id_not_string",
        "id_empty",
        "id_too_long",
        "type_missing",
        "type_not_function",
        "function_missing",
        "function_not_object",
        "function_unexpected_field",
        "name_missing",
        "name_invalid",
        "arguments_missing",
        "arguments_not_string",
        "arguments_too_long",
        "arguments_not_json",
        "arguments_not_object",
        "other",
    }
)
_TOOL_CALL_RULES = {
    ((), "model_type"): "call_not_object",
    (("id",), "missing"): "id_missing",
    (("id",), "string_type"): "id_not_string",
    (("id",), "string_too_short"): "id_empty",
    (("id",), "string_too_long"): "id_too_long",
    (("type",), "missing"): "type_missing",
    (("type",), "literal_error"): "type_not_function",
    (("function",), "missing"): "function_missing",
    (("function",), "model_type"): "function_not_object",
    (("function", "name"), "missing"): "name_missing",
    (("function", "name"), "string_type"): "name_invalid",
    (("function", "name"), "string_pattern_mismatch"): "name_invalid",
    (("function", "arguments"), "missing"): "arguments_missing",
    (("function", "arguments"), "string_type"): "arguments_not_string",
    (("function", "arguments"), "string_too_long"): "arguments_too_long",
}


def tool_call_detail(error: ValidationError) -> str:
    """The sanitized rule code of the first ToolCall validation error."""
    try:
        first = error.errors(include_url=False, include_input=False)[0]
        location, kind = tuple(str(part) for part in first["loc"]), first["type"]
    except (IndexError, KeyError, TypeError):
        return "other"
    if kind == "extra_forbidden":
        if len(location) == 1:
            return "call_unexpected_field"
        if len(location) == 2 and location[0] == "function":
            return "function_unexpected_field"
        return "other"
    if location == ("function",) and kind == "value_error":
        message = str(first.get("ctx", {}).get("error", ""))
        if message == "arguments must be JSON":
            return "arguments_not_json"
        if message == "arguments must be a JSON object":
            return "arguments_not_object"
        return "other"
    return _TOOL_CALL_RULES.get((location, kind), "other")


class ResponseShapeError(ValueError):
    """A refused upstream response shape; ``reason`` and ``detail`` are sanitized codes."""

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def normalize_response(data: dict) -> CompletionResult:
    if not isinstance(data, dict):
        raise ResponseShapeError("unsupported_response_schema")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ResponseShapeError("unsupported_response_schema")
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict) or "finish_reason" not in choice:
        raise ResponseShapeError("unsupported_response_schema")
    content, finish = message.get("content"), choice["finish_reason"]
    calls = message.get("tool_calls") or []
    if calls:
        extra = sorted(
            key
            for key, value in message.items()
            if key not in {"role", "content", "tool_calls"} and value is not None
        )
        if extra:
            # Opaque provider metadata cannot be silently discarded across turns.
            named = sorted({key if key in _KNOWN_MESSAGE_FIELDS else "other" for key in extra})
            raise ResponseShapeError("tool_calls_with_provider_metadata", ",".join(named))
    if message.get("role") != "assistant":
        raise ResponseShapeError("invalid_role")
    if message.get("function_call"):
        raise ResponseShapeError("legacy_function_call")
    if content is not None and (not isinstance(content, str) or len(content) > 65536):
        raise ResponseShapeError("invalid_content")
    if finish not in {"stop", "length", "content_filter", "tool_calls"}:
        raise ResponseShapeError(
            "unsupported_finish_reason",
            finish if finish in _SAFE_FINISH else ("null" if finish is None else "other"),
        )
    if not isinstance(calls, list):
        raise ResponseShapeError("invalid_tool_call", "tool_calls_not_list")
    if len(calls) > 16:
        raise ResponseShapeError("too_many_tool_calls")
    # Reasoning models (for example GPT-OSS) can spend the whole output budget on
    # reasoning: a completed, length-truncated response with no visible text is valid
    # and its usage must be reconciled, not converted into an ambiguous failure.
    if not content and not calls and finish != "length":
        raise ResponseShapeError("missing_content")
    if bool(calls) != (finish == "tool_calls"):
        raise ResponseShapeError(
            "finish_reason_mismatch", finish if finish in _SAFE_FINISH else "other"
        )
    identifier, created = data.get("id"), data.get("created")
    if not isinstance(identifier, str) or not identifier or type(created) is not int or created < 0:
        raise ResponseShapeError("invalid_identity")
    raw_usage = data.get("usage")
    usage = None
    if raw_usage is not None:
        if not isinstance(raw_usage, dict):
            raise ResponseShapeError("invalid_usage")
        values = [raw_usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")]
        if any(type(n) is not int or n < 0 for n in values):
            raise ResponseShapeError("invalid_usage")
        usage = TokenUsage(*values)
    try:
        parsed = tuple(ToolCall.model_validate(call) for call in calls)
    except ValidationError as exc:
        raise ResponseShapeError("invalid_tool_call", tool_call_detail(exc)) from None
    except ValueError:
        raise ResponseShapeError("invalid_tool_call", "other") from None
    if len({call.id for call in parsed}) != len(parsed):
        raise ResponseShapeError("duplicate_tool_call_id")
    return CompletionResult(identifier, created, content, finish, usage, tool_calls=parsed)
