"""H01 framework compatibility: OpenAI SDK, LangChain and LangGraph against the real gateway.

Request bodies are the exact bytes each client library sends (recorded at the gateway's
ASGI boundary). Tests marked ``baseline_refusal`` pin a request the gateway refuses today:
the capability is UNSUPPORTED, and the test documents the validation rule responsible.
"""

import json
from typing import Optional

import pytest
from agent_harness import gateway as gw
from agent_harness.frameworks import (
    PinnedModel,
    chat_model,
    langchain_loop,
    langchain_tools,
    langgraph_agent,
)
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, final, loop_script, tool_turn
from pydantic import BaseModel, ValidationError

from zerocost_gateway.domain.contracts import CompletionRequest

pytest.importorskip("langchain_openai")
PROVIDERS = ("groq", "gemini", "openrouter")
JSON_CAPS = ("tool_calling", "tool_history", "json_output", "json_schema_output")


@pytest.fixture(autouse=True)
def no_tracing(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGCHAIN_API_KEY", raising=False)


def build(registry_data, settings, provider, script, caps=gw.AGENT_CAPABILITIES, **kw):
    stream = kw.pop("stream", False)
    gw.configure(registry_data, provider, caps, **kw)
    upstream = ScriptedModel(
        script, wire="gemini" if provider == "gemini" else "openai", stream=stream
    )
    return gw.build(registry_data, settings, upstream, provider=provider, stream=stream)


def sent(gateway, index=-1):
    """The JSON body a client library actually sent to the gateway."""
    return json.loads(b"".join(gateway.app.bodies[index]))


def rejection(body):
    """The contract rule that refuses ``body``: (error type, location, message)."""
    with pytest.raises(ValidationError) as caught:
        CompletionRequest.model_validate(body)
    error = caught.value.errors()[0]
    return error["type"], tuple(str(part) for part in error["loc"]), error["msg"]


# -- Supported loops on physical aliases -------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_langchain_three_turn_tool_loop(registry_data, verified_settings, provider):
    gateway = build(registry_data, verified_settings, provider, loop_script(3))
    toolbox = Toolbox()
    async with gateway.http() as http:
        llm = chat_model(http, gw.ALIASES[provider], max_tokens=64)
        status, messages = await langchain_loop(llm, toolbox, "Inspect records.", max_turns=3)
    assert status == "final" and messages[-1].content == "Synthetic answer after 2 tool rounds."
    assert toolbox.executed == ["lookup_record", "lookup_record"]
    assert gateway.states() == {"COMMITTED": 3}
    body = sent(gateway)
    # langchain-openai sends the accepted alias ``max_completion_tokens``.
    assert set(body) == {"model", "messages", "tools", "max_completion_tokens", "stream"}
    assert [m["role"] for m in body["messages"]] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", PROVIDERS)
async def test_langgraph_three_turn_tool_loop(registry_data, verified_settings, provider):
    pytest.importorskip("langgraph")
    gateway = build(registry_data, verified_settings, provider, loop_script(3))
    toolbox = Toolbox()
    async with gateway.http() as http:
        model = chat_model(http, gw.ALIASES[provider], max_tokens=64).bind_tools(
            toolbox.definitions()
        )
        agent = langgraph_agent(model, langchain_tools(toolbox))
        state = await agent.ainvoke(
            {"messages": [("user", "Inspect records.")]}, {"recursion_limit": 8}
        )
    assert state["messages"][-1].content == "Synthetic answer after 2 tool rounds."
    assert toolbox.executed == ["lookup_record", "lookup_record"]
    assert gateway.states() == {"COMMITTED": 3}
    # LangGraph's ToolNode names tool messages; langchain-openai does not send that name.
    assert all("name" not in m for m in sent(gateway)["messages"] if m["role"] == "tool")


@pytest.mark.asyncio
async def test_langgraph_prebuilt_react_agent_tool_loop(registry_data, verified_settings):
    pytest.importorskip("langgraph")
    import warnings

    from langgraph.prebuilt import create_react_agent

    gateway = build(registry_data, verified_settings, "groq", loop_script(3))
    toolbox = Toolbox()
    async with gateway.http() as http:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            agent = create_react_agent(
                chat_model(http, "g-one", max_tokens=64), langchain_tools(toolbox)
            )
        state = await agent.ainvoke(
            {"messages": [("user", "Inspect records.")]}, {"recursion_limit": 8}
        )
    assert state["messages"][-1].content == "Synthetic answer after 2 tool rounds."
    assert gateway.states() == {"COMMITTED": 3}
    assert "parallel_tool_calls" not in sent(gateway)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["groq", "openrouter"])
