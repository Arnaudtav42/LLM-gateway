"""H04: what the H03 Gemini continuation guard does and does not guarantee.

The guard is an existing rolling REQUESTS limit on the Gemini quota scope, sized below the
in-memory continuation store (H03: 240 requests per 1800 s for a 1800 s / 256-entry
store). These tests drive the quota ledger clock (wall time) and the continuation store
clock (monotonic time) from one synthetic time source, so boundaries are exact, and they
also show the conditions under which the bound does NOT hold.
"""

import copy
from datetime import datetime, timedelta, timezone

import pytest
from agent_harness import gateway as gw
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, Turn, final, tool_turn

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.domain.errors import QuotaConfigurationError
from zerocost_gateway.quotas.manager import manager_for

TOOLS = Toolbox().definitions()


class SyntheticTime:
    """One source for both clocks; ``jump_wall`` moves only the wall clock."""

    def __init__(self):
        # Created after the ledger was opened with the real clock: the ledger refuses a
        # clock that is behind its last transaction.
        self.start = datetime.now(timezone.utc)
        self.offset = 0.0
        self.wall_skew = 0.0

    def advance(self, seconds):
        self.offset += seconds

    def jump_wall(self, seconds):
        self.wall_skew += seconds

    def monotonic(self):
        return 1000.0 + self.offset

    def wall(self):
        return self.start + timedelta(seconds=self.offset + self.wall_skew)


def guard(registry_data, scope="gemini-scope", *, capacity, window):
    for limit in registry_data["quota_limits"]:
        if limit["scope_id"] == scope and limit["metric"] == "REQUESTS":
            limit.update(capacity=capacity, window={"type": "rolling", "duration_seconds": window})


def build(registry_data, settings, script, *, ttl, entries, caps=gw.AGENT_CAPABILITIES):
    gw.configure(registry_data, "gemini", caps)
    settings = settings.model_copy(
        update={"gemini_continuation_ttl_seconds": ttl, "gemini_continuation_max_entries": entries}
    )
    gateway = gw.build(registry_data, settings, ScriptedModel(script, wire="gemini"), provider=None)
    repository = gateway.service._get_quota_manager().repository  # opens the ledger
    time = SyntheticTime()
    gateway.service.continuations.clock = time.monotonic
    repository.clock = time.wall
    return gateway, time


def store(gateway):
    return gateway.service.continuations


async def text(client, n, alias="m-one"):
    import openai

    try:
        await client.chat.completions.create(
            model=alias, messages=[{"role": "user", "content": f"Task {n}."}], max_tokens=64
        )
        return "ok"
    except openai.APIStatusError as error:
        return error.body["code"]


# -- the rolling boundary, with both clocks in step ---------------------------------------
@pytest.mark.asyncio
async def test_rolling_guard_with_window_equal_to_ttl_holds_entries_at_or_below_capacity(
    registry_data, verified_settings
):
    guard(registry_data, capacity=3, window=600)
    gateway, time = build(registry_data, verified_settings, [final("t")], ttl=600, entries=4)
    async with gateway.openai() as client:
        assert [await text(client, n) for n in range(3)] == ["ok"] * 3
        assert len(store(gateway)._entries) == 3
        time.advance(599)
        assert await text(client, 3) == "local_quota_exhausted"  # before dispatch
        time.advance(1)  # t+600: the entries have expired; the ledger still counts them
        assert await text(client, 4) == "local_quota_exhausted"
        assert len(store(gateway)._entries) == 0
        time.advance(1)  # t+601: both released
        assert await text(client, 5) == "ok"
    assert len(store(gateway)._entries) == 1
    assert store(gateway)._slots == set()  # refused requests released their slots
    assert len(gateway.upstream.bodies) == 4


