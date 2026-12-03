import copy

import pytest
from pydantic import ValidationError

from zerocost_gateway.config.registry import ConfigError, GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import ProviderRateLimitError
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.routing.planner import RoutingPlanner


@pytest.fixture
def routing_data(registry_data):
    data = copy.deepcopy(registry_data)
    for model in data["models"]:
        model["context_window"] = 4096
    for target, priority in zip(data["targets"], (90, 85, 80, 70), strict=True):
        target["priority"] = priority
    data["routing_profiles"] = [
        {
            "id": "balanced",
            "strategy": "balanced",
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["m-one", "o-one"]],
            "weights": {"priority": 1},
        }
    ]
    data["virtual_models"] = [
        {
            "id": "auto-free",
            "routing_profile_id": "balanced",
            "target_ids": ["g-one", "m-one", "o-one"],
            "enabled": True,
        }
    ]
    return data


def reg(data):
    return Registry(GatewayConfig.model_validate(data))


def request(alias="auto-free"):
    return CompletionRequest(
        model=alias, messages=[{"role": "user", "content": "Hi"}], max_tokens=16
    )


def test_virtual_alias_configuration_and_collision(routing_data):
    registry = reg(routing_data)
    assert registry.get_virtual_model("auto-free").target_ids == ("g-one", "m-one", "o-one")
    variants = [
        lambda d: d["virtual_models"][0].update(id="g-one"),
        lambda d: d["virtual_models"][0].update(routing_profile_id="missing"),
        lambda d: d["virtual_models"][0].update(target_ids=["auto-free"]),
        lambda d: d["virtual_models"][0].update(target_ids=["g-one", "g-one"]),
        lambda d: d["virtual_models"][0].update(target_ids=[]),
        lambda d: d["routing_profiles"][0].update(max_provider_attempts=4),
        lambda d: d["routing_profiles"][0].update(weights={"quota": -1}),
        lambda d: d["routing_profiles"][0].update(weights={"quota": float("nan")}),
        lambda d: d["routing_profiles"][0].update(independent_target_pairs=[["g-one", "g-one"]]),
    ]
    for change in variants:
        variant = copy.deepcopy(routing_data)
        change(variant)
        with pytest.raises((ConfigError, ValidationError)):
            reg(variant)


def test_preflight_guards_context_and_scores(routing_data, verified_settings):
    data = copy.deepcopy(routing_data)
    data["verification_evidence"][0]["free_tier_verified"] = False
    data["models"][2]["context_window"] = 1
    registry = reg(data)
    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry=registry)
    planner = RoutingPlanner(
        verified_settings, registry, service._get_quota_manager(), service.routing_stats
    )
    decision = planner.evaluate(registry.get_virtual_model("auto-free"), request(), "test")
    reasons = {e.candidate.public_alias: e.exclusion_reasons for e in decision.evaluations}
    assert reasons["g-one"] == ("security_policy",)
    assert decision.evaluations[0].security_reason == "billing_unknown"
    assert reasons["m-one"] == ("unsupported_capability",)
    assert [x.candidate.public_alias for x in decision.ordered_candidates] == ["o-one"]
    assert 0 <= decision.ordered_candidates[0].final_score <= 1


def test_strategies_weights_and_deterministic_ties(routing_data, verified_settings):
    for strategy in ("balanced", "latency", "quality", "quota_preserving"):
        data = copy.deepcopy(routing_data)
        data["routing_profiles"][0].update(strategy=strategy, weights=None)
        for target in data["targets"]:
            target["priority"] = 50
        registry = reg(data)
        service = CompletionService(
            verified_settings, None, lambda _: "synthetic", registry=registry
        )
        planner = RoutingPlanner(
            verified_settings, registry, service._get_quota_manager(), service.routing_stats
        )
        first = planner.evaluate(registry.get_virtual_model("auto-free"), request(), "first")
        second = planner.evaluate(registry.get_virtual_model("auto-free"), request(), "second")
        assert (
            [x.candidate.public_alias for x in first.ordered_candidates]
            == [x.candidate.public_alias for x in second.ordered_candidates]
            == ["g-one", "m-one", "o-one"]
        )
        assert all(
            x.score_components["latency"] == 0.5 and x.score_components["quality"] == 0.5
            for x in first.ordered_candidates
        )


