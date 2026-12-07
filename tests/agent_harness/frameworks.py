"""LangChain and LangGraph drivers for the synthetic harness (tests only).

Tools are LangChain ``StructuredTool`` wrappers around :class:`agent_harness.tools.Toolbox`;
a refused call returns a fixed error object and is never executed.
"""

import json

from .gateway import GATEWAY_KEY
from .tools import ToolError


def chat_model(gateway_http, alias, **kwargs):
    from langchain_openai import ChatOpenAI

    return ChatOpenAI(
        model=alias,
        api_key=GATEWAY_KEY,
        base_url="http://gw/v1",
        http_async_client=gateway_http,
        max_retries=0,
        **kwargs,
    )


def _invoke(toolbox, name, **kwargs):
    try:
        return toolbox.execute(name, json.dumps(kwargs, separators=(",", ":")))
    except ToolError as error:
        return json.dumps({"error": error.code})


def langchain_tools(toolbox):
    from langchain_core.tools import StructuredTool

    def bind(name):
        def run(**kwargs):
            return _invoke(toolbox, name, **kwargs)

        return run

    return [
        StructuredTool.from_function(
            func=bind(d["function"]["name"]),
            name=d["function"]["name"],
            description=d["function"]["description"],
            args_schema=d["function"]["parameters"],
        )
        for d in toolbox.definitions()
    ]


async def langchain_loop(llm, toolbox, task, *, max_turns):
    """The plain LangChain loop: ``bind_tools`` + ``ToolMessage``. Returns (status, messages)."""
    from langchain_core.messages import HumanMessage, ToolMessage

    bound = llm.bind_tools(toolbox.definitions())
    messages = [HumanMessage(content=task)]
    for _ in range(max_turns):
        reply = await bound.ainvoke(messages)
        messages.append(reply)
        if not reply.tool_calls:
            return "final", messages
        for call in reply.tool_calls:
            content = _invoke(toolbox, call["name"], **call["args"])
            messages.append(ToolMessage(content=content, tool_call_id=call["id"]))
    return "budget:max_turns", messages


class PinnedModel:
    """Task-level pinning: the first answer's physical alias is used for every later turn.

    ``allowed`` lists the physical aliases the task accepts; anything else stops the task
    before any tool runs. Nothing is switched once the task has started.
    """

    def __init__(self, gateway_http, alias, allowed, toolbox, **kwargs):
        self.http, self.alias, self.allowed = gateway_http, alias, set(allowed)
        self.toolbox, self.kwargs = toolbox, kwargs
        self.pinned = None

    def bound(self):
        return chat_model(self.http, self.pinned or self.alias, **self.kwargs).bind_tools(
            self.toolbox.definitions()
        )

    async def ainvoke(self, messages):
        reply = await self.bound().ainvoke(messages)
        resolved = reply.response_metadata.get("model_name")
        if self.pinned is None:
            if resolved not in self.allowed:
                raise RuntimeError("resolved alias not allowed for this task")
            self.pinned = resolved
        elif resolved != self.pinned:
            raise RuntimeError("pinned alias changed during the task")
        return reply


def langgraph_agent(model, tools):
    """A canonical LangGraph tool loop: model node, ``ToolNode`` and ``tools_condition``."""
    from langgraph.graph import START, MessagesState, StateGraph
    from langgraph.prebuilt import ToolNode, tools_condition

    async def call_model(state):
        return {"messages": [await model.ainvoke(state["messages"])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)
    graph.add_edge("tools", "model")
    return graph.compile()
