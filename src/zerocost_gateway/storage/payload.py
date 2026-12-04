"""The narrow, typed payload contract for protected entries (M07.2).

This is not a dump of HTTP requests or responses. Version 1 holds only a completed
non-streaming text result:

- assistant text or ``null``;
- a finish reason;
- optional token usage.

It has no field for tool calls (deferred), provider metadata, Gemini thought
signatures, credentials, gateway secrets, headers or prompts, and unknown fields are
rejected. The future recording layer (M07.3) must still decide which completions may be
stored at all. This contract does not make arbitrary content safe.
"""

import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from zerocost_gateway.storage.errors import StorageFormatError

PAYLOAD_VERSION = 1


class StoredUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    prompt_tokens: int = Field(ge=0, le=10_000_000)
    completion_tokens: int = Field(ge=0, le=10_000_000)
    total_tokens: int = Field(ge=0, le=20_000_000)


class StoredCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    version: Literal[1] = PAYLOAD_VERSION
    content: str | None = Field(default=None, max_length=1024 * 1024)
    finish_reason: Literal["stop", "length", "content_filter"]
    usage: StoredUsage | None = None

    @model_validator(mode="after")
    def content_present(self):
        if self.content is None and self.finish_reason != "length":
            raise ValueError("content required")
        return self

    def to_bytes(self) -> bytes:
        return json.dumps(
            self.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        ).encode()

    @classmethod
    def from_bytes(cls, data: bytes) -> "StoredCompletion":
        try:

            def reject_constant(_):
                raise ValueError

            value = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
            if not isinstance(value, dict):
                raise ValueError
            if value.get("version") != PAYLOAD_VERSION:
                raise StorageFormatError("payload_version")
            return cls.model_validate(value)
        except StorageFormatError:
            raise
        except (ValueError, UnicodeDecodeError, ValidationError, RecursionError):
            raise StorageFormatError("payload_invalid") from None