def exhaust_first(service):
    from zerocost_gateway.domain.contracts import TokenUsage
    from zerocost_gateway.quotas.manager import target_scopes

    registry = service.registry
    target = registry.get_target("g-one")
    manager = service._get_quota_manager()
    scopes, verified = target_scopes(registry, target, service.settings)
    reservation, limits = manager.reserve(scopes, verified, request(), "synthetic-exhaust")
    with manager.repository.execution_lock(reservation):
        manager.repository.dispatch(reservation)
        manager.repository.finish(reservation, limits, TokenUsage(2, 1, 3))


def setup_providers(data, settings, first_error):
    data = copy.deepcopy(data)
    next(x for x in data["quota_limits"] if x["id"] == "g-shared-requests")["capacity"] = 1
    providers = {
        "g-one": FakeProvider(),
        "m-one": FakeProvider(error=first_error),
        "o-one": FakeProvider("final"),
    }
    registry = reg(data)
    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-secret",
        registry=registry,
        provider_factory=lambda target, model: providers[target.id],
    )
    exhaust_first(service)
    return service, providers


@pytest.mark.asyncio
async def test_exhaust_rate_limit_and_independent_fallback(routing_data, verified_settings):
    import sqlite3

    service, providers = setup_providers(
        routing_data, verified_settings, ProviderRateLimitError(30)
    )
    result = await service.complete(request())
    assert result["model"] == "o-one" and result["choices"][0]["message"]["content"] == "final"
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 1]
    with sqlite3.connect(verified_settings.quota_database) as conn:
        states = conn.execute("SELECT state FROM reservations ORDER BY created").fetchall()
        ids = conn.execute("SELECT DISTINCT id, request_id FROM reservations").fetchall()
    assert [x[0] for x in states] == ["COMMITTED", "UNKNOWN", "COMMITTED"]
    assert len({x[0] for x in ids}) == len({x[1] for x in ids}) == 3


@pytest.mark.asyncio
async def test_ambiguous_timeout_never_falls_back(routing_data, verified_settings):
    from zerocost_gateway.domain.errors import ProviderTimeoutError

    service, providers = setup_providers(routing_data, verified_settings, ProviderTimeoutError())
    with pytest.raises(ProviderTimeoutError):
        await service.complete(request())
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 0]


@pytest.mark.asyncio
async def test_fallback_requires_explicit_independent_pair(routing_data, verified_settings):
    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["independent_target_pairs"] = []
    service, providers = setup_providers(data, verified_settings, ProviderRateLimitError(30))
    with pytest.raises(ProviderRateLimitError):
        await service.complete(request())
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0


@pytest.mark.asyncio
async def test_attempt_budget_and_physical_alias_no_substitution(routing_data, verified_settings):
    from zerocost_gateway.domain.errors import RoutingBudgetError

    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["max_provider_attempts"] = 1
    service, providers = setup_providers(data, verified_settings, ProviderRateLimitError())
    with pytest.raises(RoutingBudgetError):
        await service.complete(request())
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0
    with pytest.raises(ProviderRateLimitError):
        await service.complete(request("m-one"))
    assert providers["o-one"].calls == 0


@pytest.mark.asyncio
async def test_deadline_cancels_without_fallback(routing_data, verified_settings):
    import asyncio

    from zerocost_gateway.domain.errors import RoutingBudgetError

    class Slow(FakeProvider):
        async def complete(self, req, target, credential):
            self.calls += 1
            await asyncio.sleep(5)

    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["deadline_seconds"] = 0.05
    service, providers = setup_providers(data, verified_settings, None)
    providers["m-one"] = Slow()
    with pytest.raises(RoutingBudgetError):
        await service.complete(request())
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0


