"""Single-attempt SSE transport for explicitly enabled models."""

import asyncio
import json
from dataclasses import replace
from types import MappingProxyType

import httpx

from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage, ToolCall
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.providers.groq_reasoning import groq_reasoning_controls
from zerocost_gateway.providers.rate_limits import groq_cooldown, openrouter_cooldown

STREAM_ENDPOINTS = MappingProxyType(
    {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    }
)


_KNOWN_DELTA_FIELDS = frozenset(
    {
        "extra_content",
        "reasoning",
        "reasoning_content",
        "reasoning_details",
        "refusal",
        "annotations",
        "audio",
        "function_call",
    }
)
_SAFE_FINISH = frozenset(
    {
        "stop",
        "length",
        "content_filter",
        "tool_calls",
        "error",
        "function_call",
        "end_turn",
        "max_tokens",
        "safety",
        "recitation",
        "other",
    }
)


class _StreamFault(ValueError):
    """A refused stream event; ``reason`` and ``detail`` are fixed sanitized codes."""

    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason, self.detail = reason, detail


def _named(fields, known):
    return ",".join(sorted({f if f in known else "other" for f in fields}))


# Google documents ``extra_content.google`` keys ``thought``, ``thought_signature`` and
# ``parts`` (tool messages). Only an opaque thought signature is accepted on a text-only
# Gemini stream: returning text signatures in later turns is documented as optional.
_GEMINI_METADATA_KEYS = frozenset({"thought", "thought_signature", "parts"})
_DUMMY_SIGNATURES = frozenset(
    {"skip_thought_signature_validator", "context_engineering_is_the_way_to_go"}
)
MAX_GEMINI_SIGNATURE_CHARS = 16384


def _check_gemini_text_metadata(extra):
    """Validate a text-stream ``extra_content`` value; raise a sanitized fault otherwise."""
    if not isinstance(extra, dict) or set(extra) != {"google"}:
        names = set(extra) - {"google"} if isinstance(extra, dict) else ()
        raise _StreamFault("invalid_provider_metadata", _named(names, ()) or "extra_content")
    google = extra["google"]
    if not isinstance(google, dict) or set(google) != {"thought_signature"}:
        names = set(google) - {"thought_signature"} if isinstance(google, dict) else ()
        raise _StreamFault(
            "invalid_provider_metadata", _named(names, _GEMINI_METADATA_KEYS) or "google"
        )
    signature = google["thought_signature"]
    if (
        not isinstance(signature, str)
        or not signature
        or len(signature) > MAX_GEMINI_SIGNATURE_CHARS
        or signature in _DUMMY_SIGNATURES
    ):
        raise _StreamFault("invalid_provider_metadata", "thought_signature")


