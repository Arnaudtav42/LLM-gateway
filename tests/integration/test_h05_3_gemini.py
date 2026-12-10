"""H05.3: Gemini readiness, offline (synthetic registry, synthetic providers, temporary ledgers).

* ``scripts/h05_registry.py`` derives single-provider registries from a synthetic registry
  shaped like the owner's H05.0 Stage D registry, and refuses anything that would move a
  pin, another provider's definitions or the Gemini continuation guard.
* The owner's two-request canary (``canary_first.py agent-gemini --pause-before-request-2``)
  runs against the real gateway loaded with the derived Gemini registry: native function
  calling with thought signatures, ledger checkpoint while it pauses, 2 COMMITTED.
* Gemini activity and tomorrow's Groq migration, on the real quota repository with a
  controlled clock: Gemini's new definitions are accepted while Groq rows are active;
  afterwards every Groq registry must be derived from the Gemini registry (a stale source is
  refused), and the Groq rows are still pruned on time with Gemini rows present.
"""

import asyncio
import contextlib
import importlib.util
import io
import json
import sqlite3
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import openai
import pytest
import yaml
from agent_harness import gateway as gw
from agent_harness.synthetic import synthetic_settings
from agent_harness.upstream import ScriptedModel, final, tool_turn

from zerocost_gateway.config.registry import GatewayConfig
from zerocost_gateway.domain.contracts import TokenUsage
from zerocost_gateway.domain.errors import QuotaConfigurationError
from zerocost_gateway.main import create_app
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.security.credentials import resolve_secret

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "h05_stage_d_synthetic.yaml"
REHEARSAL = ROOT / "tests" / "container_rehearsal"
sys.path.insert(0, str(REHEARSAL.parent))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = _load("h05_registry", ROOT / "scripts" / "h05_registry.py")
canary = _load("canary_first", REHEARSAL / "canary_first.py")
checkpoint = _load("h05_2_checkpoint", REHEARSAL / "h05_2_checkpoint.py")
inventory = _load("ledger_inventory", ROOT / "scripts" / "ledger_inventory.py")

NOW = datetime.now(timezone.utc).replace(microsecond=0)
V_GEMINI = NOW - timedelta(minutes=2)
V_GROQ = NOW - timedelta(minutes=1)


def stage_d():
    return yaml.safe_load(FIXTURE.read_text())


def gemini_registry(**kwargs):
    kwargs = {"requests": 240, "tokens": 500000, **kwargs}
    return tool.derive(stage_d(), "gemini", V_GEMINI, "synthetic-reference", **kwargs)[0]


def limits_of(config):
    return GatewayConfig.model_validate(config).quota_limits


# -- registry derivation ------------------------------------------------------------------------
def test_gemini_registry_is_gemini_only_and_keeps_everything_else():
    old = stage_d()
    new, facts = tool.derive(
        old, "gemini", V_GEMINI, "synthetic-reference", requests=240, tokens=500000
    )
    GatewayConfig.model_validate(new)
    enabled = [t for t in new["targets"] if t["enabled"]]
    assert [(t["provider_id"], t["public_model_alias"]) for t in enabled] == [
        ("gemini", "agent-gemini")
    ]
    assert not any(v["enabled"] for v in new["virtual_models"])
    assert new["policies"]["paid_fallback_enabled"] is False
    model = next(m for m in new["models"] if m["provider_id"] == "gemini")
    assert model["gemini_signature_policy"] == "required"
    assert model["gateway_capabilities"] == {
        "text_generation": True,
        "tool_calling": True,
        "tool_history": True,
    }
    assert model["maximum_output_tokens"] == 1024 and model["supported_parameters"] == [
        "max_tokens"
    ]
    assert facts["dated_limits_renewed"] == 3
    assert facts["local_capacities_changed"] == [("REQUESTS", 20, 240), ("TOKENS", 20000, 500000)]
    for before, after in zip(old["quota_limits"], new["quota_limits"]):
        if not before["id"].startswith("owner-gemini"):
            assert before == after  # Groq and OpenRouter enforcement fields untouched
    assert old["quota_scopes"] == new["quota_scopes"]


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"requests": 300}, "between 1 and 240"),  # the continuation guard
        ({"tokens": 500001}, "between 1 and 500000"),
        ({"json_output": True}, "Groq only"),
    ],
)
def test_gemini_derivation_refuses_unsafe_values(kwargs, message):
    with pytest.raises(tool.Stop, match=message):
        tool.derive(stage_d(), "gemini", V_GEMINI, "synthetic-reference", **kwargs)