@pytest.mark.asyncio
async def test_one_request_creates_at_most_one_entry_even_with_several_tool_calls(
    registry_data, verified_settings
):
    script = [
        tool_turn(
            ("lookup_record", '{"record_id":"rec-001"}'),
            ("lookup_record", '{"record_id":"rec-002"}'),
        )
    ]
    caps = (*gw.AGENT_CAPABILITIES, "multiple_tool_calls")
    gateway, _ = build(registry_data, verified_settings, script, ttl=600, entries=8, caps=caps)
    async with gateway.openai() as client:
        reply = await client.chat.completions.create(
            model="m-one",
            messages=[{"role": "user", "content": "Two records."}],
            tools=TOOLS,
            max_tokens=64,
        )
    assert len(reply.choices[0].message.tool_calls) == 2
    assert len(store(gateway)._entries) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["timeout", "malformed_json", "http_500"])
async def test_failed_and_unknown_requests_count_in_the_guard_but_store_nothing(
    registry_data, verified_settings, fault
):
    guard(registry_data, capacity=2, window=600)
    gateway, _ = build(registry_data, verified_settings, [Turn(fault=fault)], ttl=600, entries=4)
    async with gateway.openai() as client:
        first = await text(client, 0)
        assert first != "ok"
        assert await text(client, 1) != "ok"
        assert await text(client, 2) == "local_quota_exhausted"
    assert store(gateway)._entries == {} and store(gateway)._slots == set()
    assert sum(gateway.states().values()) == 2  # both attempts stay counted (conservative)