class StreamingProvider:
    def __init__(
        self,
        provider_id,
        model,
        timeout,
        upstream,
        sink,
        transport=None,
        max_calls=16,
        max_arguments=16384,
        multiple=False,
        reasoning_exclude=False,
    ):
        if provider_id not in STREAM_ENDPOINTS or (provider_id == "openrouter" and not upstream):
            raise ValueError("Invalid stream provider")
        if reasoning_exclude is not False and (
            reasoning_exclude is not True or provider_id != "openrouter"
        ):
            raise ValueError("Invalid stream provider")
        self.reasoning_exclude = reasoning_exclude
        self.events = 0
        self.content_delivered = False
        self.provider_id, self.model, self.timeout = provider_id, model, timeout
        self.upstream, self.sink, self.transport = upstream, sink, transport
        self.max_calls, self.max_arguments, self.multiple = max_calls, max_arguments, multiple

    def _diagnosed(self, error, reason, detail=None, upstream_status=None):
        """Attach local-only diagnostics; the public error is unchanged."""
        error.diagnostic = {
            "reason": reason,
            "detail": detail,
            "upstream_status": upstream_status,
            "events": self.events,
            "content_delivered": self.content_delivered,
        }
        return error

    async def complete(self, request, target, credential):
        if target.provider_id != self.provider_id:
            raise ProviderUnavailableError()
        if not isinstance(credential, str) or not credential.strip():
            raise ProviderAuthenticationError()
        body = {
            "model": self.model.removeprefix("groq/") if self.provider_id == "groq" else self.model,
            "messages": [m.upstream() for m in request.messages],
            "max_tokens": request.max_tokens,
            "stream": True,
        }
        for name in ("temperature", "top_p", "stop"):
            value = getattr(request, name)
            if value is not None:
                body[name] = value
        if request.tools:
            body["tools"] = [tool.model_dump(exclude_none=True) for tool in request.tools]
        if request.tool_choice is not None:
            body["tool_choice"] = (
                request.tool_choice.model_dump()
                if hasattr(request.tool_choice, "model_dump")
                else request.tool_choice
            )
        if request.parallel_tool_calls is not None and self.provider_id != "gemini":
            body["parallel_tool_calls"] = request.parallel_tool_calls
        include_usage = bool(request.stream_options and request.stream_options.include_usage)
        # Gemini's OpenAI-compatible endpoint documents `stream_options.include_usage` and
        # reported no usage without it (live, M06-V §25). Accounting needs usage, so the
        # gateway always asks Gemini; usage reaches the client only if the client asked.
        if include_usage or self.provider_id == "gemini":
            body["stream_options"] = {"include_usage": True}
        if self.provider_id == "groq":
            body.update(groq_reasoning_controls("groq", body["model"]))
        if self.provider_id == "openrouter":
            body["provider"] = {
                "only": [self.upstream],
                "allow_fallbacks": False,
                "require_parameters": True,
                "max_price": {"prompt": 0, "completion": 0, "request": 0},
            }
            if self.reasoning_exclude:
                body["reasoning"] = {"exclude": True}
        try:
            async with httpx.AsyncClient(
                transport=self.transport
                or httpx.AsyncHTTPTransport(retries=0, trust_env=False, verify=True),
                trust_env=False,
                follow_redirects=False,
                verify=True,
                timeout=self.timeout,
            ) as client:
                async with client.stream(
                    "POST",
                    STREAM_ENDPOINTS[self.provider_id],
                    headers={
                        "Authorization": f"Bearer {credential}",
                        "Accept-Encoding": "identity",
                    },
                    json=body,
                ) as response:
                    cooldown = None
                    if self.provider_id == "groq":
                        cooldown = groq_cooldown(response.headers)
                    elif self.provider_id == "openrouter":
                        cooldown = openrouter_cooldown(response.headers)
                    status = response.status_code
                    if status in (401, 403):
                        raise self._diagnosed(
                            ProviderAuthenticationError(), "upstream_http_status", None, status
                        )
                    if response.status_code == 429:
                        val = response.headers.get("retry-after", "")
                        raise self._diagnosed(
                            ProviderRateLimitError(
                                int(val)
                                if val.isascii()
                                and val.isdigit()
                                and len(val) <= 4
                                and int(val) <= 3600
                                else None,
                                cooldown,
                            ),
                            "upstream_http_status",
                            None,
                            status,
                        )
                    if status >= 500:
                        raise self._diagnosed(
                            ProviderUnavailableError(), "upstream_http_status", None, status
                        )
                    if status != 200:
                        raise ProviderResponseError("upstream_http_rejection", status)
                    if (
                        not response.headers.get("content-type", "")
                        .lower()
                        .startswith("text/event-stream")
                    ):
                        raise self._diagnosed(
                            ProviderUnavailableError(), "invalid_content_type", None, status
                        )
                    await self.sink.started()
                    async with asyncio.timeout(self.timeout):
                        return replace(
                            await self._consume(response, target.model_id, request),
                            cooldown_seconds=cooldown,
                        )
        except TimeoutError:
            raise self._diagnosed(ProviderTimeoutError(), "timeout") from None
        except httpx.TimeoutException:
            raise self._diagnosed(ProviderTimeoutError(), "timeout") from None
        except httpx.HTTPError:
            reason = "transport_interrupted" if self.events else "transport_error"
            raise self._diagnosed(ProviderUnavailableError(), reason) from None
        except _StreamFault as fault:
            raise self._diagnosed(ProviderUnavailableError(), fault.reason, fault.detail) from None

    async def _consume(self, response, alias, request):
        identifier = created = finish = None
        parts = []
        content_length = 0
        usage = None
        done = False
        calls = {}
        include_usage = bool(request.stream_options and request.stream_options.include_usage)
        usage_emitted = False
        gemini_text = self.provider_id == "gemini" and not request.uses_tools()
        async for line in self._lines(response):
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                raise _StreamFault("invalid_event_framing")
            payload = line[5:].removeprefix(" ")
            if payload == "[DONE]":
                done = True
                break
            self.events += 1
            try:
                try:
                    data = json.loads(payload)
                except ValueError:
                    raise _StreamFault("invalid_event_json") from None
                if not isinstance(data, dict):
                    raise _StreamFault("invalid_event_schema")
                current_id, current_created = data.get("id"), data.get("created")
                if (
                    not isinstance(current_id, str)
                    or not current_id
                    or type(current_created) is not int
                    or current_created < 0
                    or data.get("object") != "chat.completion.chunk"
                ):
                    raise _StreamFault("invalid_event_identity")
                if identifier is None:
                    identifier, created = current_id, current_created
                if (identifier, created) != (current_id, current_created):
                    raise _StreamFault(
                        "event_identity_changed",
                        "id" if identifier != current_id else "created",
                    )
                if data.get("usage") is not None:
                    if usage is not None:
                        raise _StreamFault("duplicate_usage")
                    if finish is None and not any(
                        isinstance(choice, dict) and choice.get("finish_reason")
                        for choice in data.get("choices") or []
                    ):
                        raise _StreamFault("usage_before_finish")
                    raw_usage = data["usage"]
                    values = [
                        raw_usage.get(k) if isinstance(raw_usage, dict) else None
                        for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    ]
                    if any(type(n) is not int or n < 0 for n in values):
                        raise _StreamFault("invalid_usage")
                    usage = TokenUsage(*values)
                choices = data.get("choices")
                if not isinstance(choices, list) or len(choices) > 1:
                    raise _StreamFault("invalid_choices")
                if not choices:
                    if include_usage and usage is not None and not usage_emitted:
                        await self.sink.emit(
                            {
                                "id": identifier,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": alias,
                                "choices": [],
                                "usage": {
                                    "prompt_tokens": usage.prompt_tokens,
                                    "completion_tokens": usage.completion_tokens,
                                    "total_tokens": usage.total_tokens,
                                },
                            }
                        )
                        usage_emitted = True
                    continue
                choice = choices[0]
                if not isinstance(choice, dict) or choice.get("index") != 0:
                    raise _StreamFault("invalid_choices")
                delta = choice.get("delta")
                if isinstance(delta, dict):
                    delta = {key: value for key, value in delta.items() if value is not None}
                if not isinstance(delta, dict):
                    raise _StreamFault("invalid_event_schema")
                if "extra_content" in delta and gemini_text:
                    _check_gemini_text_metadata(delta["extra_content"])
                    # Never forwarded: the signature is optional for text-only history.
                    delta = {k: v for k, v in delta.items() if k != "extra_content"}
                unexpected = set(delta) - {"role", "content", "tool_calls"}
                if unexpected:
                    raise _StreamFault(
                        "unexpected_delta_field", _named(unexpected, _KNOWN_DELTA_FIELDS)
                    )
                if finish is not None:
                    raise _StreamFault("event_after_finish")
                role = delta.get("role")
                content = delta.get("content")
                if role is not None and role != "assistant":
                    raise _StreamFault("invalid_role")
                if content is not None and not isinstance(content, str):
                    raise _StreamFault("invalid_content")
                tool_deltas = delta.get("tool_calls")
                if tool_deltas is not None:
                    if not request.tools or not isinstance(tool_deltas, list):
                        raise _StreamFault("invalid_tool_call_delta")
                    for item in tool_deltas:
                        if not isinstance(item, dict) or set(item) - {
                            "index",
                            "id",
                            "type",
                            "function",
                        }:
                            raise ValueError
                        index = item.get("index")
                        if type(index) is not int or index < 0 or index >= self.max_calls:
                            raise ValueError
                        current = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                        if len(calls) > 1 and not self.multiple:
                            raise ValueError
                        call_id = item.get("id")
                        if call_id is not None:
                            if not isinstance(call_id, str) or (
                                current["id"] and current["id"] != call_id
                            ):
                                raise ValueError
                            current["id"] = call_id
                        if item.get("type") not in (None, "function"):
                            raise ValueError
                        function = item.get("function") or {}
                        if not isinstance(function, dict) or set(function) - {"name", "arguments"}:
                            raise ValueError
                        for key in ("name", "arguments"):
                            fragment = function.get(key)
                            if fragment is not None:
                                if not isinstance(fragment, str):
                                    raise ValueError
                                current[key] += fragment
                        if (
                            len(current["id"]) > 128
                            or len(current["name"]) > 64
                            or len(current["arguments"].encode()) > self.max_arguments
                        ):
                            raise ValueError
                if content:
                    parts.append(content)
                    content_length += len(content)
                if content_length > 65536:
                    raise _StreamFault("content_too_long")
                reason = choice.get("finish_reason")
                if reason is not None:
                    if reason not in {"stop", "length", "content_filter", "tool_calls"}:
                        raise _StreamFault(
                            "unsupported_finish_reason",
                            reason if reason in _SAFE_FINISH else "other",
                        )
                    finish = reason
                event = {
                    "id": identifier,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": alias,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
                }
            except _StreamFault:
                raise
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise _StreamFault("invalid_event_schema") from None
            await self.sink.emit(event)
            if content:
                self.content_delivered = True
            if include_usage and usage is not None and not usage_emitted:
                await self.sink.emit(
                    {
                        "id": identifier,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": alias,
                        "choices": [],
                        "usage": {
                            "prompt_tokens": usage.prompt_tokens,
                            "completion_tokens": usage.completion_tokens,
                            "total_tokens": usage.total_tokens,
                        },
                    }
                )
                usage_emitted = True
        if identifier is None:
            raise _StreamFault("empty_stream")
        if finish is None:
            raise _StreamFault("missing_finish_reason" if done else "unexpected_eof")
        if not done:
            raise _StreamFault("missing_done")
        if include_usage and usage is None:
            raise _StreamFault("missing_usage")
        try:
            parsed = tuple(
                ToolCall.model_validate(
                    {
                        "id": item["id"],
                        "type": "function",
                        "function": {"name": item["name"], "arguments": item["arguments"]},
                    }
                )
                for _, item in sorted(calls.items())
            )
            if len({c.id for c in parsed}) != len(parsed) or bool(parsed) != (
                finish == "tool_calls"
            ):
                raise ValueError
        except ValueError:
            raise _StreamFault("invalid_tool_call") from None
        return CompletionResult(
            identifier, created, "".join(parts) or None, finish, usage, tool_calls=parsed
        )

    @staticmethod
    async def _lines(response):
        pending = bytearray()
        async for piece in response.aiter_raw():
            if len(piece) > 65536:
                raise _StreamFault("line_too_long")
            pending.extend(piece)
            while b"\n" in pending:
                line, _, remaining = pending.partition(b"\n")
                pending = bytearray(remaining)
                if len(line) > 65536:
                    raise _StreamFault("line_too_long")
                try:
                    yield line.rstrip(b"\r").decode("utf-8")
                except UnicodeDecodeError:
                    raise _StreamFault("invalid_utf8") from None
            if len(pending) > 65536:
                raise _StreamFault("line_too_long")
        if pending:
            raise _StreamFault("truncated_event")
