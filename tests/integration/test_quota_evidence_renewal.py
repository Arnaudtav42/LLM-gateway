"""M06.2: renewable quota evidence, separate from the pinned enforcement identity.

Before M06.2 (schema v3), a used limit's pin hashed every QuotaLimit field, including
``verified_at``, ``expires_at`` and ``source_reference``. Renewing expired evidence
therefore failed with ``active_limit_modified`` and blocked the limit for good. Schema
v4 pins the enforcement identity and the evidence separately. Evidence may only move
forward, expiry is still enforced before dispatch, and nothing resets accounting.

Synthetic databases and synthetic clocks only. No owner database is touched.
"""

import hashlib
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic import ValidationError

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest, TokenUsage
from zerocost_gateway.domain.errors import (
    LocalQuotaExhausted,
    QuotaConfigurationError,
    QuotaPersistenceError,
    ZeroCostPolicyError,
)
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.quotas import repository as repository_module
from zerocost_gateway.quotas.manager import QuotaManager
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import (
    PIN_FORMAT_ENFORCEMENT,
    PIN_FORMAT_LEGACY,
    QuotaRepository,
    enforcement_signature,
    legacy_policy_signature,
)

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
SCOPE = "renew-scope"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def limits(verified=T0 - timedelta(hours=1), hours=24, reference="synthetic-console-ref-1", **c):
    """Owner-verified (operator) request and token limits with dated evidence."""
    common = {
        "scope_id": SCOPE,
        "window": {"type": "rolling", "duration_seconds": 7 * 86400},
        "accounting_basis": "actual",
        "source": "operator",
        "source_reference": reference,
        "verified_at": verified.isoformat(),
        "expires_at": (verified + timedelta(hours=hours)).isoformat(),
        "enabled": True,
    }
    requests = {**common, "id": "renew-requests", "metric": "REQUESTS", "capacity": 3}
    tokens = {
        **common,
        "id": "renew-tokens",
        "metric": "TOKENS",
        "capacity": 10_000,
        "allow_estimates": True,
    }
    requests.update(c.pop("requests", {}))
    tokens.update(c.pop("tokens", {}))
    assert not c
    return tuple(QuotaLimit.model_validate(item) for item in (requests, tokens))


def renewed(clock, **kwargs):
    """Fresh owner verification at the current (synthetic) time."""
    return limits(verified=clock.now - timedelta(minutes=1), reference="synthetic-ref-2", **kwargs)


def manager(path, clock, configured):
    return QuotaManager(QuotaRepository(path, clock=clock), configured)


class Request:
    """The estimator only needs messages, tools and the output budget."""

    def __init__(self):
        self.messages, self.tools, self.max_tokens = [], None, 50
        self.response_format = None

    def model_dump_json(self, **_):
        return '{"messages":[]}'


def demand(configured):
    return {"renew-requests": 1, "renew-tokens": 100}


def use(path, clock, configured, state="COMMITTED", retry_after=None):
    """Reserve, dispatch and finish one request on the configured limits."""
    mgr = manager(path, clock, configured)
    active = mgr.policies((SCOPE,), True)
    repo = mgr.repository
    rid = repo.reserve(active, demand(active), uuid.uuid4().hex)
    repo.dispatch(rid)
    if state == "COMMITTED":
        repo.finish(rid, active, TokenUsage(10, 20, 30), retry_after=retry_after)
    else:
        repo.finish(rid, active, None, unknown=True, inflight=True, retry_after=retry_after)
    return rid


def snapshot(path):
    """Every accounting row that renewal or migration must preserve."""
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        return {
            table: sorted(db.execute(f"SELECT * FROM {table}").fetchall())
            for table in (
                "reservations",
                "entries",
                "cooldowns",
                "target_cooldowns",
                "scope_revisions",
                "target_revisions",
                "definitions",
            )
        }


def availability(path, clock, configured):
    mgr = manager(path, clock, configured)
    active = mgr.policies((SCOPE,), True)
    return {item["limit_id"]: item for item in mgr.repository.availability(active, demand(active))}