@pytest.mark.asyncio
async def test_no_candidate_secret_resolution_before_selection(routing_data, verified_settings):
    calls = []
    registry = reg(routing_data)
    service = CompletionService(
        verified_settings,
        FakeProvider(),
        lambda ref: calls.append(ref) or "synthetic",
        registry=registry,
    )
    result = await service.complete(request())
    assert result["model"] == "g-one"
    assert calls == ["GROQ_TEST_1"]


def test_routing_inspection_is_read_only_and_sanitized(
    routing_data, verified_settings, tmp_path, monkeypatch, capsys
):
    import sqlite3
    import sys

    import yaml

    from zerocost_gateway.cli import main

    path = tmp_path / "gateway.yaml"
    path.write_text(yaml.safe_dump(routing_data))
    registry = reg(routing_data)
    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry=registry)
    service._get_quota_manager()
    with sqlite3.connect(verified_settings.quota_database) as conn:
        before = (
            conn.execute("SELECT * FROM metadata").fetchall(),
            conn.execute("SELECT COUNT(*) FROM reservations").fetchone(),
        )
    monkeypatch.setenv("ZEROCOST_REGISTRY_FILE", str(path))
    monkeypatch.setenv("ZEROCOST_QUOTA_DATABASE", verified_settings.quota_database)
    monkeypatch.setenv("ZEROCOST_EXECUTION_MODE", "live")
    monkeypatch.setenv("ZEROCOST_LIVE_INFERENCE_ENABLED", "true")
    monkeypatch.setattr(sys, "argv", ["gateway", "routing", "inspect", "auto-free"])
    main()
    output = capsys.readouterr().out
    assert "read-only local snapshot" in output and "g-one" in output
    assert "GROQ_TEST_1" not in output and "g-acct" not in output and "g-key-1" not in output
    with sqlite3.connect(verified_settings.quota_database) as conn:
        after = (
            conn.execute("SELECT * FROM metadata").fetchall(),
            conn.execute("SELECT COUNT(*) FROM reservations").fetchone(),
        )
    assert before == after


@pytest.mark.asyncio
async def test_reservation_race_rechecks_and_tries_next_target(
    routing_data, verified_settings, monkeypatch
):
    from zerocost_gateway.domain.errors import LocalQuotaExhausted

    registry = reg(routing_data)
    provider = FakeProvider()
    service = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=registry
    )
    manager = service._get_quota_manager()
    original = manager.reserve
    calls = []

    def reserve(scopes, verified, req, request_id, **kwargs):
        calls.append(scopes)
        if "g-shared" in scopes:
            raise LocalQuotaExhausted()
        return original(scopes, verified, req, request_id, **kwargs)

    monkeypatch.setattr(manager, "reserve", reserve)
    response = await service.complete(request())
    assert response["model"] == "m-one" and provider.calls == 1 and len(calls) == 2


@pytest.mark.asyncio
async def test_credential_failure_releases_and_selects_another(routing_data, verified_settings):
    import sqlite3

    from zerocost_gateway.domain.errors import ZeroCostPolicyError

    registry = reg(routing_data)
    provider = FakeProvider()

    def resolver(ref):
        if ref == "GROQ_TEST_1":
            raise ZeroCostPolicyError()
        return "synthetic"

    service = CompletionService(verified_settings, provider, resolver, registry=registry)
    result = await service.complete(request())
    assert result["model"] == "m-one" and provider.calls == 1
    with sqlite3.connect(verified_settings.quota_database) as conn:
        states = [row[0] for row in conn.execute("SELECT state FROM reservations ORDER BY created")]
    assert states == ["RELEASED", "COMMITTED"]


