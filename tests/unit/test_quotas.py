from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from zerocost_gateway.domain.contracts import CompletionRequest, TokenUsage
from zerocost_gateway.domain.errors import (
    LocalQuotaExhausted,
    QuotaConfigurationError,
    QuotaPersistenceError,
)
from zerocost_gateway.quotas.estimator import ApproximateEstimator
from zerocost_gateway.quotas.manager import QuotaManager
from zerocost_gateway.quotas.models import QuotaLimit, Window
from zerocost_gateway.quotas.repository import QuotaRepository
from zerocost_gateway.quotas.windows import bounds


class Clock:
    def __init__(self):
        self.now = datetime(2026, 3, 29, 0, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


def limit(ident, metric, capacity, *, scope="shared", window=None, basis="actual"):
    return QuotaLimit.model_validate(
        {
            "id": ident,
            "scope_id": scope,
            "metric": metric,
            "capacity": capacity,
            "window": window or {"type": "rolling", "duration_seconds": 60},
            "accounting_basis": basis,
            "source": "local",
            "enabled": True,
            "allow_estimates": metric in {"TOKENS", "INPUT_TOKENS", "OUTPUT_TOKENS"},
        }
    )


@pytest.fixture
def setup(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "quota.db", clock=clock)
    limits = (
        limit("requests", "REQUESTS", 2),
        limit("tokens", "TOKENS", 1000),
        limit("parallel", "CONCURRENT_REQUESTS", 1, window={"type": "concurrent"}),
    )
    manager = QuotaManager(repo, limits)
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "hi"}], max_tokens=10
    )
    return clock, repo, manager, limits, req


def test_dst_and_fixed_windows():
    day = Window(type="calendar_day", timezone="Europe/Paris")
    start, end = bounds(day, datetime(2026, 3, 29, 12, tzinfo=timezone.utc))
    assert end - start == timedelta(hours=23)
    start, end = bounds(day, datetime(2026, 10, 25, 12, tzinfo=timezone.utc))
    assert end - start == timedelta(hours=25)
    fixed = Window(type="fixed", duration_seconds=60, anchor="2026-01-01T00:00:00Z")
    start, end = bounds(fixed, datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc))
    assert start.minute == 1 and end.minute == 2
    with pytest.raises(ValidationError):
        Window(type="calendar_day", timezone="Not/AZone")


def test_atomic_reserve_release_and_idempotence(setup):
    _, repo, manager, limits, req = setup
    first, _ = manager.reserve(("shared",), True, req, "id-1")
    with pytest.raises(LocalQuotaExhausted):
        manager.reserve(("shared",), True, req, "id-2")
    snapshot = manager.availability("alias", ("shared",), True, req)
    assert all(x["reserved"] > 0 for x in snapshot["limits"])
    repo.release(first)
    repo.release(first)
    second, _ = manager.reserve(("shared",), True, req, "id-2")
    with repo.execution_lock(second):
        repo.dispatch(second)
        repo.finish(second, limits, TokenUsage(2, 1, 3))
        repo.finish(second, limits, TokenUsage(2, 1, 3))
    with pytest.raises(QuotaPersistenceError):
        repo.release(second)
    snapshot = manager.availability("alias", ("shared",), True, req)
    assert {x["metric"]: x["used"] for x in snapshot["limits"]}["TOKENS"] == 3


def test_overrun_unknown_clock_regression_and_expiry(setup):
    clock, repo, manager, limits, req = setup
    first, _ = manager.reserve(("shared",), True, req, "first")
    with repo.execution_lock(first):
        repo.dispatch(first)
        repo.finish(first, limits, TokenUsage(999, 999, 1998))
    with pytest.raises(LocalQuotaExhausted):
        manager.reserve(("shared",), True, req, "second")
    clock.now += timedelta(seconds=61)
    second, _ = manager.reserve(("shared",), True, req, "second")
    with repo.execution_lock(second):
        repo.dispatch(second)
        repo.finish(second, limits, None, unknown=True, inflight=False)
    assert any(
        x["unknown"] for x in manager.availability("alias", ("shared",), True, req)["limits"]
    )
    clock.now -= timedelta(seconds=1)
    with pytest.raises(QuotaPersistenceError):
        repo.recover()