def test_derivation_refuses_bad_times_and_identities():
    with pytest.raises(tool.Stop, match="at least 12 characters"):
        tool.derive(stage_d(), "gemini", V_GEMINI, "short")
    with pytest.raises(tool.Stop, match="past UTC"):
        tool.derive(stage_d(), "gemini", NOW + timedelta(minutes=5), "synthetic-reference")
    with pytest.raises(tool.Stop, match="later than the current evidence"):
        tool.derive(
            stage_d(),
            "groq",
            datetime(2026, 12, 10, 15, 0, tzinfo=timezone.utc),
            "synthetic-reference",
        )
    other = stage_d()
    next(m for m in other["models"] if m["provider_id"] == "gemini")["external_model_id"] = "x"
    with pytest.raises(tool.Stop, match="does not use gemini-3.5-flash-lite"):
        tool.derive(other, "gemini", V_GEMINI, "synthetic-reference")
    # The equality guard itself: any change outside the allowed fields is refused.
    old = stage_d()
    new, _ = tool.derive(old, "gemini", V_GEMINI, "synthetic-reference")
    target = next(t for t in new["targets"] if t["provider_id"] == "gemini")
    tampered = json.loads(json.dumps(new))
    next(lim for lim in tampered["quota_limits"] if lim["id"] == "owner-groq-tpm")["capacity"] = 1
    with pytest.raises(tool.Stop, match="a limit changed"):
        tool._check_unchanged(old, tampered, target, set(target["quota_scope_ids"]), "x")
    tampered = json.loads(json.dumps(new))
    tampered["targets"][0]["credential_id"] = "other"
    with pytest.raises(tool.Stop, match="target identity"):
        tool._check_unchanged(old, tampered, target, set(target["quota_scope_ids"]), "x")


def test_groq_registry_derived_from_the_gemini_registry_keeps_gemini_definitions():
    gemini = gemini_registry()
    groq, facts = tool.derive(
        gemini, "groq", V_GROQ, "synthetic-reference", requests=400, tokens=150000
    )
    assert facts["local_capacities_changed"] == [("REQUESTS", 20, 400), ("TOKENS", 20000, 150000)]
    for before, after in zip(gemini["quota_limits"], groq["quota_limits"]):
        if not before["id"].startswith("owner-groq"):
            assert before == after
    assert [t["public_model_alias"] for t in groq["targets"] if t["enabled"]] == ["agent-groq"]


def test_show_is_sanitized_and_reports_retention_and_sharing():
    config = stage_d()
    text = "\n".join(tool.show(config))
    assert "retention R seconds: 86400" in text and "non-rolling windows: 0" in text
    assert "providers sharing a quota scope: none" in text
    for secret_ish in ("owner-groq-target", "owner-gemini-key", "ZC_GEMINI_KEY", "owner-gemini"):
        assert secret_ish not in text
    gemini = next(t for t in config["targets"] if t["provider_id"] == "gemini")
    groq = next(t for t in config["targets"] if t["provider_id"] == "groq")
    gemini["quota_scope_ids"].append(groq["quota_scope_ids"][0])
    assert "('gemini', 'groq')" in "\n".join(tool.show(config))


# Fake keys only: the shapes of real keys, with characters that are not any real key.
FAKE_STANDARD = "AIza" + "x" * 31 + "Ab12"  # 39 characters
FAKE_AUTHORIZATION = "AQ." + "Fake_key-" * 5 + "Z" + "Ab12"  # 53 characters, one dot