@pytest.mark.asyncio
async def test_reconciliation_failure_cannot_trigger_fallback(
    routing_data, verified_settings, monkeypatch
):
    from zerocost_gateway.domain.errors import QuotaPersistenceError

    registry = reg(routing_data)
    providers = {"g-one": FakeProvider(), "m-one": FakeProvider(), "o-one": FakeProvider()}
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=registry,
        provider_factory=lambda target, model: providers[target.id],
    )
    manager = service._get_quota_manager()

    def fail(*args, **kwargs):
        raise QuotaPersistenceError()

    monkeypatch.setattr(manager.repository, "finish", fail)
    with pytest.raises(QuotaPersistenceError):
        await service.complete(request())
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [1, 0, 0]


@pytest.mark.asyncio
async def test_virtual_api_and_official_sdk(routing_data, verified_settings):
    import httpx
    from openai import AsyncOpenAI

    from zerocost_gateway.main import create_app

    registry = reg(routing_data)
    service = CompletionService(
        verified_settings, FakeProvider(), lambda _: "synthetic", registry=registry
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as transport:
        async with AsyncOpenAI(
            api_key="gateway-test-secret",
            base_url="http://local/v1",
            http_client=transport,
            max_retries=0,
        ) as client:
            models = await client.models.list()
            response = await client.chat.completions.create(
                model="auto-free", messages=[{"role": "user", "content": "Hi"}], max_tokens=16
            )
    assert "auto-free" in {x.id for x in models.data}
    assert response.model == "g-one" and response.choices[0].message.content


@pytest.mark.asyncio
async def test_concurrent_virtual_requests_do_not_bypass_shared_quota(
    routing_data, verified_settings
):
    import asyncio

    import httpx

    from zerocost_gateway.main import create_app

    data = copy.deepcopy(routing_data)
    data["virtual_models"][0]["target_ids"] = ["g-one", "g-two"]
    next(x for x in data["quota_limits"] if x["id"] == "g-shared-requests")["capacity"] = 5
    registry = reg(data)
    provider = FakeProvider()
    service = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=registry
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:

        async def send():
            return await client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer gateway-test-secret"},
                json={
                    "model": "auto-free",
                    "messages": [{"role": "user", "content": "Hi"}],
                    "max_tokens": 16,
                },
            )

        results = await asyncio.gather(*(send() for _ in range(20)))
    assert sum(x.status_code == 200 for x in results) == 5
    assert sum(x.status_code == 429 for x in results) == 15
    assert provider.calls == 5


def test_scoring_quality_latency_and_quota_pressure(routing_data, verified_settings):
    from zerocost_gateway.domain.contracts import TokenUsage
    from zerocost_gateway.quotas.manager import target_scopes

    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0].update(strategy="quality", weights=None)
    for target, quality in zip(data["targets"], (0.1, 0.2, 0.95, 0.3), strict=True):
        target["quality_preference"] = quality
    next(x for x in data["quota_limits"] if x["id"] == "g-shared-requests")["capacity"] = 3
    registry = reg(data)
    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry=registry)
    manager = service._get_quota_manager()
    planner = RoutingPlanner(verified_settings, registry, manager, service.routing_stats)
    virtual = registry.get_virtual_model("auto-free")
    assert (
        planner.evaluate(virtual, request(), "quality").ordered_candidates[0].candidate.public_alias
        == "m-one"
    )
    service.routing_stats.observe("g-one", True, 0.01)
    service.routing_stats.observe("m-one", True, 8.0)
    latency_profile = registry.get_routing_profile("balanced").model_copy(
        update={"strategy": "latency"}
    )
    from zerocost_gateway.routing.scoring import score

    decision = planner.evaluate(virtual, request(), "observed")
    points = {
        x.candidate.public_alias: score(
            x.candidate,
            x.quota_snapshot,
            latency_profile.strategy,
            None,
            service.routing_stats.get(x.candidate.target_id),
        )[1]
        for x in decision.ordered_candidates
    }
    assert points["g-one"] > points["m-one"]
    target = registry.get_target("g-one")
    scopes, verified = target_scopes(registry, target, verified_settings)
    reservation, limits = manager.reserve(scopes, verified, request(), "quota-pressure")
    with manager.repository.execution_lock(reservation):
        manager.repository.dispatch(reservation)
        manager.repository.finish(reservation, limits, TokenUsage(2, 1, 3))
    decision = planner.evaluate(virtual, request(), "pressure")
    points = {
        x.candidate.public_alias: score(
            x.candidate, x.quota_snapshot, "quota_preserving", None, {}
        )[1]
        for x in decision.ordered_candidates
    }
    assert points["m-one"] > points["g-one"]