async def test_langchain_streaming_tool_loop(registry_data, verified_settings, provider):
    from langchain_core.messages import HumanMessage, ToolMessage

    caps = ("tool_calling", "tool_history", "streaming", "tool_call_streaming")
    gateway = build(registry_data, verified_settings, provider, loop_script(3), caps, stream=True)
    toolbox = Toolbox()
    async with gateway.http() as http:
        llm = chat_model(http, gw.ALIASES[provider], max_tokens=64).bind_tools(
            toolbox.definitions()
        )
        messages = [HumanMessage(content="Inspect records.")]
        for _ in range(3):
            reply = None
            async for chunk in llm.astream(messages):
                reply = chunk if reply is None else reply + chunk
            messages.append(reply)
            if not reply.tool_calls:
                break
            for call in reply.tool_calls:
                result = toolbox.execute(call["name"], json.dumps(call["args"]))
                messages.append(ToolMessage(content=result, tool_call_id=call["id"]))
    assert messages[-1].content == "Synthetic answer after 2 tool rounds."
    assert gateway.states() == {"COMMITTED": 3}
    assert "stream_options" not in sent(gateway)  # LangChain default: stream_usage off


# -- Virtual aliases ------------------------------------------------------------------------
def two_agent_targets(registry_data, *, groq_requests=None):
    gw.configure(registry_data, "openrouter")
    gw.configure(registry_data, "groq", request_capacity=groq_requests)
    for target in registry_data["targets"]:
        target["priority"] = {"g-one": 100, "o-one": 0}.get(target["id"], 50)
    return gw.add_virtual_alias(registry_data, "auto-agent", ["g-one", "o-one"])


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_virtual_alias_langchain_loop_is_refused_at_the_second_turn(
    registry_data, verified_settings
):
    """UNSUPPORTED by design: tool history on a virtual alias (``core/service.py``).

    LangChain keeps the configured model name for every turn. The second request carries
    tool history on ``auto-agent`` and is refused before any reservation, so the
    conversation can never move to another provider.
    """
    two_agent_targets(registry_data)
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel(loop_script(3)), provider="groq"
    )
    import openai

    async with gateway.http() as http:
        with pytest.raises(openai.BadRequestError) as caught:
            await langchain_loop(
                chat_model(http, "auto-agent", max_tokens=64), Toolbox(), "x", max_turns=3
            )
    assert caught.value.body["code"] == "unsupported_capability"
    assert len(gateway.upstream.bodies) == 1 and gateway.states() == {"COMMITTED": 1}
    assert sent(gateway)["model"] == "auto-agent"
    assert any(m.get("tool_calls") for m in sent(gateway)["messages"])


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_virtual_alias_langgraph_agent_is_refused_at_the_second_turn(
    registry_data, verified_settings
):
    pytest.importorskip("langgraph")
    import openai

    two_agent_targets(registry_data)
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel(loop_script(3)), provider="groq"
    )
    toolbox = Toolbox()
    async with gateway.http() as http:
        model = chat_model(http, "auto-agent", max_tokens=64).bind_tools(toolbox.definitions())
        agent = langgraph_agent(model, langchain_tools(toolbox))
        with pytest.raises(openai.BadRequestError) as caught:
            await agent.ainvoke({"messages": [("user", "x")]}, {"recursion_limit": 8})
    assert caught.value.body["code"] == "unsupported_capability"
    assert toolbox.executed == ["lookup_record"]  # the tool ran once, then turn 2 was refused
    assert len(gateway.upstream.bodies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("framework", ["langchain", "langgraph"])
async def test_task_level_selection_pins_one_physical_target(
    registry_data, verified_settings, framework
):
    """Select through the virtual alias once, then keep the returned physical alias."""
    if framework == "langgraph":
        pytest.importorskip("langgraph")
    two_agent_targets(registry_data)
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel(loop_script(3)), provider="groq"
    )
    toolbox = Toolbox()
    async with gateway.http() as http:
        model = PinnedModel(http, "auto-agent", {"g-one", "o-one"}, toolbox, max_tokens=64)
        if framework == "langchain":
            from langchain_core.messages import HumanMessage, ToolMessage

            messages = [HumanMessage(content="x")]
            while True:
                reply = await model.ainvoke(messages)
                messages.append(reply)
                if not reply.tool_calls:
                    break
                for call in reply.tool_calls:
                    content = toolbox.execute(call["name"], json.dumps(call["args"]))
                    messages.append(ToolMessage(content=content, tool_call_id=call["id"]))
        else:
            agent = langgraph_agent(model, langchain_tools(toolbox))
            await agent.ainvoke({"messages": [("user", "x")]}, {"recursion_limit": 8})
    assert model.pinned == "g-one"
    models = [sent(gateway, i)["model"] for i in range(3)]
    assert models == ["auto-agent", "g-one", "g-one"]
    assert {row[1] for row in gateway.reservations()} == {"g-one"}
    assert gateway.states() == {"COMMITTED": 3}


