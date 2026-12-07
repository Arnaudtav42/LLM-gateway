"""Direct single-attempt adapters for the approved Gemini and OpenRouter endpoints."""

from dataclasses import replace
from types import MappingProxyType

import httpx

from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, RoutingTarget
from zerocost_gateway.domain.errors import (
    ProviderAuthenticationError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.providers.bounded import BoundedTransport, ResponseRefused
from zerocost_gateway.providers.litellm_adapter import ResponseShapeError, normalize_response
from zerocost_gateway.providers.rate_limits import openrouter_cooldown

ENDPOINTS = MappingProxyType(
    {
        "gemini": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "openrouter": "https://openrouter.ai/api/v1/chat/completions",
    }
)


class HTTPProvider:
    def __init__(
        self,
        provider_id: str,
        model: str,
        timeout: float,
        upstream: str | None = None,
        transport=None,
        reasoning_exclude: bool = False,
    ):
        if provider_id not in ENDPOINTS or (provider_id == "openrouter" and not upstream):
            raise ValueError("Invalid provider configuration")
        if reasoning_exclude is not False and (
            reasoning_exclude is not True or provider_id != "openrouter"
        ):
            raise ValueError("Invalid provider configuration")
        self.reasoning_exclude = reasoning_exclude
        self.provider_id, self.model, self.timeout, self.upstream, self.transport = (
            provider_id,
            model,
            timeout,
            upstream,
            transport,
        )

    async def complete(
        self, request: CompletionRequest, target: RoutingTarget, credential: str
    ) -> CompletionResult:
        if target.provider_id != self.provider_id:
            raise ProviderUnavailableError()
        if not isinstance(credential, str) or not credential.strip():
            raise ProviderAuthenticationError()
        body = {
            "model": self.model,
            "messages": [m.upstream() for m in request.messages],
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        for name in ("temperature", "top_p", "stop"):
            value = getattr(request, name)
            if value is not None:
                body[name] = value
        if request.uses_tools():
            if request.tools:
                body["tools"] = [t.model_dump(exclude_none=True) for t in request.tools]
            if request.tool_choice is not None:
                body["tool_choice"] = (
                    request.tool_choice.model_dump()
                    if hasattr(request.tool_choice, "model_dump")
                    else request.tool_choice
                )
            if request.parallel_tool_calls is not None and self.provider_id != "gemini":
                body["parallel_tool_calls"] = request.parallel_tool_calls
        if request.response_format is not None:
            body["response_format"] = request.response_format.upstream()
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
                    ENDPOINTS[self.provider_id],
                    headers={"Authorization": f"Bearer {credential}"},
                    json=body,
                )
        except ResponseRefused as refused:
            raise ProviderResponseError(refused.reason) from None
        except httpx.TimeoutException:
            raise ProviderTimeoutError() from None
        except httpx.HTTPError:
            raise ProviderUnavailableError() from None
        cooldown = (
            openrouter_cooldown(response.headers) if self.provider_id == "openrouter" else None
        )
        if response.status_code in (401, 403):
            raise ProviderAuthenticationError()
        if response.status_code == 429:
            val = response.headers.get("retry-after", "")
            raise ProviderRateLimitError(
                int(val)
                if len(val) <= 4 and val.isascii() and val.isdigit() and int(val) <= 3600
                else None,
                cooldown,
            )
        if response.status_code >= 500:
            raise ProviderUnavailableError()
        if response.status_code != 200:
            # For example an OpenRouter 400/404 when no allowed endpoint accepts the request.
            raise ProviderResponseError(
                "upstream_http_rejection", upstream_status=response.status_code
            )
        try:
            data = response.json()
        except ValueError:
            raise ProviderResponseError("malformed_json", upstream_status=200) from None
        try:
            result = normalize_response(data)
        except ResponseShapeError as exc:
            raise ProviderResponseError(exc.reason, 200, exc.detail) from None
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise ProviderResponseError("unsupported_response_schema", 200) from None
        if result.tool_calls and not request.tools:
            raise ProviderResponseError("unexpected_tool_calls", 200)
        return replace(result, cooldown_seconds=cooldown)