@pytest.mark.parametrize("error_type", ["authentication", "unavailable", "malformed"])
@pytest.mark.asyncio
async def test_non_rate_provider_errors_never_fallback(routing_data, verified_settings, error_type):
    from zerocost_gateway.domain.errors import (
        ProviderAuthenticationError,
        ProviderResponseError,
        ProviderUnavailableError,
    )

    error = {
        "authentication": ProviderAuthenticationError,
        "unavailable": ProviderUnavailableError,
        "malformed": ProviderResponseError,
    }[error_type]()
    service, providers = setup_providers(routing_data, verified_settings, error)
    with pytest.raises(type(error)):
        await service.complete(request())
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0


@pytest.mark.asyncio
async def test_cancellation_does_not_trigger_fallback(routing_data, verified_settings):
    import asyncio
    import sqlite3

    class Waiting(FakeProvider):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()

        async def complete(self, req, target, credential):
            self.calls += 1
            self.started.set()
            await asyncio.Event().wait()

    service, providers = setup_providers(routing_data, verified_settings, None)
    providers["m-one"] = Waiting()
    task = asyncio.create_task(service.complete(request()))
    await providers["m-one"].started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert providers["o-one"].calls == 0
    with sqlite3.connect(verified_settings.quota_database) as conn:
        assert (
            conn.execute("SELECT state FROM reservations ORDER BY created DESC LIMIT 1").fetchone()[
                0
            ]
            == "UNKNOWN"
        )


@pytest.mark.asyncio
async def test_provider_cooldown_persists_into_new_service(routing_data, verified_settings):
    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["allow_rate_limit_fallback"] = False
    service, providers = setup_providers(data, verified_settings, ProviderRateLimitError(30))
    with pytest.raises(ProviderRateLimitError):
        await service.complete(request())
    replacement = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=service.registry,
        provider_factory=lambda target, model: providers[target.id],
    )
    response = await replacement.complete(request())
    assert response["model"] == "o-one"
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 1]


@pytest.mark.asyncio
async def test_monotonic_deadline_rechecked_before_dispatch(routing_data, verified_settings):
    import sqlite3

    from zerocost_gateway.domain.errors import RoutingBudgetError

    moments = iter([0.0, 0.0, 100.0])
    provider = FakeProvider()
    service = CompletionService(
        verified_settings,
        provider,
        lambda _: "synthetic",
        registry=reg(routing_data),
        monotonic=lambda: next(moments),
    )
    with pytest.raises(RoutingBudgetError):
        await service.complete(request())
    assert provider.calls == 0
    with sqlite3.connect(verified_settings.quota_database) as conn:
        assert conn.execute("SELECT state FROM reservations").fetchone()[0] == "RELEASED"


def test_candidate_evaluation_budget_and_unsupported_parameter(routing_data, verified_settings):
    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["max_candidate_evaluations"] = 1
    data["models"][0]["supported_parameters"] = ["max_tokens"]
    registry = reg(data)
    service = CompletionService(verified_settings, None, lambda _: "synthetic", registry=registry)
    planner = RoutingPlanner(
        verified_settings, registry, service._get_quota_manager(), service.routing_stats
    )
    req = CompletionRequest(
        model="auto-free",
        messages=[{"role": "user", "content": "Hi"}],
        temperature=0.1,
        max_tokens=16,
    )
    decision = planner.evaluate(registry.get_virtual_model("auto-free"), req, "budget")
    assert len(decision.evaluations) == 1
    assert decision.evaluations[0].exclusion_reasons == ("unsupported_capability",)
    assert not decision.ordered_candidates