def test_binding_compares_without_revealing():
    good = tool.binding(stage_d(), "gemini", {"ZC_GEMINI_KEY": FAKE_STANDARD}, "Ab12")
    assert good == {
        "variable": "ZC_GEMINI_KEY",
        "set": True,
        "key_format": "standard",
        "provider_key_shape": True,
        "matches_console_suffix": True,
        "note": "format is a heuristic, not proof of provider authentication",
    }
    assert not tool.binding(stage_d(), "gemini", {"ZC_GEMINI_KEY": FAKE_STANDARD}, "Zz99")[
        "matches_console_suffix"
    ]
    assert tool.binding(stage_d(), "gemini", {}, "Ab12")["set"] is False
    assert FAKE_STANDARD not in json.dumps(good)


def test_binding_recognizes_gemini_authorization_keys():
    # H05.3 G2 on the owner's environment: a 53-character key with exactly one dot was
    # reported as not having the provider key shape (AIza-only check).
    assert len(FAKE_AUTHORIZATION) == 53 and FAKE_AUTHORIZATION.count(".") == 1
    result = tool.binding(stage_d(), "gemini", {"ZC_GEMINI_KEY": FAKE_AUTHORIZATION}, "Ab12")
    assert result["key_format"] == "authorization"
    assert result["provider_key_shape"] and result["matches_console_suffix"] and result["set"]
    text = json.dumps(result)
    assert FAKE_AUTHORIZATION not in text and FAKE_AUTHORIZATION[3:20] not in text
    wrong = tool.binding(stage_d(), "gemini", {"ZC_GEMINI_KEY": FAKE_AUTHORIZATION}, "Ab13")
    assert wrong["provider_key_shape"] and not wrong["matches_console_suffix"]


@pytest.mark.parametrize(
    "key",
    [
        "AQ.short",  # too short to be a key
        "AQ." + "a" * 30 + "." + "b" * 10,  # a second dot
        "AQ." + "a" * 20 + " " + "b" * 20,  # whitespace
        "AQ." + "a" * 20 + "+/=",  # not URL-safe
        "aq." + "a" * 40,  # wrong case
        "AIza" + "x" * 34,  # standard key, one character short
        "AIza" + "x" * 36,  # standard key, one character long
        "sk-" + "x" * 40,  # another provider's shape
    ],
)
def test_binding_does_not_recognize_other_shapes(key):
    result = tool.binding(stage_d(), "gemini", {"ZC_GEMINI_KEY": key}, key[-4:])
    assert result["key_format"] == "unrecognized" and result["provider_key_shape"] is False
    assert result["matches_console_suffix"] is True  # the suffix check stays independent


def test_binding_cli_exit_code(monkeypatch, tmp_path, capsys):
    registry = tmp_path / "registry.yaml"
    registry.write_text(FIXTURE.read_text())
    monkeypatch.setattr(tool.getpass, "getpass", lambda prompt: "Ab12")
    for key, expected in ((FAKE_AUTHORIZATION, 0), (FAKE_STANDARD, 0), ("AQ.short-Ab12", 1)):
        monkeypatch.setenv("ZC_GEMINI_KEY", key)
        assert tool.main(["binding", str(registry), "--provider", "gemini"]) == expected
        assert key not in capsys.readouterr().out


# -- the two-request Gemini canary against the real gateway -------------------------------------
class SyncASGI(httpx.BaseTransport):
    """Lets the synchronous canary client talk to the in-process ASGI gateway (no socket)."""

    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)  # client address 127.0.0.1 (loopback)
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()

    def handle_request(self, request):
        async def forward():
            copy = httpx.Request(
                request.method, request.url, headers=request.headers, content=request.read()
            )
            response = await self.inner.handle_async_request(copy)
            return response.status_code, response.headers, await response.aread()

        status, headers, body = asyncio.run_coroutine_threadsafe(forward(), self.loop).result(60)
        return httpx.Response(status, headers=headers, content=body)

    def close(self):
        self.loop.call_soon_threadsafe(self.loop.stop)