@pytest.mark.asyncio
async def test_independent_tasks_may_use_different_providers_but_never_switch_mid_task(
    registry_data, verified_settings
):
    two_agent_targets(registry_data, groq_requests=3)
    gateway = gw.build(
        registry_data, verified_settings, ScriptedModel(loop_script(2)), provider="groq"
    )
    from langchain_core.messages import HumanMessage, ToolMessage

    async def task(toolbox):
        model = PinnedModel(http, "auto-agent", {"g-one", "o-one"}, toolbox, max_tokens=64)
        messages = [HumanMessage(content="x")]
        while True:
            reply = await model.ainvoke(messages)
            messages.append(reply)
            if not reply.tool_calls:
                return model.pinned
            for call in reply.tool_calls:
                content = toolbox.execute(call["name"], json.dumps(call["args"]))
                messages.append(ToolMessage(content=content, tool_call_id=call["id"]))

    import openai

    async with gateway.http() as http:
        assert await task(Toolbox()) == "g-one"  # 2 Groq requests; 1 left
        # The next task starts on Groq (1 request left) and needs 2: it stops explicitly
        # at its second turn instead of moving the conversation to OpenRouter.
        with pytest.raises(openai.RateLimitError) as caught:
            await task(Toolbox())
        assert caught.value.body["code"] == "local_quota_exhausted"
        # A new, independent task is routed to the remaining eligible provider.
        assert await task(Toolbox()) == "o-one"
    targets = [row[1] for row in gateway.reservations()]
    assert targets == ["g-one", "g-one", "g-one", "o-one", "o-one"]


# -- Structured output request shapes ------------------------------------------------------
class Flat(BaseModel):
    site: str
    count: int


class WithOptional(BaseModel):
    site: str
    note: Optional[str] = None


class Inner(BaseModel):
    value: int


class Nested(BaseModel):
    inner: Inner


class Tree(BaseModel):
    name: str
    children: list["Tree"] = []


class OpenMap(BaseModel):
    counts: dict[str, int]


FLAT_JSON = '{"site":"beta","count":2}'