@pytest.mark.asyncio
async def test_same_provider_credentials_never_used_for_rate_limit_fallback(
    routing_data, verified_settings
):
    data = copy.deepcopy(routing_data)
    data["virtual_models"][0]["target_ids"] = ["g-one", "g-two"]
    data["routing_profiles"][0]["independent_target_pairs"] = [["g-one", "g-two"]]
    providers = {"g-one": FakeProvider(error=ProviderRateLimitError()), "g-two": FakeProvider()}
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=reg(data),
        provider_factory=lambda target, model: providers[target.id],
    )
    with pytest.raises(ProviderRateLimitError):
        await service.complete(request())
    assert providers["g-one"].calls == 1 and providers["g-two"].calls == 0


@pytest.mark.asyncio
async def test_all_security_rejections_never_dispatch(routing_data, verified_settings):
    from zerocost_gateway.domain.errors import NoAuthorizedTargetError

    data = copy.deepcopy(routing_data)
    for evidence in data["verification_evidence"]:
        evidence["free_tier_verified"] = False
    provider = FakeProvider()
    service = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=reg(data)
    )
    with pytest.raises(NoAuthorizedTargetError):
        await service.complete(request())
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_model_output_bounds_are_capability_errors(routing_data, verified_settings):
    from zerocost_gateway.domain.errors import UnsupportedCapabilityError

    data = copy.deepcopy(routing_data)
    for model in data["models"]:
        model["maximum_output_tokens"] = 8
    provider = FakeProvider()
    service = CompletionService(
        verified_settings, provider, lambda _: "synthetic", registry=reg(data)
    )
    with pytest.raises(UnsupportedCapabilityError):
        await service.complete(request())
    assert provider.calls == 0


@pytest.mark.asyncio
async def test_authorization_is_rechecked_after_dispatch_lock_wait(
    routing_data, verified_settings, monkeypatch
):
    import sqlite3

    from zerocost_gateway.domain.errors import ZeroCostPolicyError

    settings = verified_settings.model_copy()
    provider = FakeProvider()
    service = CompletionService(
        settings, provider, lambda _: "synthetic", registry=reg(routing_data)
    )
    repo = service._get_quota_manager().repository
    original = repo.dispatch

    def dispatch_and_revoke(reservation, target_id=None, **kwargs):
        original(reservation, target_id, **kwargs)
        settings.live_inference_enabled = False

    monkeypatch.setattr(repo, "dispatch", dispatch_and_revoke)
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request())
    assert provider.calls == 0
    with sqlite3.connect(settings.quota_database) as conn:
        assert conn.execute("SELECT state FROM reservations").fetchone()[0] == "UNKNOWN"


@pytest.mark.asyncio
async def test_attempt_hard_limit_stops_after_two_rate_limits(routing_data, verified_settings):
    import sqlite3

    from zerocost_gateway.domain.errors import RoutingBudgetError

    data = copy.deepcopy(routing_data)
    data["routing_profiles"][0]["independent_target_pairs"] = [
        ["g-one", "m-one"],
        ["g-one", "o-one"],
        ["m-one", "o-one"],
    ]
    providers = {
        "g-one": FakeProvider(error=ProviderRateLimitError()),
        "m-one": FakeProvider(error=ProviderRateLimitError()),
        "o-one": FakeProvider(),
    }
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=reg(data),
        provider_factory=lambda target, model: providers[target.id],
    )
    with pytest.raises(RoutingBudgetError):
        await service.complete(request())
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [1, 1, 0]
    with sqlite3.connect(verified_settings.quota_database) as conn:
        records = conn.execute("SELECT id,request_id,state FROM reservations").fetchall()
    assert len(records) == 2 and len({row[0] for row in records}) == 2
    assert len({row[1] for row in records}) == 2 and {row[2] for row in records} == {"UNKNOWN"}


