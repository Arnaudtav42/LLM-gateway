"""H05.2: the owner's bounded live client, run offline against the real gateway.

The real LangChain, LangGraph and OpenAI SDK code paths of ``h05_2_client.py`` talk to
the real gateway application (in-process ASGI, no socket) whose providers are scripted
synthetic models. Synthetic data, keys and temporary ledgers only. The client's own
guard must refuse over-budget or out-of-shape requests BEFORE they reach the gateway.
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import sys
from pathlib import Path

import httpx
import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langchain_openai")

from agent_harness import gateway as gw  # noqa: E402
from agent_harness.synthetic import synthetic_registry, synthetic_settings  # noqa: E402
from agent_harness.upstream import ScriptedModel, Turn, final, tool_turn  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "tests" / "container_rehearsal"
sys.path.insert(0, str(ROOT / "examples" / "agents"))  # triage_worker, staged next to it
_spec = importlib.util.spec_from_file_location("h05_2_client", DIR / "h05_2_client.py")
client = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(client)

ALIAS = gw.ALIASES["groq"]
JSON_CAPS = ("tool_calling", "tool_history", "json_output", "json_schema_output")
SCRIPTS = {
    "A": [
        tool_turn(("lookup_record", '{"record_id":"rec-007"}')),
        tool_turn(("lookup_record", '{"record_id":"rec-012"}')),
        final("rec-007 is at delta and rec-012 is at alpha; they differ."),
    ],
    "B": [
        tool_turn(("compare_records", '{"first_id":"rec-003","second_id":"rec-004"}')),
        final("The difference is -37."),
    ],
    "C": [
        final(
            json.dumps(
                {
                    "records": [
                        {"id": "rec-007", "site": "delta", "value": 57},
                        {"id": "rec-012", "site": "alpha", "value": 40},
                    ],
                    "same_site": False,
                }
            )
        )
    ],
    "D": [
        tool_turn(("lookup_artifact", '{"artifact_id":"art-001"}')),
        final("art-001 shows repeated failed logins; review the account."),
    ],
}


def gateway(tmp_path, script):
    registry = synthetic_registry()
    gw.configure(registry, "groq", JSON_CAPS)
    settings = synthetic_settings(tmp_path).model_copy(update={"max_output_tokens": 1024})
    return gw.build(registry, settings, ScriptedModel(script), provider="groq")


def run(stage, gate, capsys, **kwargs):
    inner = httpx.ASGITransport(app=gate.app)
    code = asyncio.run(
        client.run(
            stage, key=gw.GATEWAY_KEY, alias=ALIAS, base="http://gw/v1", inner=inner, **kwargs
        )
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    return code, lines[:-1], lines[-1]


@pytest.mark.parametrize("stage", ["A", "B", "C", "D"])
def test_stage_passes_with_exact_budget(stage, tmp_path, capsys):
    gate = gateway(tmp_path, SCRIPTS[stage])
    code, records, summary = run(stage, gate, capsys)
    assert code == 0, summary
    assert summary["stage_result"] == "PASS" and summary["local_refusal"] is None
    assert summary["requests_dispatched"] == client.BUDGETS[stage] == len(records)
    assert [r["request"] for r in records] == list(range(1, len(records) + 1))
    for record in records:
        assert record["result"] == "PASS" and record["model"] == ALIAS
        assert record["usage"]["total_tokens"] > 0
    assert gate.states() == {"COMMITTED": client.BUDGETS[stage]}
    for body in gate.upstream.bodies:
        assert body.get("max_tokens", body.get("max_completion_tokens")) <= 1024
        assert not body.get("stream")
        assert "parallel_tool_calls" not in body and "tool_choice" not in body
    if stage == "C":
        (body,) = gate.upstream.bodies
        assert body["response_format"]["type"] == "json_schema" and "tools" not in body
    else:
        assert all("response_format" not in b for b in gate.upstream.bodies)


def test_output_is_sanitized(tmp_path, capsys):
    out = json.dumps(run("A", gateway(tmp_path, SCRIPTS["A"]), capsys))
    for secret in (gw.GATEWAY_KEY, "rec-00", "delta", "difference", "call_"):
        assert secret not in out


def test_extra_model_turn_is_refused_before_dispatch(tmp_path, capsys):
    # The model keeps calling tools: the fourth graph step must never reach the gateway.
    looping = [tool_turn(("lookup_record", f'{{"record_id":"rec-00{n}"}}')) for n in (1, 2, 3, 4)]
    gate = gateway(tmp_path, looping)
    code, records, summary = run("A", gate, capsys)
    assert code == 1 and summary["stage_result"] == "STOP"
    assert summary["local_refusal"] == "request budget reached"
    assert summary["requests_dispatched"] == 3 == len(gate.upstream.bodies)
    assert gate.states() == {"COMMITTED": 3}


@pytest.mark.parametrize(
    "stage, script",
    [
        ("A", [tool_turn(("lookup_record", '{"record_id":"rec-007"}')), final("Done.")]),
        ("B", [final("No tool needed; 37.")]),
        ("C", [final('{"records": [], "same_site": false}')]),
        ("D", [final("Nothing to look up.")]),
    ],
)
def test_wrong_or_short_answer_stops(stage, script, tmp_path, capsys):
    gate = gateway(tmp_path, script)
    code, _, summary = run(stage, gate, capsys)
    assert code == 1 and summary["stage_result"] == "STOP"
    assert summary["requests_dispatched"] <= client.BUDGETS[stage]


def test_upstream_error_stops_without_retry(tmp_path, capsys):
    gate = gateway(tmp_path, [Turn(fault="http_500")])
    code, records, summary = run("B", gate, capsys)
    assert code == 1 and summary["stage_result"] == "STOP"
    assert summary["requests_dispatched"] == 1 == len(records)
    assert records[0]["result"] == "STOP: error response" and records[0]["status"] >= 500
    assert "usage" not in records[0]


def test_alias_mismatch_is_refused_before_dispatch(tmp_path, capsys):
    gate = gateway(tmp_path, SCRIPTS["B"])
    transport = client.GuardedTransport(httpx.ASGITransport(app=gate.app), "B", "other", 2)
    code = asyncio.run(_run_with(transport, "B"))
    assert code is False and transport.refusal == "unexpected alias"
    assert transport.sent == 0 and gate.upstream.bodies == []


async def _run_with(transport, stage):
    async with httpx.AsyncClient(transport=transport) as http:
        try:
            await client.STAGES[stage](http, gw.GATEWAY_KEY, ALIAS, "http://gw/v1")
        except Exception:
            return False
    return True


@pytest.mark.parametrize(
    "stage, change, reason",
    [
        ("B", {"max_tokens": 2048}, "streaming or output bound"),
        ("B", {"stream": True}, "streaming or output bound"),
        ("B", {"max_completion_tokens": 512}, "streaming or output bound"),
        ("B", {"parallel_tool_calls": False}, "forbidden parameter"),
        ("B", {"tool_choice": "auto"}, "forbidden parameter"),
        (
            "B",
            {"response_format": {"type": "json_object"}},
            "JSON output is only allowed in stage C",
        ),
        ("C", {"response_format": {"type": "json_object"}}, "stage C needs a strict json_schema"),
        ("C", {"tools": [{"type": "function"}]}, "stage C must send no tools and no tool history"),
    ],
)
def test_request_shape_guard(stage, change, reason):
    guard = client.GuardedTransport(None, stage, ALIAS, 3)
    strict = {"type": "json_schema", "json_schema": {"name": "x", "strict": True, "schema": {}}}
    body = {"model": ALIAS, "max_tokens": 1024, "messages": [{"role": "user", "content": "x"}]}
    if stage == "C":
        body["response_format"] = strict
    assert guard.check(body) is None
    assert guard.check({**body, **change}) == reason


def test_cli_rejects_unknown_stage():
    with pytest.raises(SystemExit):
        client.main(["E"])


def test_transport_failure_is_counted_and_recorded(capsys):
    async def broken(request):
        raise httpx.ConnectError("synthetic")

    code = asyncio.run(
        client.run(
            "C",
            key="synthetic",
            alias=ALIAS,
            base="http://gw/v1",
            inner=httpx.MockTransport(broken),
        )
    )
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 1
    assert lines[0]["result"] == "STOP: transport error" and lines[0]["request"] == 1
    assert lines[-1]["stage_result"] == "STOP" and lines[-1]["requests_dispatched"] == 1


# -- owner checkpoint between stages (real ledger, real inventory script) -------------------
def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


checkpoint = _load("h05_2_checkpoint", DIR / "h05_2_checkpoint.py")
inventory = _load("ledger_inventory", ROOT / "scripts" / "ledger_inventory.py")


def recent(gate, tmp_path, name):
    """What the owner's ``ledger recent --count 50`` prints, from a read-only snapshot."""
    source = Path(gate.settings.quota_database)
    if not source.exists():
        return []
    snap = tmp_path / f"{name}.sqlite3"
    with contextlib.redirect_stdout(io.StringIO()):  # its receipt is not part of the test
        inventory.snapshot(str(source), str(snap))
    return inventory.recent(str(snap), 50)


