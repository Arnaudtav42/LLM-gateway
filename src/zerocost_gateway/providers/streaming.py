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
from zerocost_gateway.providers.rate_limits import groq_cooldown, openrouter_cooldown

STREAM_ENDPOINTS = MappingProxyType(
    {
        "groq": "https://api.groq.com/openai/v1/chat/completions",
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    }
)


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
    ):
        if provider_id not in STREAM_ENDPOINTS or (provider_id == "openrouter" and not upstream):
            raise ValueError("Invalid stream provider")
        self.provider_id, self.model, self.timeout = provider_id, model, timeout
        self.upstream, self.sink, self.transport = upstream, sink, transport
        self.max_calls, self.max_arguments, self.multiple = max_calls, max_arguments, multiple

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
        include_usage = bool(request.stream_options and request.stream_options.include_usage)
        if include_usage:
            body["stream_options"] = {"include_usage": True}
        if self.provider_id == "openrouter":
            body["provider"] = {
                "only": [self.upstream],
                "allow_fallbacks": False,
                "require_parameters": True,
                "max_price": {"prompt": 0, "completion": 0, "request": 0},
            }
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
                    if response.status_code in (401, 403):
                        raise ProviderAuthenticationError()
                    if response.status_code == 429:
                        val = response.headers.get("retry-after", "")
                        raise ProviderRateLimitError(
                            int(val)
                            if val.isascii()
                            and val.isdigit()
                            and len(val) <= 4
                            and int(val) <= 3600
                            else None,
                            cooldown,
                        )
                    if response.status_code >= 500:
                        raise ProviderUnavailableError()
                    if response.status_code != 200:
                        raise ProviderResponseError()
                    if (
                        not response.headers.get("content-type", "")
                        .lower()
                        .startswith("text/event-stream")
                    ):
                        raise ProviderUnavailableError()
                    await self.sink.started()
                    async with asyncio.timeout(self.timeout):
                        return replace(
                            await self._consume(response, target.model_id, request),
                            cooldown_seconds=cooldown,
                        )
        except TimeoutError:
            raise ProviderTimeoutError() from None
        except httpx.TimeoutException:
            raise ProviderTimeoutError() from None
        except httpx.HTTPError:
            raise ProviderUnavailableError() from None

    async def _consume(self, response, alias, request):
        identifier = created = finish = None
        parts = []
        content_length = 0
        usage = None
        done = False
        calls = {}
        include_usage = bool(request.stream_options and request.stream_options.include_usage)
        usage_emitted = False
        async for line in self._lines(response):
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                raise ProviderUnavailableError()
            payload = line[5:].removeprefix(" ")
            if payload == "[DONE]":
                done = True
                break
            try:
                data = json.loads(payload)
                current_id, current_created = data["id"], data["created"]
                if (
                    not isinstance(current_id, str)
                    or not current_id
                    or type(current_created) is not int
                    or current_created < 0
                    or data.get("object") != "chat.completion.chunk"
                ):
                    raise ValueError
                if identifier is None:
                    identifier, created = current_id, current_created
                if (identifier, created) != (current_id, current_created):
                    raise ValueError
                if data.get("usage") is not None:
                    if usage is not None or (
                        finish is None
                        and not any(
                            isinstance(choice, dict) and choice.get("finish_reason")
                            for choice in data.get("choices", [])
                        )
                    ):
                        raise ValueError
                    raw_usage = data["usage"]
                    values = [
                        raw_usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                    ]
                    if any(type(n) is not int or n < 0 for n in values):
                        raise ValueError
                    usage = TokenUsage(*values)
                choices = data["choices"]
                if not isinstance(choices, list) or len(choices) > 1:
                    raise ValueError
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
                delta = choice["delta"]
                if isinstance(delta, dict):
                    delta = {key: value for key, value in delta.items() if value is not None}
                if (
                    choice["index"] != 0
                    or not isinstance(delta, dict)
                    or set(delta) - {"role", "content", "tool_calls"}
                ):
                    raise ValueError
                role = delta.get("role")
                content = delta.get("content")
                if role is not None and role != "assistant":
                    raise ValueError
                if content is not None and not isinstance(content, str):
                    raise ValueError
                tool_deltas = delta.get("tool_calls")
                if tool_deltas is not None:
                    if not request.tools or not isinstance(tool_deltas, list):
                        raise ValueError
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
                if finish is not None:
                    raise ValueError
                if content:
                    parts.append(content)
                    content_length += len(content)
                if content_length > 65536:
                    raise ValueError
                reason = choice.get("finish_reason")
                if reason is not None:
                    if reason not in {"stop", "length", "content_filter", "tool_calls"}:
                        raise ValueError
                    finish = reason
                event = {
                    "id": identifier,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": alias,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
                }
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                raise ProviderUnavailableError() from None
            await self.sink.emit(event)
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
        if not done or identifier is None or finish is None or (include_usage and usage is None):
            raise ProviderUnavailableError()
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
            raise ProviderUnavailableError() from None
        return CompletionResult(
            identifier, created, "".join(parts) or None, finish, usage, tool_calls=parsed
        )

    @staticmethod
    async def _lines(response):
        pending = bytearray()
        async for piece in response.aiter_raw():
            if len(piece) > 65536:
                raise ProviderUnavailableError()
            pending.extend(piece)
            while b"\n" in pending:
                line, _, remaining = pending.partition(b"\n")
                pending = bytearray(remaining)
                if len(line) > 65536:
                    raise ProviderUnavailableError()
                try:
                    yield line.rstrip(b"\r").decode("utf-8")
                except UnicodeDecodeError:
                    raise ProviderUnavailableError() from None
            if len(pending) > 65536:
                raise ProviderUnavailableError()
        if pending:
            raise ProviderUnavailableError()