@pytest.mark.asyncio
async def test_expired_evidence_before_fallback_denies_second_dispatch(
    routing_data, verified_settings, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    import zerocost_gateway.security.guard as guard_module
    from zerocost_gateway.domain.errors import ZeroCostPolicyError

    actual_now = datetime.now(timezone.utc)
    data = copy.deepcopy(routing_data)
    data["verification_evidence"][3]["expires_at"] = (actual_now + timedelta(minutes=1)).isoformat()

    class MovingClock(datetime):
        offset = timedelta(0)

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + cls.offset

    class RateThenExpire(FakeProvider):
        async def complete(self, req, target, credential):
            self.calls += 1
            MovingClock.offset = timedelta(minutes=2)
            raise ProviderRateLimitError()

    monkeypatch.setattr(guard_module, "datetime", MovingClock)
    service, providers = setup_providers(data, verified_settings, None)
    providers["m-one"] = RateThenExpire()
    with pytest.raises(ZeroCostPolicyError):
        await service.complete(request())
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0


@pytest.mark.asyncio
async def test_http_excludes_highest_ranked_unauthorized_target(routing_data, verified_settings):
    import httpx

    from zerocost_gateway.main import create_app

    data = copy.deepcopy(routing_data)
    data["verification_evidence"][0]["free_tier_verified"] = False
    providers = {"g-one": FakeProvider(), "m-one": FakeProvider(), "o-one": FakeProvider()}
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic",
        registry=reg(data),
        provider_factory=lambda target, model: providers[target.id],
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "auto-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 200 and response.json()["model"] == "m-one"
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 0]


@pytest.mark.asyncio
async def test_http_permitted_fallback_uses_new_bound_reservation(routing_data, verified_settings):
    import sqlite3

    import httpx

    from zerocost_gateway.main import create_app

    service, providers = setup_providers(
        routing_data, verified_settings, ProviderRateLimitError(30)
    )
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "auto-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 200 and response.json()["model"] == "o-one"
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 1]
    with sqlite3.connect(verified_settings.quota_database) as conn:
        rows = conn.execute(
            "SELECT logical_request_id,request_id,target_id,state FROM reservations "
            "WHERE logical_request_id IS NOT NULL ORDER BY created"
        ).fetchall()
        assert (
            conn.execute("SELECT COUNT(*) FROM cooldowns WHERE scope_id='gemini-scope'").fetchone()[
                0
            ]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM target_cooldowns WHERE target_id='m-one'"
            ).fetchone()[0]
            == 1
        )
    assert len(rows) == 2 and rows[0][0] == rows[1][0]
    assert rows[0][1] != rows[1][1] and [row[2] for row in rows] == ["m-one", "o-one"]
    assert [row[3] for row in rows] == ["UNKNOWN", "COMMITTED"]


@pytest.mark.asyncio
async def test_http_expired_fallback_evidence_denies_second_dispatch(
    routing_data, verified_settings, monkeypatch
):
    from datetime import datetime, timedelta, timezone

    import httpx

    import zerocost_gateway.security.guard as guard_module
    from zerocost_gateway.main import create_app

    data = copy.deepcopy(routing_data)
    data["verification_evidence"][3]["expires_at"] = (
        datetime.now(timezone.utc) + timedelta(minutes=1)
    ).isoformat()

    class MovingClock(datetime):
        offset = timedelta(0)

        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + cls.offset

    class RateThenExpire(FakeProvider):
        async def complete(self, req, target, credential):
            self.calls += 1
            MovingClock.offset = timedelta(minutes=2)
            raise ProviderRateLimitError()

    monkeypatch.setattr(guard_module, "datetime", MovingClock)
    service, providers = setup_providers(data, verified_settings, None)
    providers["m-one"] = RateThenExpire()
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post(
            "/v1/chat/completions",
            headers={"Authorization": "Bearer gateway-test-secret"},
            json={
                "model": "auto-free",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == 403
    assert [providers[x].calls for x in ("g-one", "m-one", "o-one")] == [0, 1, 0]