def recent(path, tmp_path, name):
    if not Path(path).exists():
        return []
    with contextlib.redirect_stdout(io.StringIO()):
        inventory.snapshot(str(path), str(tmp_path / f"{name}.sqlite3"))
    return inventory.recent(str(tmp_path / f"{name}.sqlite3"), 50)


def gemini_gateway(tmp_path, turns, upstream=None):
    settings = synthetic_settings(tmp_path).model_copy(
        update={
            "verification_source": "owner_attested",
            "max_output_tokens": 1024,
            "gemini_continuation_ttl_seconds": 1800,
            "gemini_continuation_max_entries": 256,
        }
    )
    upstream = upstream or ScriptedModel(turns, wire="gemini")
    gate = gw.build(gemini_registry(), settings, upstream, provider=None)
    # As local_server builds it: owner-attested evidence is honoured for loopback requests only.
    gate.app = gw.RecordingASGI(create_app(settings, gate.service, local_development=True))
    return gate


CANARY_TURNS = [
    tool_turn(("lookup_record", '{"record_id":"rec-007"}')),
    final("Record rec-007 is at site delta."),
]


def test_gemini_canary_with_ledger_checkpoint_on_the_real_gateway(tmp_path, capsys):
    gate = gemini_gateway(tmp_path, CANARY_TURNS)
    database = gate.settings.quota_database
    seen = {}

    class OwnerAtThePause(io.StringIO):
        """The owner's second terminal: ledger snapshot and checkpoint, then CONTINUE."""

        def readline(self, *args):
            so_far = capsys.readouterr().out.splitlines()
            seen["lines"] = so_far
            seen["after_1"] = recent(database, tmp_path, "after1")
            seen["checkpoint_1"] = checkpoint.check(so_far, [], seen["after_1"])
            return "CONTINUE\n"

    transport = SyncASGI(gate.app)
    client = openai.OpenAI(
        api_key=gw.GATEWAY_KEY,
        base_url="http://127.0.0.1:8000/v1",
        max_retries=0,
        http_client=httpx.Client(transport=transport),
    )
    try:
        code = canary.main(
            ["agent-gemini", canary.PAUSE_FLAG], client=client, stdin=OwnerAtThePause()
        )
    finally:
        transport.close()
    out = seen["lines"] + capsys.readouterr().out.splitlines()
    records = [json.loads(line) for line in out]
    assert code == 0, records
    assert [r["result"] for r in records] == ["PASS", "PASS"]
    assert records[0]["finish_reason"] == "tool_calls" and records[1]["finish_reason"] == "stop"
    assert {r["model"] for r in records} == {"agent-gemini"}
    assert seen["checkpoint_1"] == ([], 1)  # one COMMITTED reservation while paused
    final_rows = recent(database, tmp_path, "after2")
    assert checkpoint.check(out, [], final_rows) == ([], 2)
    assert gate.states() == {"COMMITTED": 2}
    # The second request carried the stored thought signature back to the provider.
    second = gate.upstream.bodies[1]
    parts = [p for c in second["contents"] for p in c.get("parts", [])]
    assert any(p.get("thoughtSignature") == "synthetic-signature-1" for p in parts)
    # Every reservation is on Gemini limits only.
    gemini_ids = {
        lim.id for lim in limits_of(gemini_registry()) if lim.id.startswith("owner-gemini")
    }
    with contextlib.closing(sqlite3.connect(database)) as db:
        used = {row[0] for row in db.execute("SELECT DISTINCT limit_id FROM entries")}
    assert used and used <= gemini_ids


