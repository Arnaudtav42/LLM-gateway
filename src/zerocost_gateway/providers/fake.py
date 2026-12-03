"""Deterministic injectable test provider; never selected by production configuration."""

from zerocost_gateway.domain.contracts import (
    CompletionRequest,
    CompletionResult,
    RoutingTarget,
    TokenUsage,
)
from zerocost_gateway.domain.errors import GatewayError


class FakeProvider:
    def __init__(self, content: str = "Synthetic response", error: GatewayError | None = None):
        self.content = content
        self.error = error
        self.calls = 0

    async def complete(
        self, request: CompletionRequest, target: RoutingTarget, credential: str
    ) -> CompletionResult:
        self.calls += 1
        if self.error:
            raise self.error
        return CompletionResult("chatcmpl-fake", 0, self.content, "stop", TokenUsage(2, 1, 3))
