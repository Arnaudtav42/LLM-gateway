"""Bounded Gemini generateContent translation for explicitly enabled tool histories."""

import hashlib
import json
import re
import time
import uuid

import httpx

from zerocost_gateway.domain.contracts import ChatMessage, CompletionResult, TokenUsage, ToolCall
from zerocost_gateway.domain.errors import (
    ContinuationError,
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    UnsupportedCapabilityError,
)
from zerocost_gateway.providers.bounded import BoundedTransport, ResponseRefused
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import ResponseShapeError


class GeminiNativeProvider(HTTPProvider):
    def __init__(
        self,
        model,
        timeout,
        transport,
        store,
        principal,
        target_binding,
        signature_policy,
        multiple,
        max_request_bytes=65536,
    ):
        if not re.fullmatch(r"gemini-[A-Za-z0-9._-]+", model):
            raise UnsupportedCapabilityError()
        super().__init__("gemini", model, timeout, transport=transport)
        self.store, self.principal, self.target_binding = store, principal, target_binding
        self.signature_policy, self.multiple = signature_policy, multiple
        self.max_request_bytes = max_request_bytes
        self._body = None
        self._pending = None
        self._no_continuation = False
        self._slot = None
        self._native_checks = []

    def prepare(self, request):
        if not isinstance(self.principal, bytes) or len(self.principal) != 32:
            raise ContinuationError()
        contents, system = [], None
        index = 0
        while index < len(request.messages):
            message = request.messages[index]
            if message.role == "system":
                if index != 0 or system is not None:
                    raise UnsupportedCapabilityError()
                system = {"parts": [{"text": message.content}]}
            elif message.role == "user":
                contents.append({"role": "user", "parts": [{"text": message.content}]})
            elif message.role == "assistant":
                parts = self.store.get(
                    self.principal, self.target_binding, request.messages[:index], message
                )
                self._native_checks.append((index, self._parts_digest(parts)))
                contents.append({"role": "model", "parts": parts})
                if message.tool_calls:
                    native_calls = [p["functionCall"] for p in parts if "functionCall" in p]
                    if len(native_calls) != len(message.tool_calls):
                        raise ContinuationError()
                    call_ids = {
                        call.id: native
                        for call, native in zip(message.tool_calls, native_calls, strict=True)
                    }
                    results = {}
                    for _ in message.tool_calls:
                        index += 1
                        if index >= len(request.messages):
                            raise ContinuationError()
                        result = request.messages[index]
                        if (
                            result.role != "tool"
                            or result.tool_call_id not in call_ids
                            or result.tool_call_id in results
                        ):
                            raise ContinuationError()
                        results[result.tool_call_id] = result.content
                    response_parts = []
                    for call in message.tool_calls:
                        native = call_ids[call.id]
                        response = {
                            "name": native["name"],
                            "response": {"result": results[call.id]},
                        }
                        if "id" in native:
                            response["id"] = native["id"]
                        response_parts.append({"functionResponse": response})
                    contents.append({"role": "user", "parts": response_parts})
            else:
                raise ContinuationError()
            index += 1
        if not contents:
            raise UnsupportedCapabilityError()
        body = {"contents": contents, "generationConfig": {"maxOutputTokens": request.max_tokens}}
        if system is not None:
            body["systemInstruction"] = system
        for name, native in (
            ("temperature", "temperature"),
            ("top_p", "topP"),
            ("stop", "stopSequences"),
        ):
            value = getattr(request, name)
            if value is not None:
                body["generationConfig"][native] = (
                    [value] if name == "stop" and isinstance(value, str) else value
                )
        if request.tools:
            declarations = []
            for tool in request.tools:
                f = tool.function
                declaration = {"name": f.name, "parametersJsonSchema": f.parameters}
                if f.description is not None:
                    declaration["description"] = f.description
                declarations.append(declaration)
            body["tools"] = [{"functionDeclarations": declarations}]
        if request.tool_choice in {"none", "auto"}:
            body["toolConfig"] = {"functionCallingConfig": {"mode": request.tool_choice.upper()}}
        try:
            self._body = json.dumps(
                body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode()
        except (ValueError, TypeError, RecursionError):
            raise ContinuationError() from None
        if len(self._body) > self.max_request_bytes:
            raise ContinuationError()
        request._native_input_bytes = len(self._body)
        request._native_context_digest = hashlib.sha256(self._body).digest()
        self._slot = self.store.reserve_slot()

    @staticmethod
    def _parts_digest(parts):
        value = json.dumps(parts, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(value.encode()).digest()

    def recheck(self, request):
        for index, digest in self._native_checks:
            parts = self.store.get(
                self.principal,
                self.target_binding,
                request.messages[:index],
                request.messages[index],
            )
            if self._parts_digest(parts) != digest:
                raise ContinuationError()

    async def complete(self, request, target, credential):
        if target.provider_id != "gemini" or not self._body:
            raise ProviderUnavailableError()
        if not isinstance(credential, str) or not credential.strip():
            raise ProviderAuthenticationError()
        if (
            len(self._body) != request._native_input_bytes
            or hashlib.sha256(self._body).digest() != request._native_context_digest
        ):
            raise ContinuationError()
        self.recheck(request)
        endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        )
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
                response = await client.post(
                    endpoint,
                    headers={"x-goog-api-key": credential, "Content-Type": "application/json"},
                    content=self._body,
                )
        except ResponseRefused as refused:
            raise ProviderResponseError(refused.reason) from None
        except httpx.TimeoutException:
            raise ProviderTimeoutError() from None
        except httpx.HTTPError:
            raise ProviderUnavailableError() from None
        if response.status_code in (401, 403):
            raise ProviderAuthenticationError()
        if response.status_code == 429:
            val = response.headers.get("retry-after", "")
            raise ProviderRateLimitError(
                int(val)
                if val.isascii() and val.isdigit() and len(val) <= 4 and int(val) <= 3600
                else None
            )
        if response.status_code >= 500:
            raise ProviderUnavailableError()
        if response.status_code != 200 or len(response.content) > 131072:
            raise ProviderResponseError()
        try:
            return self._normalize(response.json(), request)
        except ResponseShapeError as exc:
            # H02: a sanitized, closed reason code instead of ``unspecified``.
            raise ProviderResponseError(exc.reason, 200, exc.detail) from None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
            raise ProviderResponseError() from None

    def _normalize(self, data, request):
        candidates = data["candidates"]
        if not isinstance(candidates, list) or len(candidates) != 1:
            raise ValueError
        candidate = candidates[0]
        reason = candidate.get("finishReason")
        native_content = candidate["content"]
        if (
            not isinstance(native_content, dict)
            or set(native_content) - {"role", "parts"}
            or native_content.get("role", "model") != "model"
        ):
            raise ValueError
        # H02: a token-limit stop may carry no parts at all (for example when reasoning used
        # the whole budget). Only then is an absent ``parts`` read as an empty answer.
        parts = native_content.get("parts", [] if reason == "MAX_TOKENS" else None)
        if parts is None or parts == [] and reason != "MAX_TOKENS":
            raise ResponseShapeError("missing_content")
        if not isinstance(parts, list) or len(parts) > 32:
            raise ValueError
        text, calls, seen_native_ids = [], [], set()
        first_function = None
        for part in parts:
            if not isinstance(part, dict) or set(part) - {
                "text",
                "functionCall",
                "thoughtSignature",
                "thought",
                "partMetadata",
            }:
                raise ValueError
            if ("text" in part) == ("functionCall" in part):
                raise ValueError
            signature = part.get("thoughtSignature")
            if signature is not None and (
                not isinstance(signature, str)
                or not signature
                or len(signature) > 16384
                or signature
                in {"skip_thought_signature_validator", "context_engineering_is_the_way_to_go"}
            ):
                raise ValueError
            if "thought" in part and type(part["thought"]) is not bool:
                raise ValueError
            if "partMetadata" in part and not isinstance(part["partMetadata"], dict):
                raise ValueError
            if "text" in part:
                if not isinstance(part["text"], str):
                    raise ValueError
                if not part.get("thought", False):
                    text.append(part["text"])
            else:
                if part.get("thought"):
                    raise ValueError
                native = part["functionCall"]
                if not isinstance(native, dict) or set(native) - {"name", "args", "id"}:
                    raise ValueError
                if first_function is None:
                    first_function = part
                native_id = native.get("id")
                if native_id is not None:
                    if (
                        not isinstance(native_id, str)
                        or not native_id
                        or len(native_id) > 128
                        or native_id in seen_native_ids
                    ):
                        raise ValueError
                    seen_native_ids.add(native_id)
                arguments = native.get("args", {})
                if not isinstance(arguments, dict):
                    raise ValueError
                call = ToolCall.model_validate(
                    {
                        "id": "gmc_" + uuid.uuid4().hex,
                        "type": "function",
                        "function": {
                            "name": native["name"],
                            "arguments": json.dumps(
                                arguments,
                                ensure_ascii=False,
                                separators=(",", ":"),
                                allow_nan=False,
                            ),
                        },
                    }
                )
                calls.append(call)
        if len(calls) > 16:
            raise ResponseShapeError("too_many_tool_calls")
        if len(calls) > 1 and not self.multiple:
            # The target does not assert multiple calls, or the client sent
            # ``parallel_tool_calls: false`` (Gemini has no field to forward it).
            raise ResponseShapeError("unexpected_parallel_tool_calls")
        if calls and (
            self.signature_policy == "required" and not first_function.get("thoughtSignature")
        ):
            raise ValueError
        if calls and (
            not request.tools
            or any(
                call.function.name not in {t.function.name for t in request.tools} for call in calls
            )
        ):
            raise ValueError
        if reason == "STOP":
            finish = "tool_calls" if calls else "stop"
        elif reason == "MAX_TOKENS" and not calls:
            finish = "length"
        elif reason == "MAX_TOKENS":
            # A truncated function call is never returned as an executable call.
            raise ResponseShapeError("finish_reason_mismatch", "length")
        else:
            raise ResponseShapeError("unsupported_finish_reason")
        content = "".join(text) or None
        if not content and not calls and finish != "length":
            raise ResponseShapeError("missing_content")
        usage = None
        if data.get("usageMetadata") is not None:
            raw = data["usageMetadata"]
            if not isinstance(raw, dict):
                raise ValueError
            fields = (
                "promptTokenCount",
                "candidatesTokenCount",
                "thoughtsTokenCount",
                "toolUsePromptTokenCount",
                "totalTokenCount",
            )
            if any(type(raw[key]) is not int or raw[key] < 0 for key in fields if key in raw):
                raise ValueError
            prompt = raw.get("promptTokenCount")
            output = raw.get("candidatesTokenCount")
            total = raw.get("totalTokenCount")
            thoughts = raw.get("thoughtsTokenCount", 0)
            tool_prompt = raw.get("toolUsePromptTokenCount", 0)
            if (
                prompt is not None
                and output is not None
                and total is not None
                and tool_prompt == 0
                and prompt + output + thoughts == total
            ):
                usage = TokenUsage(prompt, output + thoughts, total)
        if not content and not calls:
            # H02 (H01 N2): a valid token-limit stop with no visible text. Nothing is
            # fabricated and nothing is stored: a client cannot send an empty assistant
            # message back, so no continuation can ever be needed for it.
            self._pending, self._no_continuation = None, True
            return CompletionResult(
                "chatcmpl-" + uuid.uuid4().hex, int(time.time()), None, finish, usage
            )
        assistant = ChatMessage(role="assistant", content=content, tool_calls=list(calls) or None)
        self._pending = (assistant, parts)
        return CompletionResult(
            "chatcmpl-" + uuid.uuid4().hex,
            int(time.time()),
            content,
            finish,
            usage,
            tool_calls=tuple(calls),
        )

    def commit(self, request):
        if self._pending is None and self._no_continuation:
            self.release_slot()
            return
        if self._pending is None:
            raise ContinuationError()
        assistant, parts = self._pending
        self.store.save(
            self.principal, self.target_binding, request.messages, assistant, parts, slot=self._slot
        )
        self._slot = None
        self._pending = None

    def release_slot(self):
        if self._slot is not None:
            self.store.release_slot(self._slot)
            self._slot = None