async def structured(gateway, schema, method=None):
    async with gateway.http() as http:
        llm = chat_model(http, "g-one", max_tokens=64)
        kwargs = {} if method is None else {"method": method}
        return await llm.with_structured_output(schema, **kwargs).ainvoke("Summarize.")


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [None, "json_schema", "json_mode"])
async def test_langchain_structured_output_flat_model(registry_data, verified_settings, method):
    gateway = build(registry_data, verified_settings, "groq", [final(FLAT_JSON)], JSON_CAPS)
    result = await structured(gateway, Flat, method)
    assert result == Flat(site="beta", count=2)
    body = sent(gateway)
    if method == "json_mode":
        assert body["response_format"] == {"type": "json_object"}
    else:
        schema = body["response_format"]["json_schema"]
        assert schema["strict"] is True and schema["schema"]["additionalProperties"] is False
        assert schema["schema"]["required"] == ["site", "count"]
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema, payload",
    [
        (WithOptional, '{"site":"beta","note":null}'),  # nullable anyOf
        (Nested, '{"inner":{"value":3}}'),  # local $defs/$ref
    ],
)
async def test_langchain_structured_output_optional_and_nested_models(
    registry_data, verified_settings, schema, payload
):
    """H02: nullable ``anyOf`` and local ``$defs`` references are inside the bounded subset.

    The client sends ``$defs``/``$ref``; the provider receives the inlined schema.
    """
    gateway = build(registry_data, verified_settings, "groq", [final(payload)], JSON_CAPS)
    assert await structured(gateway, schema) == schema.model_validate_json(payload)
    upstream = json.dumps(gateway.upstream.bodies[0]["response_format"])
    assert "$ref" not in upstream and "$defs" not in upstream
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_langchain_structured_output_recursive_model_is_refused(
    registry_data, verified_settings
):
    """A recursive model (a ``$ref`` cycle) stays refused before any reservation."""
    import openai

    gateway = build(registry_data, verified_settings, "groq", [final("{}")], JSON_CAPS)
    with pytest.raises(openai.BadRequestError) as caught:
        await structured(gateway, Tree)
    assert caught.value.body["code"] == "invalid_request"
    assert "recursive schema unsupported" in rejection(sent(gateway))[2]
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


@pytest.mark.asyncio
async def test_langchain_structured_output_open_map_is_accepted(registry_data, verified_settings):
    """``additionalProperties`` with a type (``dict[str, int]``) is inside the subset."""
    gateway = build(
        registry_data, verified_settings, "groq", [final('{"counts":{"a":1}}')], JSON_CAPS
    )
    assert await structured(gateway, OpenMap) == OpenMap(counts={"a": 1})
    assert sent(gateway)["response_format"]["json_schema"]["schema"]["properties"]["counts"][
        "additionalProperties"
    ] == {"type": "integer"}


@pytest.mark.asyncio
@pytest.mark.parametrize("listed", [True, False])
async def test_langchain_function_calling_structured_output(
    registry_data, verified_settings, listed
):
    """H02: ``method="function_calling"`` sends ``parallel_tool_calls: false`` and a named
    choice. Forwarded only when the target lists the parameter; otherwise refused (400)."""
    import openai

    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        [tool_turn(("Flat", FLAT_JSON))],
        JSON_CAPS + ("named_tool_selection",),
        supported_parameters=("max_tokens", "parallel_tool_calls") if listed else None,
    )
    if not listed:
        with pytest.raises(openai.BadRequestError) as caught:
            await structured(gateway, Flat, "function_calling")
        assert caught.value.body["code"] == "unsupported_capability"
        assert gateway.upstream.bodies == [] and gateway.reservations() == []
        return
    assert await structured(gateway, Flat, "function_calling") == Flat(site="beta", count=2)
    body = sent(gateway)
    assert body["parallel_tool_calls"] is False
    assert body["tool_choice"] == {"type": "function", "function": {"name": "Flat"}}
    upstream = gateway.upstream.bodies[0]
    assert upstream["parallel_tool_calls"] is False
    assert upstream["tool_choice"] == {"type": "function", "function": {"name": "Flat"}}
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [True, False])
async def test_langchain_parallel_tool_calls_control(registry_data, verified_settings, value):
    """H02: ``bind_tools(parallel_tool_calls=...)`` is forwarded to a target that lists the
    parameter; ``True`` also needs ``multiple_tool_calls``. Negative cases: see H02 tests."""
    caps = gw.AGENT_CAPABILITIES + (("multiple_tool_calls",) if value else ())
    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        [final("x")],
        caps,
        supported_parameters=("max_tokens", "parallel_tool_calls"),
    )
    async with gateway.http() as http:
        llm = chat_model(http, "g-one", max_tokens=64).bind_tools(
            Toolbox().definitions(), parallel_tool_calls=value
        )
        assert (await llm.ainvoke("x")).content == "x"
    assert sent(gateway)["parallel_tool_calls"] is value
    assert gateway.upstream.bodies[0]["parallel_tool_calls"] is value


