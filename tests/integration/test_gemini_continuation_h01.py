"""H01 Gemini native continuation: lifetime, capacity, restart and binding (offline).

A deterministic clock is injected into a fresh ``ContinuationStore`` so that expiry is
reproduced without waiting. Production defaults are only read, never changed.
"""

import copy

import pytest
from agent_harness import gateway as gw
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, final, loop_script

from zerocost_gateway.domain.contracts import ChatMessage
from zerocost_gateway.providers.gemini_continuation import ContinuationError, ContinuationStore

TOOLS = Toolbox().definitions()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def build(registry_data, settings, script, *, clock=None, store_kwargs=None):
    gw.configure(registry_data, "gemini")
    gateway = gw.build(
        registry_data, settings, ScriptedModel(script, wire="gemini"), provider="gemini"
    )
    if clock is not None:
        gateway.service.continuations = ContinuationStore(clock=clock, **(store_kwargs or {}))
    return gateway


async def turn(client, messages, alias="m-one"):
    """One OpenAI SDK turn; on a tool call, append the call and a synthetic result."""
    response = await client.chat.completions.create(
        model=alias, messages=messages, tools=TOOLS, max_tokens=64
    )
    message = response.choices[0].message
    messages.append(message)
    for call in message.tool_calls or []:
        messages.append({"role": "tool", "tool_call_id": call.id, "content": '{"ok":true}'})
    return message


def test_production_defaults_are_unchanged(registry_data, verified_settings):
    gateway = build(registry_data, verified_settings, [final()])
    store = gateway.service.continuations
    assert (store.ttl, store.max_entries, store.max_bytes) == (600, 128, 65536)
    # Worst-case retained native parts today: 128 x 64 KiB = 8 MiB of process memory.
    assert store.max_entries * store.max_bytes == 8 * 1024 * 1024


@pytest.mark.asyncio
async def test_lifetime_counts_from_the_first_turn_and_reads_never_extend_it(
    registry_data, verified_settings
):
    import openai

    clock = Clock()
    gateway = build(registry_data, verified_settings, loop_script(4), clock=clock)
    messages = [{"role": "user", "content": "x"}]
    async with gateway.openai() as client:
        await turn(client, messages)  # entry 1 written at t=0
        clock.now += 590
        await turn(client, messages)  # reads entry 1; writes entry 2 at t=590
        clock.now += 11  # t=601: entry 1 expired, entry 2 still valid
        with pytest.raises(openai.BadRequestError) as caught:
            await turn(client, messages)
    assert caught.value.body["code"] == "continuation_unavailable"
    assert len(gateway.upstream.bodies) == 2  # refused before the third dispatch
    assert gateway.states() == {"COMMITTED": 2}


@pytest.mark.asyncio
async def test_ten_turn_conversation_inside_the_lifetime(registry_data, verified_settings):
    clock = Clock()
    gateway = build(registry_data, verified_settings, loop_script(10), clock=clock)
    messages = [{"role": "user", "content": "x"}]
    async with gateway.openai() as client:
        for _ in range(10):
            message = await turn(client, messages)
            clock.now += 59  # 9 x 59 s = 531 s < 600 s
    assert message.content == "Synthetic answer after 9 tool rounds."
    assert gateway.states() == {"COMMITTED": 10}
    assert len(gateway.service.continuations._entries) == 10  # one entry per model turn


@pytest.mark.asyncio
async def test_full_store_refuses_the_next_turn_of_an_active_conversation(
    registry_data, verified_settings
):
    """No eviction: concurrent conversations that fill the store block every new turn."""
    import openai

    clock = Clock()
    gateway = build(
        registry_data,
        verified_settings,
        loop_script(2),
        clock=clock,
        store_kwargs={"max_entries": 8},
    )
    active = [{"role": "user", "content": "Task A"}]
    async with gateway.openai() as client:
        await turn(client, active)  # 1 entry
        for n in range(7):  # 7 other conversations: the store is now full
            await turn(client, [{"role": "user", "content": f"Task {n}"}])
        with pytest.raises(openai.BadRequestError) as caught:
            await turn(client, active)
        assert caught.value.body["code"] == "continuation_unavailable"
        dispatched = len(gateway.upstream.bodies)
        clock.now += 601  # everything expires: capacity returns, task A cannot resume
        with pytest.raises(openai.BadRequestError):
            await turn(client, active)
        await turn(client, [{"role": "user", "content": "Task B"}])  # a new task works
    assert dispatched == 8 and len(gateway.upstream.bodies) == 9