def test_gemini_canary_stops_without_signature(tmp_path, capsys):
    turn = tool_turn(("lookup_record", '{"record_id":"rec-007"}'))
    unsigned = type(turn)(
        raw_message={
            "parts": [{"functionCall": {"name": "lookup_record", "args": {"record_id": "rec-007"}}}]
        }
    )
    gate = gemini_gateway(tmp_path, [unsigned, final("unused")])
    transport = SyncASGI(gate.app)
    client = openai.OpenAI(
        api_key=gw.GATEWAY_KEY,
        base_url="http://127.0.0.1:8000/v1",
        max_retries=0,
        http_client=httpx.Client(transport=transport),
    )
    try:
        code = canary.main(["agent-gemini", canary.PAUSE_FLAG], client=client, stdin=io.StringIO())
    finally:
        transport.close()
    records = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert code == 1 and records[0]["result"].startswith("STOP")
    assert len(gate.upstream.bodies) == 1  # request 2 is never sent
    # Fails closed: the provider answered, so the reservation stays UNKNOWN (charged).
    assert (records[0]["status"], records[0]["error_code"]) == (502, "provider_response")
    assert gate.states() == {"UNKNOWN": 1}


# -- Gemini activity and tomorrow's Groq migration (real repository, controlled clock) ----------
class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def seed(repo, config, prefix, count):
    limits = [lim for lim in limits_of(config) if lim.id.startswith(prefix) and lim.enabled]
    for n in range(count):
        demand = {lim.id: 1 if lim.metric == "REQUESTS" else 900 for lim in limits}
        rid = repo.reserve(limits, demand, f"{prefix}-{n}-{repo.clock().timestamp()}")
        rid = rid[0] if isinstance(rid, tuple) else rid
        with repo.execution_lock(rid):
            repo.dispatch(rid)
            repo.finish(rid, limits, TokenUsage(200, 80, 280))


def rows_by_provider(path):
    with contextlib.closing(sqlite3.connect(path)) as db:
        rows = db.execute(
            "SELECT r.id, MIN(e.limit_id) FROM reservations r "
            "JOIN entries e ON e.reservation_id=r.id GROUP BY r.id"
        ).fetchall()
    result = {}
    for _, limit in rows:
        provider = limit.split("-")[1]
        result[provider] = result.get(provider, 0) + 1
    return result


def test_gemini_activity_does_not_delay_the_groq_migration(tmp_path):
    path = str(tmp_path / "quotas.sqlite3")
    clock = Clock(NOW - timedelta(hours=1, minutes=30))  # the H05.1 canary, today
    repo = QuotaRepository(path, clock=clock)
    old = stage_d()
    repo.cleanup(limits_of(old))
    seed(repo, old, "owner-groq", 2)

    # Today, Groq rows active: the Gemini registry's new definitions are accepted.
    gemini = gemini_registry()
    clock.now = NOW
    repo.cleanup(limits_of(gemini))
    assert rows_by_provider(path) == {"groq": 2}
    clock.now = NOW + timedelta(hours=1)  # the Gemini canary
    seed(repo, gemini, "owner-gemini", 2)

    # Tomorrow, 25.5 h after the Groq rows and 23.5 h after the Gemini rows. The Gemini
    # evidence (V_GEMINI + 24 h) has expired; the Gemini limits are still in use.
    clock.now = NOW + timedelta(hours=24, minutes=30)
    stale_r1 = tool.derive(old, "groq", V_GROQ, "synthetic-reference")[
        0
    ]  # from the Stage D registry
    with pytest.raises(QuotaConfigurationError) as refused:
        repo.cleanup(limits_of(stale_r1))
    assert refused.value.args[0].startswith(("active_limit_modified", "limit_evidence_regressed"))
    assert rows_by_provider(path) == {"groq": 2, "gemini": 2}  # nothing pruned, nothing lost

    r1 = tool.derive(gemini, "groq", V_GROQ, "synthetic-reference")[0]  # from the registry in use
    repo.cleanup(limits_of(r1))
    assert rows_by_provider(path) == {"gemini": 2}  # Groq pruned on time; Gemini kept
    base = tool.derive(gemini, "groq", V_GROQ, "synthetic-reference", requests=400, tokens=150000)[
        0
    ]
    repo.cleanup(limits_of(base))  # the raised Groq capacities are accepted
    assert rows_by_provider(path) == {"gemini": 2}

    # Two days later the Gemini rows age out as well.
    clock.now = NOW + timedelta(hours=25, minutes=30)
    repo.cleanup(limits_of(base))
    assert rows_by_provider(path) == {}