def stage_output(stage, gate, capsys):
    """The client's raw stdout for one stage, as the owner's ``tee`` captures it."""
    asyncio.run(
        client.run(
            stage,
            key=gw.GATEWAY_KEY,
            alias=ALIAS,
            base="http://gw/v1",
            inner=httpx.ASGITransport(app=gate.app),
        )
    )
    return capsys.readouterr().out.splitlines()


def test_checkpoint_passes_on_the_real_ledger_stage_after_stage(tmp_path, capsys):
    # One gateway and one ledger, two consecutive stages, as on the day.
    gate = gateway(tmp_path, SCRIPTS["A"])
    before = recent(gate, tmp_path, "a0")
    lines = stage_output("A", gate, capsys)
    after = recent(gate, tmp_path, "a1")
    assert checkpoint.check(lines, before, after) == ([], 3)
    gate.upstream.turns = SCRIPTS["D"]  # the next stage's synthetic answers
    lines = stage_output("D", gate, capsys)
    later = recent(gate, tmp_path, "d1")
    assert checkpoint.check(lines, after, later) == ([], 2)


def test_checkpoint_stops_on_mismatch(tmp_path, capsys):
    gate = gateway(tmp_path, SCRIPTS["B"])
    lines = stage_output("B", gate, capsys)
    after = recent(gate, tmp_path, "b1")
    assert checkpoint.check(lines, [], after) == ([], 2)
    # The client claims fewer requests than the ledger holds.
    fewer = [line.replace('"requests_dispatched": 2', '"requests_dispatched": 1') for line in lines]
    assert "client counted 1" in " ".join(checkpoint.check(fewer, [], after)[0])
    # Usage that does not match what the ledger consumed.
    wrong = [line.replace('"total_tokens": ', '"total_tokens": 1') for line in lines]
    assert any("consumed" in p for p in checkpoint.check(wrong, [], after)[0])
    # A reservation that did not end COMMITTED.
    unknown = [dict(after[0], state="UNKNOWN"), after[1]]
    assert any("UNKNOWN" in p for p in checkpoint.check(lines, [], unknown)[0])
    # A client stage that stopped.
    stopped = [line.replace('"stage_result": "PASS"', '"stage_result": "STOP"') for line in lines]
    assert "client stage_result is not PASS" in checkpoint.check(stopped, [], after)[0]
    # Rows already present before the stage are not counted again.
    assert checkpoint.check(lines, after, after)[1] == 0


def test_checkpoint_cli(tmp_path, capsys):
    gate = gateway(tmp_path, SCRIPTS["C"])
    lines = stage_output("C", gate, capsys)
    (tmp_path / "c.jsonl").write_text("\n".join(lines) + "\n")
    (tmp_path / "before.json").write_text("[]")
    (tmp_path / "after.json").write_text(json.dumps(recent(gate, tmp_path, "c1")))
    paths = [str(tmp_path / n) for n in ("c.jsonl", "before.json", "after.json")]
    assert checkpoint.main(paths) == 0
    assert capsys.readouterr().out.strip() == "CHECKPOINT: PASS (1 new reservation(s))"