@pytest.mark.asyncio
@pytest.mark.parametrize("authorized", [True, False])
async def test_langgraph_response_format_after_tool_loop(
    registry_data, verified_settings, authorized
):
    """H02 (H01 N1): ``create_react_agent(response_format=...)``: JSON output after the
    tool loop. Needs ``json_after_tool_history``; refused before dispatch otherwise."""
    pytest.importorskip("langgraph")
    import warnings

    import openai
    from langgraph.prebuilt import create_react_agent

    gateway = build(
        registry_data,
        verified_settings,
        "groq",
        loop_script(2) + [final(FLAT_JSON)],
        JSON_CAPS + (("json_after_tool_history",) if authorized else ()),
    )
    toolbox = Toolbox()
    async with gateway.http() as http:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            agent = create_react_agent(
                chat_model(http, "g-one", max_tokens=64),
                langchain_tools(toolbox),
                response_format=Flat,
            )
        if not authorized:
            with pytest.raises(openai.BadRequestError) as caught:
                await agent.ainvoke({"messages": [("user", "x")]}, {"recursion_limit": 8})
            assert caught.value.body["code"] == "unsupported_capability"
        else:
            state = await agent.ainvoke({"messages": [("user", "x")]}, {"recursion_limit": 8})
            assert state["structured_response"] == Flat(site="beta", count=2)
    body = sent(gateway)
    assert "response_format" in body and any(m["role"] == "tool" for m in body["messages"])
    assert "tools" not in body
    calls = 3 if authorized else 2
    assert len(gateway.upstream.bodies) == calls and gateway.states() == {"COMMITTED": calls}


# -- Message shapes ---------------------------------------------------------------------------
def lc_history(variant):
    from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

    human = HumanMessage(content="Look up rec-001.")
    ai = AIMessage(
        content="",
        tool_calls=[{"id": "call_a", "name": "lookup_record", "args": {"record_id": "rec-001"}}],
    )
    tool = ToolMessage(content='{"ok":true}', tool_call_id="call_a", name="lookup_record")
    if variant == "ai_name":
        ai.name = "researcher"
    elif variant == "human_name":
        human.name = "analyst"
    elif variant == "human_text_blocks":
        human.content = [{"type": "text", "text": "Look up rec-001."}]
    elif variant == "tool_text_blocks":
        tool.content = [{"type": "text", "text": '{"ok":true}'}]
    elif variant == "human_image_block":
        human.content = [
            {"type": "text", "text": "Look."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
        ]
    prefix = [SystemMessage(content="Be brief.")] if variant == "system" else []
    return prefix + [human, ai, tool]


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["plain", "system"])
async def test_langchain_message_shapes_accepted(registry_data, verified_settings, variant):
    gateway = build(registry_data, verified_settings, "groq", [final("x"), final("Done.")])
    async with gateway.http() as http:
        llm = chat_model(http, "g-one", max_tokens=64).bind_tools(Toolbox().definitions())
        assert (await llm.ainvoke(lc_history(variant))).content == "Done."


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "variant, index, expected",
    [
        ("ai_name", 1, {"name": "researcher"}),
        ("human_name", 0, {"name": "analyst"}),
        ("human_text_blocks", 0, {"content": "Look up rec-001."}),
        ("tool_text_blocks", 2, {"content": '{"ok":true}'}),
    ],
)
async def test_langchain_message_shapes_h02(
    registry_data, verified_settings, variant, index, expected
):
    """H02: message ``name`` is forwarded; text-only blocks are sent as one string."""
    gateway = build(registry_data, verified_settings, "groq", [final("x"), final("Done.")])
    async with gateway.http() as http:
        llm = chat_model(http, "g-one", max_tokens=64).bind_tools(Toolbox().definitions())
        assert (await llm.ainvoke(lc_history(variant))).content == "Done."
    upstream = gateway.upstream.bodies[0]["messages"][index]
    assert {key: upstream[key] for key in expected} == expected
    assert gateway.states() == {"COMMITTED": 1}


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_langchain_image_block_is_refused(registry_data, verified_settings):
    """Non-text content stays refused before any reservation (no multimodal support)."""
    import openai

    gateway = build(registry_data, verified_settings, "groq", [final("x")])
    async with gateway.http() as http:
        llm = chat_model(http, "g-one", max_tokens=64).bind_tools(Toolbox().definitions())
        with pytest.raises(openai.BadRequestError):
            await llm.ainvoke(lc_history("human_image_block"))
    kind, loc, message = rejection(sent(gateway))
    assert loc[0] == "messages" and "only text content blocks are supported" in message
    assert gateway.upstream.bodies == [] and gateway.reservations() == []