# -- the conditions under which the bound does NOT hold ------------------------------------
def second_gemini_target(registry_data, *, shared_guard):
    """A second Gemini target in ANOTHER account, with its own scope (same process store).

    A scope of type ``account`` already covers every credential and target of that
    account, so the gap only appears across accounts or projects."""
    registry_data["accounts"].append(
        {
            "id": "m-acct-2",
            "provider_id": "gemini",
            "enabled": True,
            "billing_policy": "free_only",
            "authorization_status": "authorized",
        }
    )
    registry_data["credentials"].append(
        {
            "id": "m-key-2",
            "account_id": "m-acct-2",
            "secret_reference": "GEMINI_TEST_2",
            "enabled": True,
        }
    )
    registry_data["quota_scopes"].append(
        {
            "id": "gemini-scope-2",
            "provider_id": "gemini",
            "scope_type": "account",
            "entity_ids": ["m-acct-2"],
        }
    )
    registry_data["quota_limits"] += [
        {
            **copy.deepcopy(limit),
            "id": limit["id"].replace("gemini-scope", "gemini-scope-2"),
            "scope_id": "gemini-scope-2",
        }
        for limit in registry_data["quota_limits"]
        if limit["scope_id"] == "gemini-scope"
    ]
    one = next(t for t in registry_data["targets"] if t["id"] == "m-one")
    evidence = next(
        e for e in registry_data["verification_evidence"] if e["id"] == "m-one-evidence"
    )
    registry_data["verification_evidence"].append(
        {
            **copy.deepcopy(evidence),
            "id": "m-two-evidence",
            "credential_id": "m-key-2",
            "account_id": "m-acct-2",
        }
    )
    registry_data["targets"].append(
        {
            **copy.deepcopy(one),
            "id": "m-two",
            "public_model_alias": "m-two",
            "credential_id": "m-key-2",
            "account_id": "m-acct-2",
            "verification_evidence_id": "m-two-evidence",
            "quota_scope_ids": ["gemini-scope-2"],
        }
    )
    if shared_guard:
        registry_data["quota_scopes"].append(
            {
                "id": "gemini-guard",
                "provider_id": "gemini",
                "scope_type": "provider",
                "entity_ids": ["gemini"],
            }
        )
        registry_data["quota_limits"].append(
            {
                "id": "gemini-guard-requests",
                "scope_id": "gemini-guard",
                "metric": "REQUESTS",
                "capacity": 3,
                "window": {"type": "rolling", "duration_seconds": 600},
                "accounting_basis": "actual",
                "source": "local",
                "enabled": True,
            }
        )
        for target in registry_data["targets"]:
            if target["provider_id"] == "gemini":
                target["quota_scope_ids"] = [*target["quota_scope_ids"], "gemini-guard"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_guard", [False, True])
async def test_per_scope_guards_do_not_cover_a_store_shared_by_several_gemini_targets(
    registry_data, verified_settings, shared_guard
):
    """The store is per process, shared by every Gemini target, credential and alias."""
    guard(registry_data, capacity=3, window=600)
    second_gemini_target(registry_data, shared_guard=shared_guard)
    guard(registry_data, "gemini-scope-2", capacity=3, window=600)
    gateway, _ = build(registry_data, verified_settings, [final("t")], ttl=600, entries=8)
    async with gateway.openai() as client:
        results = [await text(client, n, alias) for alias in ("m-one", "m-two") for n in range(3)]
    if shared_guard:  # one provider-scope guard on every Gemini target: bound holds
        assert results.count("ok") == 3 and len(store(gateway)._entries) == 3
    else:  # two independent 3-request guards: 6 entries in a store the guard meant as 3
        assert results == ["ok"] * 6 and len(store(gateway)._entries) == 6


@pytest.mark.asyncio
async def test_a_forward_wall_clock_jump_releases_the_guard_before_the_entries_expire(
    registry_data, verified_settings
):
    """Ledger windows use wall time, the store uses monotonic time (for example a laptop
    sleep while Docker Desktop's VM clock is resynchronized)."""
    guard(registry_data, capacity=2, window=600)
    gateway, time = build(registry_data, verified_settings, [final("t")], ttl=600, entries=3)
    async with gateway.openai() as client:
        assert [await text(client, n) for n in range(2)] == ["ok", "ok"]
        time.jump_wall(601)  # the ledger window has passed; the store's has not
        assert await text(client, 2) == "ok"  # admitted: 3 entries, store now full
        assert await text(client, 3) == "continuation_unavailable"
    assert len(store(gateway)._entries) == 3


@pytest.mark.asyncio
async def test_after_a_restart_the_ledger_still_counts_while_the_store_is_empty(
    registry_data, verified_settings
):
    guard(registry_data, capacity=2, window=600)
    gateway, _ = build(registry_data, verified_settings, [final("t")], ttl=600, entries=3)
    async with gateway.openai() as client:
        assert [await text(client, n) for n in range(2)] == ["ok", "ok"]
    restarted = gw.build(
        registry_data, gateway.settings, ScriptedModel([final("t")], wire="gemini"), provider=None
    )
    assert restarted.service.continuations._entries == {}
    async with restarted.openai() as client:
        assert await text(client, 9) == "local_quota_exhausted"  # conservative


@pytest.mark.asyncio
async def test_changing_a_used_guard_is_refused_and_store_settings_are_not_cross_checked(
    registry_data, verified_settings
):
    guard(registry_data, capacity=2, window=600)
    gateway, _ = build(registry_data, verified_settings, [final("t")], ttl=600, entries=3)
    async with gateway.openai() as client:
        assert await text(client, 0) == "ok"  # the guard is now used, hence pinned
    changed = copy.deepcopy(registry_data)
    guard(changed, capacity=5, window=600)
    with pytest.raises(QuotaConfigurationError) as caught:
        manager_for(gateway.settings, Registry(GatewayConfig.model_validate(changed)))
    assert caught.value.reason == "active_limit_modified"
    # Raising the store lifetime above the guard window is accepted silently: nothing
    # checks that the guard still matches the continuation settings.
    longer = gateway.settings.model_copy(update={"gemini_continuation_ttl_seconds": 1800})
    relaxed = gw.build(
        registry_data, longer, ScriptedModel([final("t")], wire="gemini"), provider=None
    )
    assert relaxed.service.continuations.ttl == 1800