def test_recovery_with_active_lock_and_abandoned_dispatch(setup):
    clock, repo, manager, limits, req = setup
    first, _ = manager.reserve(("shared",), True, req, "first")
    with repo.execution_lock(first):
        repo.dispatch(first)
        repo.recover()
        assert not manager.availability("alias", ("shared",), True, req)["available"]
    # Simulate a process crash: the OS lock is gone, with no reconciliation.
    repo.recover()
    state = (
        repo._connect()
        .execute("SELECT state,inflight FROM reservations WHERE id=?", (first,))
        .fetchone()
    )
    assert tuple(state) == ("UNKNOWN", 1)
    clock.now += timedelta(seconds=61)
    snapshot = manager.availability("alias", ("shared",), True, req)
    assert (
        next(x for x in snapshot["limits"] if x["metric"] == "CONCURRENT_REQUESTS")["reserved"] == 1
    )
    assert next(x for x in snapshot["limits"] if x["metric"] == "REQUESTS")["reserved"] == 0


def test_expired_undispatched_and_cleanup(setup):
    clock, repo, manager, limits, req = setup
    first, _ = manager.reserve(("shared",), True, req, "one")
    clock.now += timedelta(seconds=301)
    repo.recover()
    with pytest.raises(QuotaPersistenceError):
        repo.dispatch(first)
    clock.now += timedelta(days=4)
    assert repo.cleanup(limits) == 1


def test_reservation_crosses_fixed_reset(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "cross.db", clock=clock)
    fixed = {"type": "fixed", "duration_seconds": 60, "anchor": "2026-01-01T00:00:00Z"}
    limits = (limit("r", "REQUESTS", 1, window=fixed), limit("t", "TOKENS", 1000, window=fixed))
    manager = QuotaManager(repo, limits)
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "x"}], max_tokens=10
    )
    reservation, _ = manager.reserve(("shared",), True, req, "one")
    clock.now += timedelta(seconds=60)
    with pytest.raises(LocalQuotaExhausted):
        manager.reserve(("shared",), True, req, "two")
    repo.release(reservation)
    manager.reserve(("shared",), True, req, "two")


def test_missing_scopes_or_estimates_deny(setup):
    _, _, manager, _, req = setup
    for scopes, verified in [
        ((), True),
        (("shared",), False),
        (("unknown",), True),
        (("shared", "shared"), True),
    ]:
        with pytest.raises(QuotaConfigurationError):
            manager.reserve(scopes, verified, req, "x")
    estimate = ApproximateEstimator(50).estimate_input(req)
    assert estimate > ApproximateEstimator(0).estimate_input(req) > 0


def test_atomic_multiple_connections_stress(tmp_path):
    path = tmp_path / "stress.db"
    limits = (limit("r", "REQUESTS", 5), limit("t", "TOKENS", 100000))
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "x"}], max_tokens=10
    )

    def attempt(number):
        repo = QuotaRepository(path)
        manager = QuotaManager(repo, limits)
        try:
            return manager.reserve(("shared",), True, req, f"request-{number}")[0]
        except LocalQuotaExhausted:
            return None

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(attempt, range(40)))
    assert len([item for item in results if item]) == 5
    check = QuotaManager(QuotaRepository(path), limits).availability(
        "alias", ("shared",), True, req
    )
    assert next(x for x in check["limits"] if x["metric"] == "REQUESTS")["reserved"] == 5


def test_missing_usage_retains_estimate_and_releases_known_completed_slot(setup):
    _, repo, manager, limits, req = setup
    reservation, _ = manager.reserve(("shared",), True, req, "missing-usage")
    with repo.execution_lock(reservation):
        repo.dispatch(reservation)
        repo.finish(reservation, limits, None)
    snapshot = manager.availability("alias", ("shared",), True, req)
    by_metric = {item["metric"]: item for item in snapshot["limits"]}
    assert by_metric["TOKENS"]["unknown"] > 0
    assert by_metric["CONCURRENT_REQUESTS"]["reserved"] == 0
    assert repo.cleanup(limits) == 0


def test_disabled_limit_and_unsupported_estimator_reject(setup):
    _, repo, manager, limits, req = setup
    changed = [
        item.model_copy(update={"enabled": False}) if item.metric == "TOKENS" else item
        for item in limits
    ]
    with pytest.raises(QuotaConfigurationError):
        QuotaManager(repo, changed).reserve(("shared",), True, req, "disabled")

    class Unsupported:
        def estimate_input(self, request):
            raise NotImplementedError

    manager.estimator = Unsupported()
    with pytest.raises(QuotaConfigurationError):
        manager.reserve(("shared",), True, req, "unsupported")