# -- authorization keys at runtime (H05.3 correction; fake keys only) ---------------------------
class RecordingUpstream(ScriptedModel):
    """The scripted Gemini model, also recording each outgoing URL and header set."""

    def __init__(self, turns, status=None):
        super().__init__(turns, wire="gemini")
        self.sent, self.status = [], status

    async def __call__(self, request):
        self.sent.append((str(request.url), dict(request.headers)))
        if self.status:
            return httpx.Response(self.status, json={"error": {"message": "synthetic refusal"}})
        return await super().__call__(request)


def with_key(gate, key):
    """The real resolver, reading the fake key from a synthetic environment."""
    gate.service.resolver = lambda reference: resolve_secret(reference, {"ZC_GEMINI_KEY": key})
    return gate


async def two_turns(gate):
    replies = []
    transport = httpx.ASGITransport(app=gate.app)  # loopback client and server
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http:
        async with openai.AsyncOpenAI(
            api_key=gw.GATEWAY_KEY,
            base_url="http://127.0.0.1:8000/v1",
            http_client=http,
            max_retries=0,
        ) as client:
            tools = [
                {
                    "type": "function",
                    "function": canary.Toolbox(["lookup_record"]).definitions()[0]["function"],
                }
            ]
            messages = [{"role": "user", "content": "Look up rec-007."}]
            first = await client.chat.completions.with_raw_response.create(
                model="agent-gemini", messages=messages, tools=tools, max_tokens=1024
            )
            replies.append(first.http_response.text)
            reply = first.parse()
            messages.append(reply.choices[0].message.model_dump(exclude_none=True))
            call = reply.choices[0].message.tool_calls[0]
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": '{"site":"delta"}'}
            )
            second = await client.chat.completions.with_raw_response.create(
                model="agent-gemini", messages=messages, tools=tools, max_tokens=1024
            )
            replies.append(second.http_response.text)
    return replies


@pytest.mark.parametrize("key", [FAKE_AUTHORIZATION, FAKE_STANDARD])
def test_native_adapter_sends_any_key_format_unchanged_in_x_goog_api_key(key, tmp_path, caplog):
    upstream = RecordingUpstream(CANARY_TURNS)
    gate = with_key(gemini_gateway(tmp_path, None, upstream), "  " + key + "\n")
    replies = asyncio.run(two_turns(gate))
    assert len(upstream.sent) == 2 and gate.states() == {"COMMITTED": 2}
    for url, headers in upstream.sent:
        assert url == (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            "gemini-3.5-flash-lite:generateContent"
        )
        assert headers["x-goog-api-key"] == key  # unchanged: dot kept, only outer whitespace cut
        assert "authorization" not in {name.lower() for name in headers}
        assert key not in url and "key=" not in url
    leaked = "\n".join(replies) + caplog.text
    assert key not in leaked and key[3:20] not in leaked


def test_rejected_authorization_key_is_reported_without_the_key(tmp_path, caplog):
    upstream = RecordingUpstream(CANARY_TURNS, status=401)
    gate = with_key(gemini_gateway(tmp_path, None, upstream), FAKE_AUTHORIZATION)
    with pytest.raises(openai.APIStatusError) as error:
        asyncio.run(two_turns(gate))
    assert len(upstream.sent) == 1  # no retry, no fallback
    text = json.dumps(error.value.body) + caplog.text
    assert FAKE_AUTHORIZATION not in text and FAKE_AUTHORIZATION[3:20] not in text


def test_resolver_accepts_authorization_keys_unchanged():
    assert (
        resolve_secret("ZC_GEMINI_KEY", {"ZC_GEMINI_KEY": FAKE_AUTHORIZATION}) == FAKE_AUTHORIZATION
    )
    assert resolve_secret("ZC_GEMINI_KEY", {"ZC_GEMINI_KEY": f" {FAKE_AUTHORIZATION}\n"}) == (
        FAKE_AUTHORIZATION
    )
