"""Offline, explicitly approximate token demand; no provider request or download."""

import json
import math
from typing import Protocol

from zerocost_gateway.domain.contracts import CompletionRequest


class TokenEstimator(Protocol):
    def estimate_input(self, request: CompletionRequest) -> int: ...


class ApproximateEstimator:
    def __init__(self, margin_percent: int = 25):
        if not 0 <= margin_percent <= 500:
            raise ValueError("invalid safety margin")
        self.margin_percent = margin_percent

    def estimate_input(self, request: CompletionRequest) -> int:
        size = (
            sum(
                len(json.dumps(m.upstream(), ensure_ascii=False).encode("utf-8")) + 16
                for m in request.messages
            )
            + 8
        )
        if request.tools:
            size += len(
                json.dumps(
                    [t.model_dump(exclude_none=True) for t in request.tools], ensure_ascii=False
                ).encode("utf-8")
            )
        if request.response_format:
            size += len(request.response_format.model_dump_json().encode("utf-8"))
        if request.tool_choice is not None:
            choice = (
                request.tool_choice.model_dump()
                if hasattr(request.tool_choice, "model_dump")
                else request.tool_choice
            )
            size += len(json.dumps(choice, ensure_ascii=False).encode("utf-8"))
        size = max(size, request._native_input_bytes)
        return math.ceil(size * (100 + self.margin_percent) / 100)