def test_provider_feedback_is_bounded_and_only_reduces_capacity():
    from zerocost_gateway.providers.rate_limits import groq_cooldown, openrouter_cooldown

    assert (
        groq_cooldown(
            {"x-ratelimit-remaining-requests": "0", "x-ratelimit-reset-requests": "2m59.56s"}
        )
        == 180
    )
    assert (
        groq_cooldown({"x-ratelimit-remaining-requests": "1", "x-ratelimit-reset-requests": "1m"})
        is None
    )
    assert (
        groq_cooldown({"x-ratelimit-remaining-tokens": "0", "x-ratelimit-reset-tokens": "99999h"})
        is None
    )
    assert (
        openrouter_cooldown(
            {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1600000"}, now=1000
        )
        == 600
    )
    assert (
        openrouter_cooldown(
            {"x-ratelimit-remaining": "10", "x-ratelimit-reset": "1600000"}, now=1000
        )
        is None
    )


def test_duplicate_request_is_rejected_and_does_not_reserve_twice(setup):
    _, repo, manager, _, req = setup
    first, _ = manager.reserve(("shared",), True, req, "duplicate")
    repo.release(first)
    with pytest.raises(QuotaConfigurationError):
        manager.reserve(("shared",), True, req, "duplicate")


def test_read_only_operator_cli_does_not_expose_internal_ids(
    verified_settings, monkeypatch, capsys
):
    import sys

    from zerocost_gateway.cli import main
    from zerocost_gateway.quotas.manager import manager_for

    manager_for(verified_settings, None)
    monkeypatch.setenv("ZEROCOST_QUOTA_POLICY_FILE", verified_settings.quota_policy_file)
    monkeypatch.setenv("ZEROCOST_QUOTA_DATABASE", verified_settings.quota_database)
    monkeypatch.setenv("ZEROCOST_QUOTA_SCOPE_IDS", '["legacy"]')
    monkeypatch.setenv("ZEROCOST_QUOTA_SCOPES_VERIFIED", "true")
    monkeypatch.setenv("ZEROCOST_PUBLIC_MODEL", "example-model")
    monkeypatch.setattr(sys, "argv", ["gateway", "quotas", "status"])
    main()
    output = capsys.readouterr().out
    assert "example-model" in output and "local accounting only" in output
    assert "legacy-requests" not in output and "TEST_PROVIDER_KEY" not in output


def test_known_fixed_reset_gives_retry_after_but_inflight_does_not(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "reset.db", clock=clock)
    fixed = {"type": "fixed", "duration_seconds": 60, "anchor": "2026-01-01T00:00:00Z"}
    limits = (limit("r", "REQUESTS", 1, window=fixed), limit("t", "TOKENS", 1000, window=fixed))
    manager = QuotaManager(repo, limits)
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "x"}], max_tokens=10
    )
    reservation, _ = manager.reserve(("shared",), True, req, "one")
    with pytest.raises(LocalQuotaExhausted) as exc:
        manager.reserve(("shared",), True, req, "two")
    assert exc.value.retry_after is None
    with repo.execution_lock(reservation):
        repo.dispatch(reservation)
        repo.finish(reservation, limits, TokenUsage(2, 1, 3))
    snapshot = manager.availability("alias", ("shared",), True, req)
    assert snapshot["next_eligible_at"] is not None
    with pytest.raises(LocalQuotaExhausted) as exc:
        manager.reserve(("shared",), True, req, "two")
    assert exc.value.retry_after == 60


def test_expired_evidence_and_multi_scope_atomic_failure(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "multi.db", clock=clock)
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "x"}], max_tokens=10
    )
    limits = (limit("r", "REQUESTS", 2, scope="a"), limit("t", "TOKENS", 1, scope="b"))
    manager = QuotaManager(repo, limits)
    with pytest.raises(LocalQuotaExhausted):
        manager.reserve(("a", "b"), True, req, "failure")
    with repo._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 0
    expired = limits[0].model_copy(
        update={
            "source": "operator",
            "source_reference": "synthetic evidence",
            "verified_at": clock.now - timedelta(days=2),
            "expires_at": clock.now - timedelta(days=1),
        }
    )
    with pytest.raises(QuotaConfigurationError):
        QuotaManager(repo, (expired, limits[1])).reserve(("a", "b"), True, req, "expired")