@pytest.mark.asyncio
async def test_default_capacity_of_128_entries(registry_data, verified_settings):
    import openai

    gateway = build(registry_data, verified_settings, loop_script(2), clock=Clock())
    async with gateway.openai() as client:
        for n in range(128):
            await turn(client, [{"role": "user", "content": f"Task {n}"}])
        with pytest.raises(openai.BadRequestError):
            await turn(client, [{"role": "user", "content": "Task 129"}])
    assert len(gateway.upstream.bodies) == 128


@pytest.mark.asyncio
async def test_restart_loses_every_pending_continuation(registry_data, verified_settings):
    import openai

    data = copy.deepcopy(registry_data)
    gateway = build(registry_data, verified_settings, loop_script(3))
    messages = [{"role": "user", "content": "x"}]
    async with gateway.openai() as client:
        await turn(client, messages)
    restarted = build(data, verified_settings, loop_script(3))  # same ledger, new process state
    async with restarted.openai() as client:
        with pytest.raises(openai.BadRequestError) as caught:
            await turn(client, messages)
    assert caught.value.body["code"] == "continuation_unavailable"
    assert restarted.upstream.bodies == []


@pytest.mark.asyncio
async def test_continuation_is_bound_to_its_target(registry_data, verified_settings):
    import openai

    second = copy.deepcopy(registry_data["targets"][2])
    second.update(id="m-two", public_model_alias="m-two")
    registry_data["targets"].append(second)
    gateway = build(registry_data, verified_settings, loop_script(3))
    messages = [{"role": "user", "content": "x"}]
    async with gateway.openai() as client:
        await turn(client, messages, "m-one")
        with pytest.raises(openai.BadRequestError) as caught:
            await turn(client, messages, "m-two")  # same model and account, other target
    assert caught.value.body["code"] == "continuation_unavailable"
    assert len(gateway.upstream.bodies) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("size, status, stored", [(30000, 200, 1), (70000, 502, 0)])
async def test_native_entry_byte_limit(registry_data, verified_settings, size, status, stored):
    """The 64 KiB per-entry limit: a larger native answer is refused after the provider
    answered (502, UNKNOWN: the result is never released), never truncated or stored."""
    gateway = build(registry_data, verified_settings, [final("x" * size)])
    async with gateway.http() as http:
        response = await http.post(
            "/v1/chat/completions",
            headers={"Authorization": f"Bearer {gw.GATEWAY_KEY}"},
            json={
                "model": "m-one",
                "messages": [{"role": "user", "content": "x"}],
                "tools": TOOLS,
                "max_tokens": 64,
            },
        )
    assert response.status_code == status
    assert len(gateway.service.continuations._entries) == stored
    if status == 502:
        assert response.json()["error"]["code"] == "provider_response"
        assert "x" * 100 not in response.text
        assert gateway.states() == {"UNKNOWN": 1}
    else:
        assert gateway.states() == {"COMMITTED": 1}


# -- Prepared for the H02 bounded opt-in settings (store-level; production unchanged) ----
@pytest.mark.parametrize("ttl, entries", [(600, 128), (1800, 256)])
def test_candidate_bounds_at_store_level(ttl, entries):
    clock = Clock()
    store = ContinuationStore(max_entries=entries, ttl=ttl, clock=clock)
    principal, target = b"p" * 32, ("t", "fingerprint")
    prefix = [ChatMessage(role="user", content="x")]

    def answer(n):
        return ChatMessage(role="assistant", content=f"answer {n}")

    store.save(principal, target, prefix, answer(0), [{"text": "a"}])
    clock.now += ttl - 1
    assert store.get(principal, target, prefix, answer(0)) == [{"text": "a"}]
    clock.now += 1
    with pytest.raises(ContinuationError):
        store.get(principal, target, prefix, answer(0))
    for n in range(1, entries + 1):
        store.save(principal, target, prefix, answer(n), [{"text": "m"}])
    with pytest.raises(ContinuationError):
        store.reserve_slot()
    assert entries * store.max_bytes <= 16 * 1024 * 1024  # 256 x 64 KiB = 16 MiB bound
