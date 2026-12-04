"""Framework-independent gateway contracts."""

import json
from dataclasses import dataclass, field
from typing import Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, PrivateAttr, model_validator

# M07.1: public aliases starting with "mock-" belong only to the synthetic offline
# scenarios. Matching ignores case so that no live alias can imitate a mock alias
# (aliases are otherwise matched exactly, without normalization).
RESERVED_MOCK_ALIAS_PREFIX = "mock-"


def is_reserved_mock_alias(alias) -> bool:
    return isinstance(alias, str) and alias.casefold().startswith(RESERVED_MOCK_ALIAS_PREFIX)


def validate_schema(schema: dict, max_bytes: int = 16384, max_depth: int = 16) -> None:
    """Bound untrusted schemas and prohibit reference resolution entirely."""
    if len(json.dumps(schema, ensure_ascii=False).encode()) > max_bytes:
        raise ValueError("schema too large")

    def visit(value, depth=0):
        if depth > max_depth:
            raise ValueError("schema too deep")
        if isinstance(value, dict):
            if any(k in value for k in ("$ref", "$dynamicRef", "$recursiveRef", "$schema")):
                raise ValueError("schema references unsupported")
            for item in value.values():
                visit(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                visit(item, depth + 1)

    visit(schema)


class FunctionDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str | None = Field(default=None, max_length=2048)
    parameters: dict
    strict: Literal[False] | None = None

    @model_validator(mode="after")
    def check_schema(self):
        if self.parameters.get("type") != "object":
            raise ValueError("function parameters must be an object schema")
        validate_schema(self.parameters)
        return self


class ToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["function"]
    function: FunctionDefinition


class FunctionCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    arguments: str = Field(max_length=16384)

    @model_validator(mode="after")
    def valid_arguments(self):
        try:

            def reject_constant(_):
                raise ValueError

            parsed = json.loads(self.arguments, parse_constant=reject_constant)
        except (ValueError, RecursionError):
            raise ValueError("arguments must be JSON") from None
        if not isinstance(parsed, dict):
            raise ValueError("arguments must be a JSON object")
        return self


class ToolCall(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: str = Field(min_length=1, max_length=128)
    type: Literal["function"]
    function: FunctionCall


class NamedFunction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")


class NamedToolChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["function"]
    function: NamedFunction


class JSONSchemaSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=True)
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str | None = Field(default=None, max_length=2048)
    schema_definition: dict = Field(alias="schema")
    strict: Literal[True] = True

    @model_validator(mode="after")
    def valid_schema(self):
        validate_schema(self.schema_definition)

        def check(value):
            if isinstance(value, dict):
                if any(
                    k in value
                    for k in (
                        "pattern",
                        "patternProperties",
                        "allOf",
                        "anyOf",
                        "oneOf",
                        "not",
                        "if",
                        "then",
                        "else",
                        "uniqueItems",
                        "format",
                        "contains",
                        "dependentSchemas",
                        "propertyNames",
                        "unevaluatedProperties",
                        "unevaluatedItems",
                    )
                ):
                    raise ValueError("unsupported complex schema")
                for child in value.values():
                    check(child)
            elif isinstance(value, list):
                for child in value:
                    check(child)

        check(self.schema_definition)
        try:
            Draft202012Validator.check_schema(self.schema_definition)
        except SchemaError:
            raise ValueError("invalid JSON schema") from None
        return self


class ResponseFormat(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    type: Literal["text", "json_object", "json_schema"]
    json_schema: JSONSchemaSpec | None = None

    @model_validator(mode="after")
    def valid_format(self):
        if (self.type == "json_schema") != (self.json_schema is not None):
            raise ValueError("schema format requires exactly one JSON schema")
        return self

    def upstream(self):
        return self.model_dump(by_alias=True, exclude_none=True)


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    include_usage: bool = False


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None = Field(default=None, max_length=65536)
    tool_calls: list[ToolCall] | None = Field(default=None, min_length=1, max_length=16)
    tool_call_id: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_role(self):
        if self.role == "assistant":
            if self.tool_call_id is not None or (not self.content and not self.tool_calls):
                raise ValueError("invalid assistant message")
        elif self.role == "tool":
            if self.tool_call_id is None or self.content is None or self.tool_calls is not None:
                raise ValueError("invalid tool result")
        elif not self.content or self.tool_calls is not None or self.tool_call_id is not None:
            raise ValueError("invalid message")
        return self

    def upstream(self):
        result = self.model_dump(exclude_none=True)
        if self.role == "assistant" and self.content is None:
            result["content"] = None
        return result


class CompletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    _native_input_bytes: int = PrivateAttr(default=0)
    _native_context_digest: bytes = PrivateAttr(default=b"")
    model: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    messages: list[ChatMessage] = Field(min_length=1, max_length=128)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int = Field(
        default=128,
        ge=1,
        le=4096,
        validation_alias=AliasChoices("max_tokens", "max_completion_tokens"),
    )
    stop: str | list[str] | None = None
    stream: bool = False
    stream_options: StreamOptions | None = None
    tools: list[ToolDefinition] | None = Field(default=None, min_length=1, max_length=16)
    tool_choice: Literal["none", "auto", "required"] | NamedToolChoice | None = None
    response_format: ResponseFormat | None = None

    def model_post_init(self, __context: object) -> None:
        if self.stream_options is not None and not self.stream:
            raise ValueError("stream options require streaming")
        if self.stop is not None:
            stops = [self.stop] if isinstance(self.stop, str) else self.stop
            if not 1 <= len(stops) <= 4 or any(not s or len(s) > 256 for s in stops):
                raise ValueError("stop must contain one to four non-empty strings")
        if self.tool_choice is not None and not self.tools:
            raise ValueError("tool choice requires tools")
        if self.response_format and self.response_format.type != "text" and self.uses_tools():
            raise ValueError("combined JSON and tool calling unsupported")
        names = [tool.function.name for tool in self.tools or []]
        if len(set(names)) != len(names):
            raise ValueError("duplicate function name")
        if (
            isinstance(self.tool_choice, NamedToolChoice)
            and self.tool_choice.function.name not in names
        ):
            raise ValueError("named function is not defined")
        pending, seen = set(), set()
        for message in self.messages:
            if message.role == "tool":
                if message.tool_call_id not in pending:
                    raise ValueError("unknown or duplicate tool result")
                pending.remove(message.tool_call_id)
            else:
                if pending:
                    raise ValueError("missing tool result")
                for call in message.tool_calls or []:
                    if call.id in seen:
                        raise ValueError("duplicate tool call id")
                    seen.add(call.id)
                    pending.add(call.id)
        if pending:
            raise ValueError("missing tool result")

    def uses_tools(self) -> bool:
        return bool(self.tools or any(m.tool_calls or m.role == "tool" for m in self.messages))


@dataclass(frozen=True)
class RoutingTarget:
    provider_id: str
    model_id: str
    account_id: str
    project_id: str | None
    credential_id: str
    quota_scope_ids: tuple[str, ...]
    secret_reference: str = field(repr=False)


@dataclass(frozen=True)
class ModelDescriptor:
    public_model_id: str
    provider_id: str
    provider_model_id: str
    enabled: bool = True
    capabilities: tuple[str, ...] = ("text",)


@dataclass(frozen=True)
class TokenUsage:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass(frozen=True)
class CompletionResult:
    id: str
    created: int
    content: str | None
    finish_reason: str
    usage: TokenUsage | None
    cooldown_seconds: int | None = None
    tool_calls: tuple[ToolCall, ...] = ()
    # Final quota state reported by the reservation ledger (``COMMITTED`` or ``UNKNOWN``);
    # set by the service after reconciliation, never by a provider adapter.
    accounting: str | None = None
