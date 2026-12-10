"""H03: offline agent examples, configuration examples and Gemini capacity facts.

* Every example in ``examples/agents/`` runs as a subprocess with a minimal environment
  and prints a PASS line (LangChain and LangGraph examples skip without those groups).
* ``config/agent.example.yaml`` and its H05 candidates validate offline, are fail-closed
  and hold no secret; ``config/agent.example.env`` loads and leaves defaults unchanged.
* The Gemini continuation-entry figures used in ``docs/hackathon/AGENT_GUIDE.md`` are
  measured here, not assumed.
"""

import asyncio
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from agent_harness import gateway as gw
from agent_harness.tools import Toolbox
from agent_harness.upstream import ScriptedModel, final, loop_script

from zerocost_gateway.config.registry import GatewayConfig
from zerocost_gateway.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "agents"
TOOLS = Toolbox().definitions()


# -- offline examples -----------------------------------------------------------------------
def run_example(name, tmp_path, extra_env=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **(extra_env or {})}
    return subprocess.run(
        [sys.executable, str(EXAMPLES / f"{name}.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    "name, needs",
    [
        ("openai_agent_loop", None),
        ("fresh_request_workaround", None),
        ("pinned_task", None),
        ("quota_exhaustion", None),
        ("langchain_tool_loop", "langchain_openai"),
        ("langgraph_structured", "langgraph"),
    ],
)
def test_example_runs_offline_and_passes(name, needs, tmp_path):
    if needs:
        pytest.importorskip(needs)
    result = run_example(name, tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.startswith(f"{name}: PASS"), result.stdout


def test_triage_worker_example_runs_offline_and_passes(tmp_path):
    # H05.2: the generic application worker, four scenarios against the real gateway.
    result = run_example("triage_worker_offline", tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    lines = result.stdout.splitlines()
    names = [line.split(":")[0] for line in lines]
    assert names == [
        "triage_normal_task",
        "triage_size_estimate",
        "triage_quota_exhaustion",
        "triage_unavailable_model",
    ]
    assert all(": PASS (" in line for line in lines), result.stdout


def test_examples_refuse_any_zerocost_variable(tmp_path):
    result = run_example("openai_agent_loop", tmp_path, {"ZEROCOST_STORAGE_KEY": "x"})
    assert result.returncode != 0
    assert "refusing to run" in result.stderr and "PASS" not in result.stdout


def test_examples_are_bounded_and_never_execute_arbitrary_code():
    scripts = sorted(p for p in EXAMPLES.glob("*.py") if not p.name.startswith(("_", "h04_")))
    assert len(scripts) == 8  # H05.2 added triage_worker and triage_worker_offline
    for path in scripts:
        text = path.read_text()
        if "import triage_worker" in text:  # its bounds live in the worker it drives
            text += (EXAMPLES / "triage_worker.py").read_text()
        assert "MAX_RESULT_BYTES" in text and "MAX_TOKENS" in text, path.name
        assert re.search(r"MAX_(REQUESTS|GRAPH_STEPS)", text), path.name
        assert not re.search(r"\b(eval|exec|subprocess|os\.system)\b", text), path.name
        assert "max_retries" not in text or "max_retries=0" in text
    shared = (EXAMPLES / "_offline.py").read_text()
    assert "socket.getaddrinfo = forbidden" in shared and "ZEROCOST_" in shared


# -- configuration examples -----------------------------------------------------------------
def load(name):
    return yaml.safe_load((ROOT / "config" / name).read_text())


def test_agent_registry_example_validates_and_is_fail_closed():
    data = load("agent.example.yaml")
    config = GatewayConfig.model_validate(data)
    assert config.policies.live_enabled is False
    assert config.policies.paid_fallback_enabled is False
    assert config.policies.free_only is True
    for section in (
        "providers",
        "accounts",
        "credentials",
        "models",
        "targets",
        "quota_limits",
        "virtual_models",
    ):
        assert data[section] and all(item["enabled"] is False for item in data[section])
    assert all(e["expires_at"].startswith("2000-") for e in data["verification_evidence"])
    assert all(p["allow_rate_limit_fallback"] is False for p in data["routing_profiles"])
    assert all(p["max_provider_attempts"] == 1 for p in data["routing_profiles"])
    # Only owner live-validated capabilities are declared; H02 features are candidates.
    for model in data["models"]:
        assert set(model["gateway_capabilities"]) <= {
            "text_generation",
            "tool_calling",
            "tool_history",
        }
        assert model["upstream_capabilities"] == model["gateway_capabilities"]
        assert model["supported_parameters"] == ["max_tokens"]


def test_h05_candidates_are_separate_and_validate_when_merged():
    data = load("agent.example.yaml")
    candidates = load("agent.h05-candidates.example.yaml")["candidates"]
    models = {m["id"]: m for m in data["models"]}
    assert {c["id"] for c in candidates} == set(models)
    for candidate in candidates:
        models[candidate["id"]].update(
            {k: v for k, v in candidate.items() if k not in {"id", "stage"}}
        )
    GatewayConfig.model_validate(data)  # still disabled and fail-closed
    gemini = models["agent-gemini-model"]
    gemini["gateway_capabilities"]["json_after_tool_history"] = True
    with pytest.raises(ValueError):
        GatewayConfig.model_validate(data)


@pytest.mark.parametrize(
    "name", ["agent.example.yaml", "agent.h05-candidates.example.yaml", "agent.example.env"]
)
def test_config_examples_hold_no_secret_or_private_value(name):
    text = (ROOT / "config" / name).read_text()
    for pattern in (
        r"sk-[A-Za-z0-9]{8}",
        r"gsk_[A-Za-z0-9]{8}",
        r"AIza[0-9A-Za-z_-]{8}",
        r"AQ\.[0-9A-Za-z_-]{8}",  # Gemini authorization keys (AI Studio default since 2026-05)
        "/" + "Users/",  # split so the repository privacy scan does not match itself
        r"/home/[a-z]",
        r"@[a-z0-9-]+\.[a-z]{2,}",
    ):
        assert not re.search(pattern, text), pattern
    assert "ZEROCOST_STORAGE_KEY" not in text and "GATEWAY_API_KEY" not in text


def test_agent_env_example_loads_and_production_defaults_are_unchanged():
    values = {}
    for line in (ROOT / "config" / "agent.example.env").read_text().splitlines():
        if line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.removeprefix("ZEROCOST_").lower()] = value
    settings = Settings(_env_file=None, gateway_api_key="gateway-test-secret", **values)
    assert settings.live_inference_enabled is False
    assert settings.paid_fallback_enabled is False
    assert settings.max_output_tokens == 1024
    assert (settings.gemini_continuation_ttl_seconds, settings.gemini_continuation_max_entries) == (
        1800,
        256,
    )
    defaults = Settings(_env_file=None, gateway_api_key="gateway-test-secret")
    assert defaults.max_output_tokens == 256
    assert (defaults.gemini_continuation_ttl_seconds, defaults.gemini_continuation_max_entries) == (
        600,
        128,
    )


# -- Gemini continuation entries: measured facts behind the capacity guidance --------------
class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def gemini_gateway(registry_data, settings, script, *, ttl=1800, entries=256):
    gw.configure(registry_data, "gemini")
    settings = settings.model_copy(
        update={"gemini_continuation_ttl_seconds": ttl, "gemini_continuation_max_entries": entries}
    )
    gateway = gw.build(registry_data, settings, ScriptedModel(script, wire="gemini"), provider=None)
    clock = Clock()
    gateway.service.continuations.clock = clock
    return gateway, clock


def entries(gateway):
    return len(gateway.service.continuations._entries)


async def agent(client, task, max_requests):
    messages = [{"role": "user", "content": task}]
    for _ in range(max_requests):
        reply = await client.chat.completions.create(
            model="m-one", messages=messages, tools=TOOLS, max_tokens=64
        )
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        if not message.tool_calls:
            return messages
        for call in message.tool_calls:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": '{"ok":true}'})
    raise AssertionError("budget exhausted")


@pytest.mark.asyncio
@pytest.mark.parametrize("turns", [5, 10, 20])
async def test_one_agent_holds_one_entry_per_turn_after_it_finishes(
    registry_data, verified_settings, turns
):
    gateway, clock = gemini_gateway(registry_data, verified_settings, loop_script(turns))
    async with gateway.openai() as client:
        await agent(client, "Task.", turns)
        first = set(gateway.service.continuations._entries)
        assert len(first) == turns  # finishing the conversation releases nothing
        clock.now += 1799
        await agent(client, "Second task.", turns)
        assert entries(gateway) == 2 * turns  # still held one second before expiry
        clock.now += 1
        await agent(client, "Third task.", turns)
    # Only the lifetime frees entries: the first task's are gone, the second's remain.
    assert entries(gateway) == 2 * turns
    assert not first & set(gateway.service.continuations._entries)


@pytest.mark.asyncio
@pytest.mark.parametrize("agents", [2, 4, 8])
async def test_concurrent_agents_add_up(registry_data, verified_settings, agents):
    gateway, _ = gemini_gateway(registry_data, verified_settings, loop_script(5))
    async with gateway.openai() as client:
        await asyncio.gather(*(agent(client, f"Task {n}.", 5) for n in range(agents)))
    assert entries(gateway) == 5 * agents


@pytest.mark.asyncio
async def test_repeated_tasks_never_share_entries_and_text_only_requests_store_one(
    registry_data, verified_settings
):
    gateway, _ = gemini_gateway(registry_data, verified_settings, loop_script(3))
    async with gateway.openai() as client:
        await agent(client, "Same task.", 3)
        await agent(client, "Same task.", 3)
    # The gateway mints fresh tool-call IDs for every answer, so a repeated task is a new
    # transcript: it never reuses the first run's entries. Plan for no sharing.
    assert entries(gateway) == 6
    text_only, _ = gemini_gateway(registry_data, verified_settings, [final("t")])
    async with text_only.openai() as client:
        for n in range(2):  # no tools at all: each native answer still occupies an entry
            await client.chat.completions.create(
                model="m-one", messages=[{"role": "user", "content": f"Text {n}."}], max_tokens=64
            )
    assert entries(text_only) == 2


@pytest.mark.asyncio
async def test_a_task_longer_than_the_lifetime_is_refused_mid_task_before_dispatch(
    registry_data, verified_settings
):
    import openai

    script = loop_script(3)
    gateway, clock = gemini_gateway(registry_data, verified_settings, script, ttl=600)
    async with gateway.openai() as client:
        messages = [{"role": "user", "content": "Slow task."}]
        for step in (0, 590):  # turn 1 at t, turn 2 at t+590: both stored
            clock.now += step
            reply = await client.chat.completions.create(
                model="m-one", messages=messages, tools=TOOLS, max_tokens=64
            )
            message = reply.choices[0].message
            messages.append(message.model_dump(exclude_none=True))
            for call in message.tool_calls:
                messages.append({"role": "tool", "tool_call_id": call.id, "content": "{}"})
        clock.now += 11  # turn 1's entry (written at t) has expired; turn 2's has not
        dispatched = len(gateway.upstream.bodies)
        with pytest.raises(openai.BadRequestError) as caught:
            await client.chat.completions.create(
                model="m-one", messages=messages, tools=TOOLS, max_tokens=64
            )
    assert caught.value.body["code"] == "continuation_unavailable"
    assert len(gateway.upstream.bodies) == dispatched
    assert gateway.states() == {"COMMITTED": 2}


@pytest.mark.asyncio
async def test_a_full_store_refuses_the_next_turn_of_an_active_task(
    registry_data, verified_settings
):
    import openai

    gateway, _ = gemini_gateway(registry_data, verified_settings, loop_script(2), entries=3)
    async with gateway.openai() as client:
        for n in range(2):  # two other tasks' first turns fill two of the three slots
            await client.chat.completions.create(
                model="m-one",
                messages=[{"role": "user", "content": f"Fill {n}."}],
                tools=TOOLS,
                max_tokens=64,
            )
        messages = [{"role": "user", "content": "Active task."}]
        reply = await client.chat.completions.create(
            model="m-one", messages=messages, tools=TOOLS, max_tokens=64
        )
        assert entries(gateway) == 3
        message = reply.choices[0].message
        messages.append(message.model_dump(exclude_none=True))
        for call in message.tool_calls:
            messages.append({"role": "tool", "tool_call_id": call.id, "content": "{}"})
        with pytest.raises(openai.BadRequestError) as caught:
            await client.chat.completions.create(
                model="m-one", messages=messages, tools=TOOLS, max_tokens=64
            )
    assert caught.value.body["code"] == "continuation_unavailable"
    assert gateway.states() == {"COMMITTED": 3}


def test_langchain_strict_false_schema_is_refused_by_the_contract():
    """The guide tells LangChain users to pass ``strict=True``: verify the refusal."""
    from pydantic import ValidationError

    from zerocost_gateway.domain.contracts import CompletionRequest

    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    body = {
        "model": "g-one",
        "messages": [{"role": "user", "content": "x"}],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "a", "strict": False, "schema": schema},
        },
    }
    with pytest.raises(ValidationError):
        CompletionRequest.model_validate(body)
    body["response_format"]["json_schema"]["strict"] = True
    CompletionRequest.model_validate(body)


# -- H04 rehearsal registry: the loopback gate it is meant to show, verified in-process ----
@pytest.mark.asyncio
async def test_h04_rehearsal_registry_lists_aliases_only_for_genuine_loopback(
    tmp_path, monkeypatch
):
    import httpx

    from zerocost_gateway.main import create_app

    output = tmp_path / "registry.yaml"
    result = subprocess.run(
        [sys.executable, str(EXAMPLES / "h04_rehearsal_registry.py"), str(output)],
        env={"PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    text = output.read_text()
    assert "synthetic-h04" in text and "ZC_H04_" in text
    for name in ("ZC_H04_GROQ", "ZC_H04_GEMINI", "ZC_H04_OPENROUTER"):
        monkeypatch.setenv(name, "synthetic-h04-not-a-key")
    ledger = tmp_path / "data"
    ledger.mkdir(mode=0o700)
    settings = Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        verification_source="owner_attested",
        registry_file=str(output),
        quota_database=str(ledger / "quotas.sqlite3"),
        max_output_tokens=1024,
        gateway_api_key="synthetic-h04-gateway-key",
    )
    app = create_app(settings, local_development=True)
    # Enabled limits open the ledger at startup. Its directory, not one file, must be
    # writable: the database runs in WAL mode (-wal and -shm sidecars while open), an
    # .init.lock file sits next to it and dispatch locks go in .quota-locks/.
    assert {p.name for p in ledger.iterdir()} == {"quotas.sqlite3", "quotas.sqlite3.init.lock"}
    import sqlite3

    with sqlite3.connect(f"file:{ledger / 'quotas.sqlite3'}?mode=ro", uri=True) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    headers = {"Authorization": "Bearer synthetic-h04-gateway-key"}

    async def models(client_address, extra=None):
        transport = httpx.ASGITransport(app=app, client=(client_address, 40000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as c:
            response = await c.get("/v1/models", headers={**headers, **(extra or {})})
        assert response.status_code == 200
        return sorted(m["id"] for m in response.json()["data"])

    loopback = await models("127.0.0.1")
    assert {"agent-groq", "agent-gemini", "agent-openrouter"} <= set(loopback)
    assert await models("172.17.0.1") == []  # a Docker bridge address: denied
    assert await models("127.0.0.1", {"X-Forwarded-For": "127.0.0.1"}) == []
    assert (
        subprocess.run(
            [sys.executable, str(EXAMPLES / "h04_rehearsal_registry.py"), str(output)],
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            timeout=60,
        ).returncode
        != 0
    )  # never overwrites


@pytest.mark.asyncio
async def test_a_request_limit_windowed_on_the_lifetime_keeps_the_store_from_filling(
    registry_data, verified_settings
):
    """The guide's continuation guard: REQUESTS <= entries - concurrency over window = TTL.

    The existing quota refuses the request before dispatch (429), so an active task stops
    cleanly on quota rather than on an exhausted store."""
    import openai

    for limit in registry_data["quota_limits"]:
        if limit["scope_id"] == "gemini-scope" and limit["metric"] == "REQUESTS":
            limit.update(capacity=3, window={"type": "rolling", "duration_seconds": 600})
    gateway, clock = gemini_gateway(
        registry_data, verified_settings, [final("t")], ttl=600, entries=4
    )
    async with gateway.openai() as client:
        for n in range(3):
            await client.chat.completions.create(
                model="m-one", messages=[{"role": "user", "content": f"T{n}."}], max_tokens=64
            )
        with pytest.raises(openai.RateLimitError) as caught:
            await client.chat.completions.create(
                model="m-one", messages=[{"role": "user", "content": "T3."}], max_tokens=64
            )
    assert caught.value.body["code"] == "local_quota_exhausted"
    assert entries(gateway) == 3 < gateway.service.continuations.max_entries