def test_expired_evidence_denies_and_fresh_renewal_keeps_consumption(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    original = limits()
    use(path, clock, original)
    use(path, clock, original, state="UNKNOWN")
    before = availability(path, clock, original)
    assert before["renew-requests"]["used"] == 1 and before["renew-requests"]["unknown"] == 1

    clock.now = T0 + timedelta(days=2)  # evidence expired (24 h)
    with pytest.raises(QuotaConfigurationError) as exc:
        manager(path, clock, original).policies((SCOPE,), True)
    assert exc.value.reason == "limit_evidence_not_current"

    fresh = renewed(clock)
    rows = snapshot(path)
    after = availability(path, clock, fresh)  # restores eligibility
    for limit_id in ("renew-requests", "renew-tokens"):
        for key in ("used", "reserved", "unknown", "remaining"):
            assert after[limit_id][key] == before[limit_id][key]
    assert snapshot(path) == rows  # nothing accounted was rewritten
    use(path, clock, fresh)
    assert availability(path, clock, fresh)["renew-requests"]["remaining"] == 0


def test_repeated_renewals_never_replenish_quota(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    for _ in range(3):
        use(path, clock, limits())
    for step in range(1, 4):
        clock.now = T0 + timedelta(hours=step)
        fresh = renewed(clock)
        mgr = manager(path, clock, fresh)
        active = mgr.policies((SCOPE,), True)
        with pytest.raises(LocalQuotaExhausted):
            mgr.repository.reserve(active, demand(active), f"again-{step}")
        assert availability(path, clock, fresh)["renew-requests"]["used"] == 3


def test_renewal_and_restart_preserve_unknown_and_cooldowns(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    original = limits()
    use(path, clock, original, state="UNKNOWN", retry_after=3600)
    rows = snapshot(path)
    assert rows["cooldowns"] and rows["reservations"][0][2] == "UNKNOWN"
    clock.now = T0 + timedelta(minutes=30)
    fresh = renewed(clock)
    mgr = manager(path, clock, fresh)
    mgr.repository.cleanup(fresh)
    with pytest.raises(LocalQuotaExhausted):
        mgr.repository.check_cooldowns((SCOPE,))
    # Restart: a new repository and the startup sequence on the same file.
    restarted = QuotaRepository(path, clock=clock)
    restarted.recover()
    restarted.cleanup(fresh)
    assert snapshot(path) == rows
    assert availability(path, clock, fresh)["renew-tokens"]["unknown"] == 100


CHANGES = [
    ("capacity", {"requests": {"capacity": 30}}, "active_limit_modified"),
    (
        "window",
        {"requests": {"window": {"type": "rolling", "duration_seconds": 3600}}},
        "active_limit_modified",
    ),
    ("basis", {"tokens": {"accounting_basis": "estimated"}}, "active_limit_modified"),
    ("metric", {"tokens": {"metric": "INPUT_TOKENS"}}, "active_limit_modified"),
    ("scope", {"requests": {"scope_id": "other-scope"}}, "active_limit_modified"),
    ("source-kind", {"requests": {"source": "provider_verified"}}, "active_limit_modified"),
    ("estimates", {"tokens": {"allow_estimates": False}}, "active_limit_modified"),
]


@pytest.mark.parametrize("change, reason", [c[1:] for c in CHANGES], ids=[c[0] for c in CHANGES])
def test_enforcement_identity_stays_frozen_even_with_fresh_evidence(tmp_path, change, reason):
    path, clock = tmp_path / "q.sqlite3", Clock()
    use(path, clock, limits())
    rows = snapshot(path)
    clock.now = T0 + timedelta(hours=2)
    configured = renewed(clock, **change)
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(configured)
    assert exc.value.reason == reason
    assert snapshot(path) == rows


def test_removing_dates_cannot_drop_expiry_enforcement(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    use(path, clock, limits())
    undated = tuple(
        QuotaLimit.model_validate(
            {
                **item.model_dump(mode="json"),
                "source": "local",
                "source_reference": None,
                "verified_at": None,
                "expires_at": None,
            }
        )
        for item in limits()
    )
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(undated)
    assert exc.value.reason == "active_limit_modified"


def test_adding_a_limit_to_a_used_scope_stays_frozen(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    use(path, clock, limits())
    extra = QuotaLimit.model_validate(
        {**renewed(clock)[0].model_dump(mode="json"), "id": "renew-extra"}
    )
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup((*renewed(clock), extra))
    assert exc.value.reason == "active_scope_modified"


BAD_EVIDENCE = [
    # Older evidence than the pinned one: a stale or replayed record.
    ("regressed", lambda c: limits(verified=T0 - timedelta(hours=2)), "limit_evidence_regressed"),
    # Same verification time, longer validity: an extension without re-verification.
    ("extended", lambda c: limits(hours=48), "limit_evidence_not_reverified"),
    (
        "new-reference-same-time",
        lambda c: limits(reference="synthetic-other-reference"),
        "limit_evidence_not_reverified",
    ),
]


@pytest.mark.parametrize(
    "configured, reason", [b[1:] for b in BAD_EVIDENCE], ids=[b[0] for b in BAD_EVIDENCE]
)
def test_evidence_without_fresh_verification_is_refused(tmp_path, configured, reason):
    path, clock = tmp_path / "q.sqlite3", Clock()
    use(path, clock, limits())
    rows = snapshot(path)
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(configured(clock))
    assert exc.value.reason == reason and exc.value.subject in {"renew-requests", "renew-tokens"}
    with pytest.raises(QuotaConfigurationError):
        availability(path, clock, configured(clock))  # read path refuses too
    assert snapshot(path) == rows


def test_stale_process_cannot_keep_using_older_evidence_after_renewal(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    original = limits()
    use(path, clock, original)
    clock.now = T0 + timedelta(hours=3)
    use(path, clock, renewed(clock))
    with pytest.raises(QuotaConfigurationError) as exc:
        use(path, clock, original)  # still valid by date, but older than the pin
    assert exc.value.reason == "limit_evidence_regressed"


def test_future_dated_evidence_is_refused_and_not_recorded(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    use(path, clock, limits())
    future = limits(verified=T0 + timedelta(hours=5))
    QuotaRepository(path, clock=clock).cleanup(future)  # identity unchanged
    with pytest.raises(QuotaConfigurationError) as exc:
        manager(path, clock, future).policies((SCOPE,), True)
    assert exc.value.reason == "limit_evidence_not_current"
    with sqlite3.connect(path) as db:
        stored = db.execute("SELECT MAX(verified_at) FROM evidence_revisions").fetchone()[0]
    assert stored == (T0 - timedelta(hours=1)).timestamp()
    # The typo does not lock the owner out: correct fresh evidence is still accepted.
    clock.now = T0 + timedelta(hours=1)
    use(path, clock, renewed(clock))


@pytest.mark.parametrize(
    "dates",
    [
        {"verified_at": T0.isoformat(), "expires_at": T0.isoformat()},
        {"verified_at": "2026-12-01T00:00:00", "expires_at": "2026-12-02T00:00:00"},
        {"verified_at": T0.isoformat(), "expires_at": None},
    ],
    ids=["not-after", "naive", "unpaired"],
)
def test_invalid_evidence_dates_are_refused_by_the_policy_model(dates):
    data = {**limits()[0].model_dump(mode="json"), **dates}
    with pytest.raises(ValidationError):
        QuotaLimit.model_validate(data)


def test_concurrent_renewal_and_reservations_never_exceed_capacity(tmp_path):
    path, clock = tmp_path / "q.sqlite3", Clock()
    QuotaRepository(path, clock=clock).cleanup(limits())
    clock.now = T0 + timedelta(minutes=10)
    configs = [limits(), renewed(clock)] * 6
    results, lock = [], threading.Lock()

    def worker(index, configured):
        try:
            mgr = manager(path, clock, configured)
            active = mgr.policies((SCOPE,), True)
            mgr.repository.reserve(active, demand(active), f"concurrent-{index}")
            outcome = "reserved"
        except LocalQuotaExhausted:
            outcome = "exhausted"
        except QuotaConfigurationError as exc:
            outcome = exc.reason
        except QuotaPersistenceError:
            outcome = "busy"
        with lock:
            results.append(outcome)

    threads = [threading.Thread(target=worker, args=item) for item in enumerate(configs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results.count("reserved") <= 3
    assert set(results) <= {"reserved", "exhausted", "limit_evidence_regressed", "busy"}
    with sqlite3.connect(path) as db:
        live = db.execute("SELECT COUNT(*) FROM reservations WHERE state='RESERVED'").fetchone()
    assert live[0] == results.count("reserved") <= 3


# --- v3 -> v4 migration -------------------------------------------------------------

V3_SCHEMA = (
    "CREATE TABLE metadata (id INTEGER PRIMARY KEY CHECK(id=1), last_time REAL NOT NULL)",
    "CREATE TABLE definitions (id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE policy_revisions "
    "(limit_id TEXT PRIMARY KEY REFERENCES definitions(id), signature TEXT NOT NULL)",
    "CREATE TABLE scope_revisions (scope_id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE target_revisions (target_id TEXT PRIMARY KEY, signature TEXT NOT NULL)",
    "CREATE TABLE reservations (id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, "
    "state TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL, ended REAL, "
    "inflight INTEGER NOT NULL DEFAULT 0, logical_request_id TEXT, target_id TEXT, "
    "target_fingerprint TEXT)",
    "CREATE TABLE entries (reservation_id TEXT NOT NULL REFERENCES reservations(id), "
    "limit_id TEXT NOT NULL REFERENCES definitions(id), scope_id TEXT NOT NULL, "
    "reserved INTEGER NOT NULL CHECK(reserved>=0), consumed INTEGER CHECK(consumed>=0), "
    "PRIMARY KEY(reservation_id,limit_id))",
    "CREATE INDEX entries_limit ON entries(limit_id,reservation_id)",
    "CREATE TABLE cooldowns (scope_id TEXT PRIMARY KEY, until REAL NOT NULL)",
    "CREATE TABLE target_cooldowns (target_id TEXT PRIMARY KEY, until REAL NOT NULL)",
    "CREATE TABLE recovery_cursor (id INTEGER PRIMARY KEY CHECK(id=1), last_id TEXT NOT NULL)",
)


def definition_signature(limit):
    policy = limit.model_dump(
        mode="json", include={"scope_id", "metric", "window", "accounting_basis"}
    )
    return hashlib.sha256(json.dumps(policy, sort_keys=True).encode()).hexdigest()


def legacy_database(path, configured):
    """A v3 database exactly as M05/M06 wrote it: legacy pins plus mixed accounting."""
    with sqlite3.connect(path) as db:
        for statement in V3_SCHEMA:
            db.execute(statement)
        db.execute("INSERT INTO metadata VALUES(1,?)", (T0.timestamp(),))
        for item in configured:
            db.execute("INSERT INTO definitions VALUES(?,?)", (item.id, definition_signature(item)))
            db.execute(
                "INSERT INTO policy_revisions VALUES(?,?)",
                (item.id, legacy_policy_signature(item)),
            )
        ids = sorted(item.id for item in configured)
        db.execute(
            "INSERT INTO scope_revisions VALUES(?,?)",
            (SCOPE, hashlib.sha256(json.dumps(ids).encode()).hexdigest()),
        )
        db.execute("INSERT INTO target_revisions VALUES('owner-target','pinned-target-sig')")
        created = T0.timestamp() - 600
        for rid, state, consumed, inflight in (
            ("a" * 32, "COMMITTED", (1, 30), 0),
            ("b" * 32, "UNKNOWN", (None, None), 1),
        ):
            db.execute(
                "INSERT INTO reservations VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    rid,
                    f"attempt-{rid[0]}",
                    state,
                    created,
                    created + 300,
                    created + 5,
                    inflight,
                    f"logical-{rid[0]}",
                    "owner-target",
                    "target-fingerprint",
                ),
            )
            for item, value, amount in zip(configured, consumed, (1, 150), strict=True):
                db.execute(
                    "INSERT INTO entries VALUES(?,?,?,?,?)", (rid, item.id, SCOPE, amount, value)
                )
        db.execute("INSERT INTO cooldowns VALUES(?,?)", (SCOPE, T0.timestamp() + 900))
        db.execute("INSERT INTO target_cooldowns VALUES('owner-target',?)", (T0.timestamp() + 900,))
        db.execute("PRAGMA user_version=3")


def formats(path):
    with sqlite3.connect(path) as db:
        return dict(db.execute("SELECT limit_id,format FROM policy_revisions"))


def test_migration_converts_verified_legacy_pins_and_preserves_all_accounting(tmp_path):
    path, clock = tmp_path / "legacy.sqlite3", Clock()
    original = limits()
    legacy_database(path, original)
    rows = snapshot(path)
    repo = QuotaRepository(path, clock=clock)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert formats(path) == {item.id: PIN_FORMAT_LEGACY for item in original}
    repo.cleanup(original)  # the configuration that produced the pins
    assert formats(path) == {item.id: PIN_FORMAT_ENFORCEMENT for item in original}
    with sqlite3.connect(path) as db:
        pinned = dict(db.execute("SELECT limit_id,signature FROM policy_revisions"))
    assert pinned == {item.id: enforcement_signature(item) for item in original}
    assert snapshot(path) == rows  # ids, states, amounts, bindings, cooldowns, windows
    # Idempotent: re-running initialization and conversion changes nothing.
    QuotaRepository(path, clock=clock).cleanup(original)
    assert snapshot(path) == rows and formats(path) == {
        item.id: PIN_FORMAT_ENFORCEMENT for item in original
    }
    # Evidence can now be renewed without touching accounting.
    clock.now = T0 + timedelta(days=2)
    fresh = renewed(clock)
    QuotaRepository(path, clock=clock).cleanup(fresh)
    assert snapshot(path)["entries"] == rows["entries"]


def test_legacy_pin_with_already_renewed_configuration_fails_closed(tmp_path):
    """Owner procedure: migrate with the previous configuration first, then renew."""
    path, clock = tmp_path / "legacy.sqlite3", Clock(T0 + timedelta(days=2))
    original = limits()
    legacy_database(path, original)
    fresh = renewed(clock)
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(fresh)
    assert exc.value.reason == "legacy_pin_mismatch"
    assert formats(path) == {item.id: PIN_FORMAT_LEGACY for item in original}
    QuotaRepository(path, clock=clock).cleanup(original)  # expired, but identical: migrates
    QuotaRepository(path, clock=clock).cleanup(fresh)
    assert availability(path, clock, fresh)["renew-requests"]["used"] == 1


def test_legacy_capacity_change_is_still_an_active_limit_modification(tmp_path):
    path, clock = tmp_path / "legacy.sqlite3", Clock()
    legacy_database(path, limits())
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(limits(requests={"capacity": 30}))
    assert exc.value.reason == "legacy_pin_mismatch"
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(
            limits(requests={"window": {"type": "rolling", "duration_seconds": 60}})
        )
    assert exc.value.reason == "active_limit_modified"


def test_partial_conversion_rolls_back_atomically(tmp_path):
    path, clock = tmp_path / "legacy.sqlite3", Clock()
    original = limits()
    legacy_database(path, original)
    QuotaRepository(path, clock=clock)
    # requests matches its legacy pin; tokens does not (renewed reference only).
    mixed = (original[0], limits(tokens={"source_reference": "synthetic-renewed-ref"})[1])
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(mixed)
    assert exc.value.reason == "legacy_pin_mismatch" and exc.value.subject == "renew-tokens"
    assert formats(path) == {item.id: PIN_FORMAT_LEGACY for item in original}
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM evidence_revisions").fetchone()[0] == 0


def test_schema_migration_failure_rolls_back_completely(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    legacy_database(path, limits())
    rows = snapshot(path)
    monkeypatch.setattr(
        repository_module, "SCHEMA", (*repository_module.SCHEMA, "SELECT * FROM missing_table")
    )
    with pytest.raises(QuotaPersistenceError):
        QuotaRepository(path, clock=Clock())
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        columns = {r[1] for r in db.execute("PRAGMA table_info(policy_revisions)")}
    assert "evidence_revisions" not in tables and "format" not in columns
    assert snapshot(path) == rows
    monkeypatch.undo()
    QuotaRepository(path, clock=Clock())  # a later clean attempt succeeds
    assert snapshot(path) == rows


def test_concurrent_migration_is_serialized_and_idempotent(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    original = limits()
    legacy_database(path, original)
    rows = snapshot(path)
    errors = []

    def start():
        try:
            QuotaRepository(path, clock=Clock(), timeout=10).cleanup(original)
        except Exception as exc:  # noqa: BLE001 - collected and asserted below
            errors.append(type(exc).__name__)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert snapshot(path) == rows
    assert formats(path) == {item.id: PIN_FORMAT_ENFORCEMENT for item in original}


@pytest.mark.parametrize("version", [5, 99])
def test_unsupported_newer_schema_is_refused(tmp_path, version):
    path = tmp_path / "future.sqlite3"
    legacy_database(path, limits())
    with sqlite3.connect(path) as db:
        db.execute(f"PRAGMA user_version={version}")
    rows = snapshot(path)
    with pytest.raises(QuotaPersistenceError):
        QuotaRepository(path, clock=Clock())
    assert snapshot(path) == rows


def test_unknown_pin_format_is_refused(tmp_path):
    path, clock = tmp_path / "legacy.sqlite3", Clock()
    legacy_database(path, limits())
    QuotaRepository(path, clock=clock)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE policy_revisions SET format=9 WHERE limit_id='renew-requests'")
    with pytest.raises(QuotaConfigurationError) as exc:
        QuotaRepository(path, clock=clock).cleanup(limits())
    assert exc.value.reason == "unsupported_pin_format"


def test_read_only_inspection_of_an_unmigrated_database(tmp_path):
    path, clock = tmp_path / "legacy.sqlite3", Clock()
    original = limits()
    legacy_database(path, original)
    rows = snapshot(path)
    reader = QuotaManager(QuotaRepository(path, clock=clock, read_only=True), original)
    active = reader.policies((SCOPE,), True)
    entries = {e["limit_id"]: e for e in reader.repository.availability(active, demand(active))}
    assert entries["renew-requests"]["used"] == 1 and entries["renew-tokens"]["unknown"] == 150
    reader = QuotaManager(QuotaRepository(path, clock=clock, read_only=True), renewed(clock))
    with pytest.raises(QuotaConfigurationError) as exc:
        reader.repository.availability(renewed(clock), demand(original))
    assert exc.value.reason == "legacy_pin_mismatch"
    assert snapshot(path) == rows
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3


# --- service level: evidence gates dispatch; renewal restores it --------------------


def operator_registry(registry_data, verified, expires, evidence_expires=None):
    for item in registry_data["quota_limits"]:
        item.update(
            source="operator",
            source_reference="synthetic-groq-console-ref",
            verified_at=verified.isoformat(),
            expires_at=expires.isoformat(),
        )
    if evidence_expires is not None:
        for evidence in registry_data["verification_evidence"]:
            if evidence["provider_id"] == "groq":
                evidence["expires_at"] = evidence_expires.isoformat()
    return Registry(GatewayConfig.model_validate(registry_data))


def groq_service(settings, registry, calls):
    def reply(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "created": 1,
                "choices": [
                    {"message": {"role": "assistant", "content": "Hi"}, "finish_reason": "stop"}
                ],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            },
        )

    transport = httpx.MockTransport(reply)
    return CompletionService(
        settings,
        None,
        lambda _: "synthetic",
        registry,
        lambda target, model: LiteLLMProvider(model.external_model_id, 3, transport),
    )


def ask():
    return CompletionRequest.model_validate(
        {"model": "g-one", "messages": [{"role": "user", "content": "x"}], "max_tokens": 8}
    )


@pytest.mark.asyncio
async def test_expired_quota_evidence_never_reaches_upstream_until_renewed(
    registry_data, verified_settings
):
    now = datetime.now(timezone.utc)
    calls = []
    expired = operator_registry(
        json.loads(json.dumps(registry_data)), now - timedelta(hours=3), now - timedelta(hours=1)
    )
    with pytest.raises(QuotaConfigurationError) as exc:
        await groq_service(verified_settings, expired, calls).complete(ask())
    assert exc.value.reason == "limit_evidence_not_current" and calls == []
    fresh = operator_registry(registry_data, now - timedelta(minutes=1), now + timedelta(hours=1))
    result = await groq_service(verified_settings, fresh, calls).complete(ask())
    assert result["model"] == "g-one" and len(calls) == 1


@pytest.mark.asyncio
async def test_renewed_quota_evidence_does_not_bypass_expired_target_evidence(
    registry_data, verified_settings
):
    now = datetime.now(timezone.utc)
    calls = []
    registry = operator_registry(
        registry_data,
        now - timedelta(minutes=1),
        now + timedelta(hours=1),
        evidence_expires=now - timedelta(seconds=1),
    )
    with pytest.raises(ZeroCostPolicyError):
        await groq_service(verified_settings, registry, calls).complete(ask())
    assert calls == []