def test_process_crash_releases_os_lock_and_recovers_unknown(tmp_path):
    import sqlite3
    import subprocess
    import sys

    path = tmp_path / "crash.db"
    child = """
import os, sys
from datetime import datetime, timezone
from zerocost_gateway.quotas.models import QuotaLimit
from zerocost_gateway.quotas.repository import QuotaRepository
limit = QuotaLimit.model_validate({"id":"r", "scope_id":"scope", "metric":"REQUESTS",
    "capacity":1, "window":{"type":"rolling", "duration_seconds":60},
    "accounting_basis":"actual", "source":"local", "enabled":True})
repo = QuotaRepository(sys.argv[1], clock=lambda: datetime(2026,1,1,tzinfo=timezone.utc))
reservation = repo.reserve((limit,), {"r":1}, "crash-test")
with repo.execution_lock(reservation):
    repo.dispatch(reservation)
    os._exit(0)
"""
    result = subprocess.run(
        [sys.executable, "-c", child, str(path)], capture_output=True, timeout=10
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")

    def clock():
        return datetime(2026, 1, 1, tzinfo=timezone.utc)

    repo = QuotaRepository(path, clock=clock)
    repo.recover()
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT state,inflight FROM reservations").fetchone() == (
            "UNKNOWN",
            1,
        )


def test_concurrent_database_initialization_lock_has_bounded_timeout(tmp_path):
    path = tmp_path / "startup.db"
    repo = QuotaRepository(path)
    with repo.initialization_lock():
        with pytest.raises(QuotaPersistenceError):
            QuotaRepository(path, timeout=0.03)


def test_read_snapshot_is_established_before_clock_read(setup):
    clock, repo, _, _, _ = setup

    class ConcurrentSnapshot:
        def execute(self, *_):
            clock.now += timedelta(microseconds=1)
            timestamp = clock.now.timestamp()

            class Result:
                def fetchone(self):
                    return (timestamp,)

            return Result()

    assert repo._time(ConcurrentSnapshot(), write=False) == clock.now


def test_cooldown_is_checked_atomically_when_dispatching(tmp_path):
    clock = Clock()
    repo = QuotaRepository(tmp_path / "cooldown-race.db", clock=clock)
    limits = (limit("r", "REQUESTS", 10), limit("t", "TOKENS", 1000))
    manager = QuotaManager(repo, limits)
    req = CompletionRequest(
        model="alias", messages=[{"role": "user", "content": "Hi"}], max_tokens=10
    )
    first, _ = manager.reserve(("shared",), True, req, "one")
    second, _ = manager.reserve(("shared",), True, req, "two")
    with repo.execution_lock(first):
        repo.dispatch(first)
        repo.finish(first, limits, None, unknown=True, inflight=False, retry_after=30)
    with pytest.raises(LocalQuotaExhausted):
        repo.dispatch(second)
    repo.release(second)


def test_target_cooldown_does_not_invent_scope_cooldown(setup):
    from zerocost_gateway.quotas.models import DispatchBinding

    clock, repo, manager, limits, req = setup
    with repo._connect() as conn:
        conn.execute(
            "INSERT INTO target_cooldowns(target_id,until) VALUES(?,?)",
            ("target-a", (clock.now + timedelta(seconds=30)).timestamp()),
        )
    blocked = manager.availability("target-a", ("shared",), True, req)
    other = manager.availability("target-b", ("shared",), True, req)
    assert not blocked["available"] and other["available"]
    binding = DispatchBinding("logical", "target-cooldown", "target-a", "fingerprint", ("shared",))
    reservation, _ = manager.reserve(("shared",), True, req, "target-cooldown", binding=binding)
    with pytest.raises(LocalQuotaExhausted):
        repo.dispatch(
            reservation,
            "target-a",
            binding=binding,
            limits=limits,
            demand=manager.demand(limits, req),
        )
    repo.release(reservation)


def test_additive_schema_migration_preserves_existing_reservations(tmp_path):
    import sqlite3

    path = tmp_path / "migration.db"
    repo = QuotaRepository(path)
    item = limit("requests", "REQUESTS", 5)
    repo.reserve((item,), {"requests": 1}, "retained-request")
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE target_cooldowns")
        conn.execute("PRAGMA user_version=1")
    QuotaRepository(path)
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 4  # M06.2 schema
        assert conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM target_cooldowns").fetchone()[0] == 0