# -- OpenAI SDK shapes -------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema, accepted",
    # H02: optional (nullable anyOf) and nested ($defs/$ref) models are accepted.
    [(Flat, True), (OpenMap, True), (WithOptional, True), (Nested, True), (Tree, False)],
)
async def test_openai_sdk_parse_with_pydantic_models(
    registry_data, verified_settings, schema, accepted
):
    import openai

    payload = {
        Flat: FLAT_JSON,
        OpenMap: '{"counts":{"a":1}}',
        WithOptional: '{"site":"beta","note":null}',
        Nested: '{"inner":{"value":3}}',
    }.get(schema, "{}")
    gateway = build(registry_data, verified_settings, "groq", [final(payload)], JSON_CAPS)
    async with gateway.openai() as client:
        if accepted:
            response = await client.chat.completions.parse(
                model="g-one",
                messages=[{"role": "user", "content": "x"}],
                response_format=schema,
                max_tokens=64,
            )
            assert response.choices[0].message.parsed is not None
        else:
            with pytest.raises(openai.BadRequestError):
                await client.chat.completions.parse(
                    model="g-one",
                    messages=[{"role": "user", "content": "x"}],
                    response_format=schema,
                    max_tokens=64,
                )
            assert gateway.upstream.bodies == []


@pytest.mark.asyncio
@pytest.mark.baseline_refusal
async def test_openai_sdk_strict_function_tool_is_refused(registry_data, verified_settings):
    import openai
    from openai import pydantic_function_tool

    gateway = build(registry_data, verified_settings, "groq", [final("x")])
    async with gateway.openai() as client:
        with pytest.raises(openai.BadRequestError):
            await client.chat.completions.create(
                model="g-one",
                messages=[{"role": "user", "content": "x"}],
                tools=[pydantic_function_tool(Flat)],
                max_tokens=64,
            )
    assert rejection(sent(gateway))[0] == "literal_error"  # strict must be false or absent


@pytest.mark.asyncio
@pytest.mark.parametrize("style", ["object", "exclude_none", "exclude_unset", "model_dump"])
async def test_openai_sdk_assistant_history_styles(registry_data, verified_settings, style):
    script = [tool_turn(("lookup_record", '{"record_id":"rec-001"}')), final("Done.")]
    gateway = build(registry_data, verified_settings, "groq", script)
    import openai

    async with gateway.openai() as client:
        messages = [{"role": "user", "content": "x"}]
        tools = Toolbox().definitions()
        first = await client.chat.completions.create(
            model="g-one", messages=messages, tools=tools, max_tokens=64
        )
        message = first.choices[0].message
        messages.append(
            {
                "object": message,
                "exclude_none": message.model_dump(exclude_none=True),
                "exclude_unset": message.model_dump(exclude_unset=True),
                "model_dump": message.model_dump(),
            }[style]
        )
        messages.append({"role": "tool", "tool_call_id": message.tool_calls[0].id, "content": "{}"})
        if style == "model_dump":  # null refusal/annotations/audio/function_call keys
            with pytest.raises(openai.BadRequestError):
                await client.chat.completions.create(
                    model="g-one", messages=messages, tools=tools, max_tokens=64
                )
            assert rejection(sent(gateway))[0] == "extra_forbidden"
        else:
            second = await client.chat.completions.create(
                model="g-one", messages=messages, tools=tools, max_tokens=64
            )
            assert second.choices[0].message.content == "Done."
