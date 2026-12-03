"""Provider interface and deterministic testing provider."""

from typing import Protocol

from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, RoutingTarget


class LLMProvider(Protocol):
    async def complete(
        self, request: CompletionRequest, target: RoutingTarget, credential: str
    ) -> CompletionResult: ...
