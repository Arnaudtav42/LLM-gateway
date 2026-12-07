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


def validate_schema(
    schema: dict, max_bytes: int = 16384, max_depth: int = 16, *, local_refs: bool = False
) -> None:
    """Bound untrusted schemas and prohibit reference resolution.

    ``local_refs`` (H02, structured-output schemas only) admits ``$ref`` values of the form
    ``#/$defs/<name>`` so that ``expand_local_refs`` can inline them; nothing is resolved here.
    """
    if len(json.dumps(schema, ensure_ascii=False).encode()) > max_bytes:
        raise ValueError("schema too large")

    def visit(value, depth=0):
        if depth > max_depth:
            raise ValueError("schema too deep")
        if isinstance(value, dict):
            if any(k in value for k in ("$dynamicRef", "$recursiveRef", "$schema")) or (
                "$ref" in value
                and not (
                    local_refs
                    and isinstance(value["$ref"], str)
                    and value["$ref"].startswith(_LOCAL_REF_PREFIX)
                )
            ):
                raise ValueError("schema references unsupported")
            for item in value.values():
                visit(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                visit(item, depth + 1)

    visit(schema)


_LOCAL_REF_PREFIX = "#/$defs/"
# Non-validating keywords that may accompany ``$ref`` or a nullable ``anyOf``.
_ANNOTATIONS = frozenset({"title", "description", "default"})


def _contains_ref(value) -> bool:
    if isinstance(value, dict):
        return "$ref" in value or any(_contains_ref(v) for v in value.values())
    if isinstance(value, list):
        return any(_contains_ref(v) for v in value)
    return False


def expand_local_refs(schema: dict, max_bytes: int = 16384, max_depth: int = 16) -> dict:
    """Inline acyclic ``#/$defs/<name>`` references of a structured-output schema (H02).

    The result has no ``$ref`` and no ``$defs``. Only root-level ``$defs`` are used;
    another reference form, a missing definition, a cycle, a nested ``$defs``, a
    validating keyword beside ``$ref``, more than ``max_depth`` levels or an expansion
    beyond about ``max_bytes`` is refused. A schema without ``$ref`` is returned unchanged.
    The work is bounded while expanding, before the result is serialized.
    """
    if not isinstance(schema, dict) or not _contains_ref(schema):
        return schema
    definitions = schema.get("$defs", {})
    if not isinstance(definitions, dict):
        raise ValueError("invalid schema definitions")
    budget = [max_bytes]

    def spend(cost):
        budget[0] -= cost
        if budget[0] < 0:
            raise ValueError("schema expansion too large")

    def walk(value, active, depth, root=False):
        if depth > max_depth:
            raise ValueError("schema too deep")
        if isinstance(value, dict):
            spend(2)
            if "$defs" in value and not root:
                raise ValueError("nested schema definitions unsupported")
            if "$ref" in value:
                reference = value["$ref"]
                name = (
                    reference[len(_LOCAL_REF_PREFIX) :]
                    if isinstance(reference, str) and reference.startswith(_LOCAL_REF_PREFIX)
                    else None
                )
                if name is None or "/" in name or "~" in name or name not in definitions:
                    raise ValueError("schema references unsupported")
                if set(value) - {"$ref"} - _ANNOTATIONS:
                    raise ValueError("unsupported complex schema")
                if name in active:
                    raise ValueError("recursive schema unsupported")
                target = walk(definitions[name], active | {name}, depth)
                if not isinstance(target, dict):
                    raise ValueError("invalid schema definitions")
                annotations = {
                    k: walk(v, active, depth + 1) for k, v in value.items() if k != "$ref"
                }
                return {**target, **annotations}
            result = {}
            for key, item in value.items():
                if root and key == "$defs":
                    continue
                spend(len(key) + 3)
                result[key] = walk(item, active, depth + 1)
            return result
        if isinstance(value, list):
            spend(2)
            return [walk(item, active, depth + 1) for item in value]
        spend(len(value) + 2 if isinstance(value, str) else 8)
        return value

    return walk(schema, frozenset(), 0, root=True)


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
        # H02: local ``$defs`` references are inlined here, once, so that the estimate, the
        # cache and recording identities, the upstream body and the response post-check
        # all use the same reference-free schema; the expanded form is then bounded again.
        validate_schema(self.schema_definition, local_refs=True)
        try:
            self.schema_definition = expand_local_refs(self.schema_definition)
        except RecursionError:
            raise ValueError("schema too deep") from None
        validate_schema(self.schema_definition)

        def check(value):
            if isinstance(value, dict):
                if "anyOf" in value:
                    # H02: only the nullable form ``anyOf: [<schema>, {"type": "null"}]``
                    # (either order), with annotations as the only siblings.
                    branches = value["anyOf"]
                    if (
                        not isinstance(branches, list)
                        or len(branches) != 2
                        or not all(isinstance(branch, dict) for branch in branches)
                        or sum(branch == {"type": "null"} for branch in branches) != 1
                        or set(value) - {"anyOf"} - _ANNOTATIONS
                    ):
                        raise ValueError("unsupported complex schema")
                if any(
                    k in value
                    for k in (
                        "pattern",
                        "patternProperties",
                        "allOf",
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
    # H02: an optional participant label (OpenAI chat format) on system, user and
    # assistant messages. Forwarded as-is where the provider transport accepts it; never
    # read for principal identity, authorization, quota or routing.
    name: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")

    @model_validator(mode="before")
    @classmethod
    def text_blocks(cls, data):
        """H02: text-only content blocks become one string, in order, joined by newlines.

        Any other block (image, audio, file, unknown type or extra key) is refused: never
        dropped silently, and never sent on to a provider.
        """
        if isinstance(data, dict) and isinstance(data.get("content"), list):
            blocks = data["content"]
            if not 1 <= len(blocks) <= 64:
                raise ValueError("invalid content blocks")
            texts = []
            for block in blocks:
                if (
                    not isinstance(block, dict)
                    or set(block) != {"type", "text"}
                    or block["type"] != "text"
                    or not isinstance(block["text"], str)
                ):
                    raise ValueError("only text content blocks are supported")
                texts.append(block["text"])
            data = {**data, "content": "\n".join(texts)}
        return data

    @model_validator(mode="after")
    def validate_role(self):
        if self.name is not None and self.role == "tool":
            raise ValueError("invalid tool result")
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
    # H02: explicit client control. ``False`` is always enforced by the gateway (at most
    # one accepted call); forwarding and ``True`` depend on the target (security/dispatch).
    parallel_tool_calls: bool | None = None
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
        if self.parallel_tool_calls is not None and not self.tools:
            raise ValueError("parallel tool calls require tools")
        # H02: JSON output may follow a completed tool history (a target capability checked
        # in security/dispatch), but never in a request that still declares tools.
        if self.response_format and self.response_format.type != "text" and self.tools:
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
