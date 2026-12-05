"""M08.1: process-local observability metrics (synthetic data, mocked upstream only)."""

import asyncio
import base64
import copy
import json
import math
import os
import re
import sqlite3
from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import SecretStr

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest, CompletionResult, TokenUsage
from zerocost_gateway.domain.errors import (
    ProviderRateLimitError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from zerocost_gateway.main import RequestMetrics, create_app
from zerocost_gateway.observability.metrics import BUCKETS, INVENTORY, Metrics
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.settings import Settings
from zerocost_gateway.storage.config import open_protected_store

GATEWAY_KEY = "gateway-test-secret"  # the verified_settings gateway key
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
PROMPT = "SYNTHETIC-METRICS-PROMPT-91c3: say something."
ANSWER = "SYNTHETIC-METRICS-ANSWER-27ad: observed text."
STORAGE_KEY = "zgk1_" + base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode()
SAMPLE = re.compile(r"^([a-z_]+)(?:\{(.*)\})? (\S+)$")


class Upstream:
    def __init__(self, content=ANSWER, usage=TokenUsage(5, 4, 9), error=None, delay=0.0):
        self.content, self.usage, self.error, self.delay = content, usage, error, delay
        self.calls = 0

    async def complete(self, request, target, credential):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return CompletionResult("chatcmpl-upstream", 1, self.content, "stop", self.usage)


def parse(text):
    """``{(name, frozenset(labels)): value}`` from the Prometheus text format."""
    samples = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = SAMPLE.match(line)
        assert match, line
        name, labels, value = match.groups()
        pairs = frozenset(re.findall(r'([a-z_]+)="([^"]*)"', labels or ""))
        samples[(name, pairs)] = float(value)
    return samples


def value(samples, name, **labels):
    return samples.get((name, frozenset(labels.items())), 0.0)


def scrape(client, auth=AUTH):
    response = client.get("/metrics", headers=auth)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    return parse(response.text)


def body(model="example-model", prompt=PROMPT, **extra):
    return {"model": model, "messages": [{"role": "user", "content": prompt}], **extra}


def live_client(settings, upstream=None, **service_options):
    upstream = upstream or Upstream()
    service = CompletionService(
        settings, upstream, lambda ref: "synthetic-secret", **service_options
    )
    return TestClient(create_app(settings, service)), upstream, service


def ledger(settings):
    path = Path(settings.quota_database)
    if not path.exists():
        return []
    with sqlite3.connect(path) as db:
        return [state for (state,) in db.execute("SELECT state FROM reservations ORDER BY created")]


def limited_policy(base, requests):
    limits = [
        {
            "id": f"legacy-{metric.lower()}",
            "scope_id": "legacy",
            "metric": metric,
            "capacity": capacity,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity in (("REQUESTS", requests), ("TOKENS", 1000000))
    ]
    path = base / "limited.yaml"
    path.write_text(yaml.safe_dump({"quota_limits": limits}))
    return str(path)


@pytest.fixture
def base(tmp_path):
    return Path(os.path.realpath(tmp_path))


def storage(base):
    return {
        "storage_enabled": True,
        "storage_database": str(base / "store" / "protected.sqlite3"),
        "storage_key": SecretStr(STORAGE_KEY),
    }


# --- collector unit behaviour -----------------------------------------------------------


def test_inventory_has_bounded_labels_and_documented_types():
    for name, (kind, help_text, labels) in INVENTORY.items():
        assert name.startswith("zerocost_") and kind in {"counter", "gauge", "histogram"}
        assert help_text and "\n" not in help_text
        for allowed in labels.values():
            assert allowed == "error_code" or (isinstance(allowed, tuple) and len(allowed) <= 16)


def test_unknown_label_values_become_other_and_undeclared_labels_are_isolated():
    metrics = Metrics("live")
    metrics.inc("zerocost_cache_lookups_total", outcome='evil"} 1\nzerocost_injected 1')
    metrics.inc("zerocost_gateway_errors_total", mode="live", code="arbitrary exception text")
    metrics.inc("zerocost_cache_lookups_total", outcome="hit", extra="label")  # undeclared
    metrics.inc("zerocost_cache_lookups_total", -1, outcome="hit")  # counters never decrease
    metrics.observe("zerocost_cache_lookup_duration_seconds", math.nan)
    samples = parse(metrics.render())
    assert value(samples, "zerocost_cache_lookups_total", outcome="other") == 1
    assert value(samples, "zerocost_gateway_errors_total", mode="live", code="other") == 1
    assert value(samples, "zerocost_cache_lookups_total", outcome="hit") == 0
    assert value(samples, "zerocost_metrics_errors_total") == 3
    text = metrics.render()
    assert "evil" not in text and "injected" not in text and "arbitrary" not in text


def test_histograms_use_fixed_buckets_and_keep_no_samples():
    metrics = Metrics("mock")
    for seconds in (0.001, 0.2, 7.0, 500.0, -3.0):
        metrics.observe("zerocost_cache_lookup_duration_seconds", seconds)
    for index in range(10000):
        metrics.observe("zerocost_cache_lookup_duration_seconds", index / 1000)
    (series,) = metrics.snapshot()["zerocost_cache_lookup_duration_seconds"].values()
    buckets, total, count = series
    assert len(buckets) == len(BUCKETS) and count == 10005
    samples = parse(metrics.render())
    name = "zerocost_cache_lookup_duration_seconds"
    assert value(samples, f"{name}_bucket", le="+Inf") == 10005
    # 0.001, -3.0 (clamped to 0) and 0.000 .. 0.005 from the loop
    assert value(samples, f"{name}_bucket", le="0.005") == 8
    assert value(samples, f"{name}_count") == 10005


def test_cardinality_is_bounded_whatever_the_input():
    metrics = Metrics("live")
    for index in range(5000):
        metrics.inc("zerocost_gateway_errors_total", mode=f"m{index}", code=f"code-{index}")
        metrics.inc("zerocost_provider_attempts_total", provider=f"p{index}", outcome=f"o{index}")
    snapshot = metrics.snapshot()
    assert len(snapshot["zerocost_gateway_errors_total"]) == 1
    assert len(snapshot["zerocost_provider_attempts_total"]) == 1


def test_collector_is_thread_safe():
    from concurrent.futures import ThreadPoolExecutor

    metrics = Metrics("live")

    def work(_):
        for _ in range(1000):
            metrics.inc("zerocost_quota_reservations_total")
            metrics.observe("zerocost_cache_lookup_duration_seconds", 0.01)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(work, range(8)))
    samples = parse(metrics.render())
    assert value(samples, "zerocost_quota_reservations_total") == 8000
    assert value(samples, "zerocost_cache_lookup_duration_seconds_count") == 8000


# --- endpoint and authentication -------------------------------------------------------


def test_metrics_endpoint_requires_the_gateway_key(verified_settings):
    client, _, _ = live_client(verified_settings)
    with client:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Basic x"}):
            response = client.get("/metrics", headers=headers)
            assert response.status_code == 401
            assert response.json()["error"]["code"] == "authentication_error"
            assert response.headers["www-authenticate"] == "Bearer"
        samples = scrape(client)
    assert value(samples, "zerocost_authentication_failures_total", endpoint="metrics") == 3
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="error") == 0


def test_scraping_is_not_an_llm_request_and_has_no_side_effects(verified_settings, monkeypatch):
    client, upstream, service = live_client(verified_settings)
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        before_ledger = ledger(verified_settings)

        def forbidden(*args, **kwargs):
            raise AssertionError("metrics touched a live dependency")

        monkeypatch.setattr(service, "resolver", forbidden)
        monkeypatch.setattr(service, "complete", forbidden)
        monkeypatch.setattr(service, "_get_quota_manager", forbidden)
        monkeypatch.setattr(service, "available_models", forbidden)
        for _ in range(3):
            samples = scrape(client)
    assert ledger(verified_settings) == before_ledger == ["COMMITTED"]
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="success") == 1
    assert upstream.calls == 1


def test_health_and_version_contracts_are_unchanged(verified_settings):
    client, _, _ = live_client(verified_settings)
    with client:
        assert client.get("/health").json() == {"status": "ok", "service": "zerocost-gateway"}
        assert set(client.get("/version").json()) == {"version"}


# --- live counters ------------------------------------------------------------------------


def test_successful_live_completion(verified_settings):
    client, upstream, _ = live_client(verified_settings)
    with client:
        assert client.post("/v1/chat/completions", headers=AUTH, json=body()).status_code == 200
        samples = scrape(client)
    expected = {
        ("zerocost_gateway_requests_total", (("mode", "live"), ("outcome", "success"))): 1,
        ("zerocost_gateway_responses_total", (("mode", "live"), ("status_class", "2xx"))): 1,
        ("zerocost_gateway_requests_in_flight", (("mode", "live"),)): 0,
        ("zerocost_provider_attempts_total", (("provider", "groq"), ("outcome", "success"))): 1,
        ("zerocost_quota_reservations_total", ()): 1,
        ("zerocost_quota_transitions_total", (("state", "DISPATCHED"),)): 1,
        ("zerocost_quota_transitions_total", (("state", "COMMITTED"),)): 1,
        ("zerocost_quota_transitions_total", (("state", "UNKNOWN"),)): 0,
        (
            "zerocost_provider_confirmed_tokens_total",
            (("provider", "groq"), ("kind", "prompt")),
        ): 5,
        (
            "zerocost_provider_confirmed_tokens_total",
            (("provider", "groq"), ("kind", "completion")),
        ): 4,
        ("zerocost_mock_completions_total", (("outcome", "success"),)): 0,
    }
    for (name, labels), number in expected.items():
        assert value(samples, name, **dict(labels)) == number, name
    duration = "zerocost_gateway_request_duration_seconds_count"
    assert value(samples, duration, mode="live", outcome="success") == 1
    attempt = "zerocost_provider_attempt_duration_seconds_count"
    assert value(samples, attempt, provider="groq", outcome="success") == 1
    assert upstream.calls == 1


@pytest.mark.parametrize(
    "error, outcome, code",
    [
        (ProviderUnavailableError(), "error", "provider_unavailable"),
        (ProviderRateLimitError(retry_after=5), "rate_limited", "provider_rate_limit"),
        (ProviderTimeoutError(), "timeout", "provider_timeout"),
    ],
)
def test_failed_live_completion_counts_unknown_not_committed(
    verified_settings, error, outcome, code
):
    client, upstream, _ = live_client(verified_settings, Upstream(error=error))
    with client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        samples = scrape(client)
    assert response.status_code == error.status
    assert value(samples, "zerocost_provider_attempts_total", provider="groq", outcome=outcome) == 1
    assert (
        value(samples, "zerocost_provider_attempts_total", provider="groq", outcome="success") == 0
    )
    assert value(samples, "zerocost_quota_transitions_total", state="UNKNOWN") == 1
    assert value(samples, "zerocost_quota_transitions_total", state="COMMITTED") == 0
    assert ledger(verified_settings) == ["UNKNOWN"]
    assert value(samples, "zerocost_gateway_errors_total", mode="live", code=code) == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="error") == 1
    tokens = "zerocost_provider_confirmed_tokens_total"
    assert value(samples, tokens, provider="groq", kind="prompt") == 0  # nothing confirmed


def test_locally_rejected_requests_make_no_provider_attempt(verified_settings, base):
    settings = verified_settings.model_copy(update={"quota_policy_file": limited_policy(base, 1)})
    client, upstream, _ = live_client(settings)
    with client:
        first = client.post("/v1/chat/completions", headers=AUTH, json=body())
        refused = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="again"))
        unknown = client.post("/v1/chat/completions", headers=AUTH, json=body("nope"))
        invalid = client.post("/v1/chat/completions", headers=AUTH, json={"model": 1})
        unauthenticated = client.post("/v1/chat/completions", json=body())
        samples = scrape(client)
    assert [r.status_code for r in (first, refused, unknown, invalid, unauthenticated)] == [
        200,
        429,
        404,
        400,
        401,
    ]
    assert upstream.calls == 1
    assert (
        value(samples, "zerocost_provider_attempts_total", provider="groq", outcome="success") == 1
    )
    assert value(samples, "zerocost_quota_reservations_total") == 1
    assert value(samples, "zerocost_quota_refusals_total", reason="quota_exhausted") == 1
    for code in ("local_quota_exhausted", "model_not_found", "invalid_request"):
        assert value(samples, "zerocost_gateway_errors_total", mode="live", code=code) == 1
    assert (
        value(samples, "zerocost_gateway_errors_total", mode="live", code="authentication_error")
        == 1
    )
    assert value(samples, "zerocost_authentication_failures_total", endpoint="completions") == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="error") == 4
    assert value(samples, "zerocost_gateway_responses_total", mode="live", status_class="4xx") == 4


def test_policy_refusal_reserves_nothing(verified_settings):
    settings = verified_settings.model_copy(update={"target_authorized": False})
    client, upstream, _ = live_client(settings)
    with client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        samples = scrape(client)
    assert response.status_code == 403 and upstream.calls == 0
    assert value(samples, "zerocost_quota_reservations_total") == 0
    assert sum(v for (n, _), v in samples.items() if n == "zerocost_provider_attempts_total") == 0


def fallback_registry(registry_data):
    data = copy.deepcopy(registry_data)
    for model in data["models"]:
        model["context_window"] = 4096
    data["routing_profiles"] = [
        {
            "id": "balanced",
            "strategy": "balanced",
            "allow_rate_limit_fallback": True,
            "independent_target_pairs": [["m-one", "o-one"]],
            "weights": {"priority": 1},
        }
    ]
    for target in data["targets"]:
        target["priority"] = {"m-one": 90, "o-one": 80}.get(target["id"], 10)
    data["virtual_models"] = [
        {
            "id": "auto-free",
            "routing_profile_id": "balanced",
            "target_ids": ["m-one", "o-one"],
            "enabled": True,
        }
    ]
    return Registry(GatewayConfig.model_validate(data))


def test_multiple_provider_attempts_for_one_request(registry_data, verified_settings):
    providers = {"m-one": FakeProvider(error=ProviderRateLimitError(30)), "o-one": FakeProvider()}
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-secret",
        registry=fallback_registry(registry_data),
        provider_factory=lambda target, model: providers[target.id],
    )
    with TestClient(create_app(verified_settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body("auto-free"))
        samples = scrape(client)
    assert response.status_code == 200 and response.json()["model"] == "o-one"
    attempts = "zerocost_provider_attempts_total"
    assert value(samples, attempts, provider="gemini", outcome="rate_limited") == 1
    assert value(samples, attempts, provider="openrouter", outcome="success") == 1
    assert value(samples, "zerocost_routing_fallback_attempts_total") == 1
    assert value(samples, "zerocost_quota_reservations_total") == 2
    assert value(samples, "zerocost_quota_transitions_total", state="UNKNOWN") == 1
    assert value(samples, "zerocost_quota_transitions_total", state="COMMITTED") == 1
    # One gateway request, two upstream attempts: no double counting.
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="success") == 1
    assert ledger(verified_settings) == ["UNKNOWN", "COMMITTED"]


# --- execution modes ---------------------------------------------------------------------


def test_mock_counts_synthetic_activity_only(base):
    settings = Settings(
        _env_file=None,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        quota_database=str(base / "never-created.sqlite3"),
    )
    with TestClient(create_app(settings)) as client:
        ok = client.post("/v1/chat/completions", headers=AUTH, json=body("mock-text"))
        limited = client.post("/v1/chat/completions", headers=AUTH, json=body("mock-rate-limit"))
        down = client.post("/v1/chat/completions", headers=AUTH, json=body("mock-unavailable"))
        samples = scrape(client)
        service = client.app.state.service
    assert (ok.status_code, limited.status_code, down.status_code) == (200, 429, 503)
    assert value(samples, "zerocost_mock_completions_total", outcome="success") == 1
    assert value(samples, "zerocost_mock_completions_total", outcome="scenario_error") == 2
    assert sum(v for (n, _), v in samples.items() if n.startswith("zerocost_provider_")) == 0
    assert sum(v for (n, _), v in samples.items() if n.startswith("zerocost_quota_")) == 0
    assert value(samples, "zerocost_gateway_requests_total", mode="mock", outcome="success") == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="mock", outcome="error") == 2
    assert not Path(settings.quota_database).exists() and service._quota_manager is None


def record_settings(verified_settings, base, **changes):
    values = {"execution_mode": "record", "recording_consent": True, **storage(base)}
    return verified_settings.model_copy(update={**values, **changes})


def test_recording_success_and_storage_failure(verified_settings, base, monkeypatch):
    settings = record_settings(verified_settings, base)
    service = CompletionService(
        settings, Upstream(), lambda ref: "x", store=open_protected_store(settings)
    )
    with TestClient(create_app(settings, service)) as client:
        recorded = client.post("/v1/chat/completions", headers=AUTH, json=body())
        duplicate = client.post("/v1/chat/completions", headers=AUTH, json=body())

        def broken(*args, **kwargs):
            from zerocost_gateway.storage.errors import StorageUnavailableError

            raise StorageUnavailableError("database")

        monkeypatch.setattr(service.store, "put", broken)
        failed = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="other"))
        samples = scrape(client)
    assert (recorded.status_code, duplicate.status_code, failed.status_code) == (200, 409, 200)
    assert value(samples, "zerocost_recordings_total", outcome="recorded") == 1
    assert value(samples, "zerocost_recordings_total", outcome="refused_duplicate") == 1
    assert value(samples, "zerocost_recordings_total", outcome="storage_unavailable") == 1
    assert (
        value(samples, "zerocost_provider_attempts_total", provider="groq", outcome="success") == 2
    )
    assert value(samples, "zerocost_gateway_requests_total", mode="record", outcome="success") == 2


def test_replay_hit_and_miss_without_provider_or_quota(verified_settings, base):
    settings = record_settings(verified_settings, base)
    service = CompletionService(
        settings, Upstream(), lambda ref: "x", store=open_protected_store(settings)
    )
    with TestClient(create_app(settings, service)) as client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
    replayer = Settings(
        _env_file=None,
        execution_mode="replay",
        gateway_api_key=SecretStr(GATEWAY_KEY),
        replay_aliases=("example-model",),
        quota_database=str(base / "replay-never-created.sqlite3"),
        **storage(base),
    )
    with TestClient(create_app(replayer)) as client:
        hit = client.post("/v1/chat/completions", headers=AUTH, json=body())
        miss = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="changed"))
        samples = scrape(client)
    assert (hit.status_code, miss.status_code) == (200, 404)
    assert value(samples, "zerocost_replay_lookups_total", outcome="hit") == 1
    assert value(samples, "zerocost_replay_lookups_total", outcome="not_found") == 1
    assert value(samples, "zerocost_replay_lookup_duration_seconds_count") == 2
    assert sum(v for (n, _), v in samples.items() if n.startswith("zerocost_provider_")) == 0
    assert sum(v for (n, _), v in samples.items() if n.startswith("zerocost_quota_")) == 0
    assert not Path(replayer.quota_database).exists()


def cache_client(verified_settings, base, upstream=None, **changes):
    settings = verified_settings.model_copy(
        update={"cache_enabled": True, "cache_consent": True, **storage(base), **changes}
    )
    upstream = upstream or Upstream()
    service = CompletionService(
        settings, upstream, lambda ref: "x", store=open_protected_store(settings)
    )
    return TestClient(create_app(settings, service)), upstream, settings


def test_cache_hit_miss_and_bypass(verified_settings, base):
    client, upstream, settings = cache_client(verified_settings, base)
    with client:
        miss = client.post("/v1/chat/completions", headers=AUTH, json=body())
        hit = client.post("/v1/chat/completions", headers=AUTH, json=body())
        # Streaming bypasses the cache; the legacy live path then refuses it, as before.
        bypass = client.post("/v1/chat/completions", headers=AUTH, json=body(stream=True))
        samples = scrape(client)
    assert miss.headers["x-zerocost-cache"] == "miss" and hit.headers["x-zerocost-cache"] == "hit"
    assert bypass.status_code == 400
    assert value(samples, "zerocost_cache_lookups_total", outcome="miss") == 1
    assert value(samples, "zerocost_cache_lookups_total", outcome="hit") == 1
    assert value(samples, "zerocost_cache_lookups_total", outcome="bypass") == 1
    assert value(samples, "zerocost_cache_writes_total", outcome="stored") == 1
    assert value(samples, "zerocost_cache_lookup_duration_seconds_count") == 2
    # The hit is not a provider attempt and does not contaminate upstream latency.
    attempts = "zerocost_provider_attempts_total"
    assert value(samples, attempts, provider="groq", outcome="success") == 1 == upstream.calls
    duration = "zerocost_provider_attempt_duration_seconds_count"
    assert value(samples, duration, provider="groq", outcome="success") == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="success") == 2


def test_cache_hit_on_exhausted_quota(verified_settings, base):
    client, upstream, _ = cache_client(
        verified_settings, base, quota_policy_file=limited_policy(base, 1)
    )
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        refused = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="new"))
        hit = client.post("/v1/chat/completions", headers=AUTH, json=body())
        samples = scrape(client)
    assert refused.status_code == 429 and hit.headers["x-zerocost-cache"] == "hit"
    assert value(samples, "zerocost_quota_refusals_total", reason="quota_exhausted") == 1
    assert value(samples, "zerocost_quota_reservations_total") == 1
    assert value(samples, "zerocost_cache_lookups_total", outcome="hit") == 1
    assert upstream.calls == 1


def test_cache_write_failure_is_counted(verified_settings, base, monkeypatch):
    client, _, _ = cache_client(verified_settings, base, storage_max_entry_bytes=1024)
    upstream_large = Upstream(content="x" * 4096)
    client.app.state.service.provider = upstream_large
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        samples = scrape(client)
    assert value(samples, "zerocost_cache_writes_total", outcome="payload_too_large") == 1


# --- latency, lifecycle and concurrency -----------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_requests_return_in_flight_to_zero(verified_settings):
    upstream = Upstream(delay=0.05)
    service = CompletionService(verified_settings, upstream, lambda ref: "x")
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        responses = await asyncio.gather(
            *(
                client.post("/v1/chat/completions", headers=AUTH, json=body(prompt=f"p{i}"))
                for i in range(12)
            )
        )
        metrics = parse((await client.get("/metrics", headers=AUTH)).text)
    assert all(r.status_code == 200 for r in responses) and upstream.calls == 12
    assert value(metrics, "zerocost_gateway_requests_in_flight", mode="live") == 0
    assert value(metrics, "zerocost_gateway_requests_total", mode="live", outcome="success") == 12
    assert value(metrics, "zerocost_quota_transitions_total", state="COMMITTED") == 12
    duration = "zerocost_provider_attempt_duration_seconds_sum"
    assert value(metrics, duration, provider="groq", outcome="success") >= 12 * 0.05


@pytest.mark.asyncio
async def test_in_flight_gauge_is_raised_during_a_request(verified_settings):
    gate = asyncio.Event()

    class Slow(Upstream):
        async def complete(self, request, target, credential):
            await gate.wait()
            return await super().complete(request, target, credential)

    service = CompletionService(verified_settings, Slow(), lambda ref: "x")
    app = create_app(verified_settings, service)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        pending = asyncio.create_task(
            client.post("/v1/chat/completions", headers=AUTH, json=body())
        )
        for _ in range(100):
            await asyncio.sleep(0.01)
            during = parse((await client.get("/metrics", headers=AUTH)).text)
            if value(during, "zerocost_gateway_requests_in_flight", mode="live") == 1:
                break
        assert value(during, "zerocost_gateway_requests_in_flight", mode="live") == 1
        gate.set()
        await pending
        after = parse((await client.get("/metrics", headers=AUTH)).text)
    assert value(after, "zerocost_gateway_requests_in_flight", mode="live") == 0


@pytest.mark.asyncio
async def test_cancelled_upstream_attempt_is_counted_once(verified_settings):
    upstream = Upstream(delay=5)
    service = CompletionService(verified_settings, upstream, lambda ref: "x")
    request = CompletionRequest.model_validate(body())
    task = asyncio.create_task(service.complete(request))
    while upstream.calls == 0:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    samples = parse(service.metrics.render())
    attempts = "zerocost_provider_attempts_total"
    assert value(samples, attempts, provider="groq", outcome="cancelled") == 1
    assert sum(v for (n, _), v in samples.items() if n == attempts) == 1
    assert value(samples, "zerocost_quota_transitions_total", state="UNKNOWN") == 1
    assert ledger(verified_settings) == ["UNKNOWN"]


async def drive(middleware, app_behaviour):
    """Run ``RequestMetrics`` around a synthetic ASGI app; returns the sent messages."""
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/v1/chat/completions", "method": "POST"}
    await RequestMetrics(app_behaviour, middleware)(scope, receive, send)
    return sent


@pytest.mark.asyncio
async def test_middleware_cancellation_and_interruption_are_terminal_once():
    metrics = Metrics("live")

    async def cancelled(scope, receive, send):
        raise asyncio.CancelledError

    async def interrupted(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"data: x\n\n", "more_body": True})
        raise OSError("client went away")

    async def failed(scope, receive, send):
        raise RuntimeError("bug")

    with pytest.raises(asyncio.CancelledError):
        await drive(metrics, cancelled)
    with pytest.raises(OSError):
        await drive(metrics, interrupted)
    with pytest.raises(RuntimeError):
        await drive(metrics, failed)
    samples = parse(metrics.render())
    total = "zerocost_gateway_requests_total"
    assert value(samples, total, mode="live", outcome="cancelled") == 1
    assert value(samples, total, mode="live", outcome="interrupted") == 1
    assert value(samples, total, mode="live", outcome="error") == 1
    assert value(samples, "zerocost_gateway_errors_total", mode="live", code="internal_error") == 1
    assert value(samples, "zerocost_gateway_requests_in_flight", mode="live") == 0
    assert "bug" not in metrics.render() and "client went away" not in metrics.render()


def chunk(delta, finish=None):
    return {
        "id": "chatcmpl-stream",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "private-upstream",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }


def event(obj):
    return b"data: " + json.dumps(obj).encode() + b"\n\n"


def stream_app(registry_data, settings, transport):
    model = registry_data["models"][-1]
    model["gateway_capabilities"] = {"text_generation": True, "streaming": True}
    model["upstream_capabilities"]["streaming"] = True
    registry = Registry(GatewayConfig.model_validate(registry_data))
    service = CompletionService(
        settings, None, lambda _: "synthetic", registry=registry, stream_transport=transport
    )
    return create_app(settings, service)


STREAM_BODY = {
    "model": "o-one",
    "messages": [{"role": "user", "content": "Hi"}],
    "max_tokens": 16,
    "stream": True,
}


@pytest.mark.asyncio
async def test_streaming_success_is_measured_to_the_end(registry_data, verified_settings):
    def respond(request):
        content = (
            event(chunk({"role": "assistant", "content": "Hi"}))
            + event(chunk({}, "stop"))
            + event(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "choices": [],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
                }
            )
            + b"data: [DONE]\n\n"
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=httpx.ByteStream(content)
        )

    app = stream_app(registry_data, verified_settings, httpx.MockTransport(respond))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/chat/completions", headers=AUTH, json=STREAM_BODY)
        samples = parse((await client.get("/metrics", headers=AUTH)).text)
    assert response.status_code == 200 and "[DONE]" in response.text
    assert value(samples, "zerocost_gateway_streams_total", mode="live", outcome="success") == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="success") == 1
    attempts = "zerocost_provider_attempts_total"
    assert value(samples, attempts, provider="openrouter", outcome="success") == 1
    assert value(samples, "zerocost_quota_transitions_total", state="COMMITTED") == 1
    tokens = "zerocost_provider_confirmed_tokens_total"
    assert value(samples, tokens, provider="openrouter", kind="prompt") == 30


@pytest.mark.asyncio
async def test_interrupted_upstream_stream_is_an_error_outcome(registry_data, verified_settings):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            raise httpx.ReadError("private upstream failure")

    def respond(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
        )

    app = stream_app(registry_data, verified_settings, httpx.MockTransport(respond))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        response = await client.post("/v1/chat/completions", headers=AUTH, json=STREAM_BODY)
        text = (await client.get("/metrics", headers=AUTH)).text
    samples = parse(text)
    assert response.status_code == 200 and "[DONE]" not in response.text
    assert value(samples, "zerocost_gateway_streams_total", mode="live", outcome="error") == 1
    assert value(samples, "zerocost_gateway_requests_total", mode="live", outcome="error") == 1
    assert value(samples, "zerocost_gateway_responses_total", mode="live", status_class="2xx") == 1
    assert value(samples, "zerocost_quota_transitions_total", state="UNKNOWN") == 1
    assert value(samples, "zerocost_quota_transitions_total", state="COMMITTED") == 0
    assert "private upstream failure" not in text and "partial" not in text


@pytest.mark.asyncio
async def test_client_disconnect_during_a_stream_is_interrupted(registry_data, verified_settings):
    release = asyncio.Event()

    class Slow(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "first"}))
            await release.wait()
            yield b"data: [DONE]\n\n"

    def respond(request):
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Slow())

    app = stream_app(registry_data, verified_settings, httpx.MockTransport(respond))
    metrics = app.state.metrics
    payload = json.dumps(STREAM_BODY).encode()
    messages = [{"type": "http.request", "body": payload, "more_body": False}]
    disconnected = asyncio.Event()

    async def receive():
        if messages:
            return messages.pop(0)
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body" and message.get("body"):
            disconnected.set()  # the client goes away after the first event

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/v1/chat/completions",
        "raw_path": b"/v1/chat/completions",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"authorization", f"Bearer {GATEWAY_KEY}".encode()),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 8000),
    }
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=10)
    finally:
        release.set()
    for _ in range(100):  # the stream task finishes its accounting in the background
        if ledger(verified_settings) and ledger(verified_settings)[0] != "DISPATCHED":
            break
        await asyncio.sleep(0.02)
    samples = parse(metrics.render())
    assert value(samples, "zerocost_gateway_streams_total", mode="live", outcome="interrupted") == 1
    assert value(samples, "zerocost_gateway_requests_in_flight", mode="live") == 0
    total = sum(v for (n, labels), v in samples.items() if n == "zerocost_gateway_requests_total")
    assert total == 1


# --- M08.1 final targeted checks: attempts and collector isolation --------------------------


def test_unexpected_provider_exception_is_one_error_attempt(verified_settings):
    client, upstream, _ = live_client(verified_settings, Upstream(error=RuntimeError("private")))
    with client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        samples = scrape(client)
    assert response.status_code == 503 and upstream.calls == 1
    attempts = "zerocost_provider_attempts_total"
    assert value(samples, attempts, provider="groq", outcome="error") == 1
    assert sum(v for (n, _), v in samples.items() if n == attempts) == 1
    assert ledger(verified_settings) == ["UNKNOWN"]


@pytest.mark.asyncio
async def test_interrupted_upstream_stream_is_one_failed_attempt(registry_data, verified_settings):
    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(chunk({"role": "assistant", "content": "partial"}))
            raise httpx.ReadError("private upstream failure")

    def respond(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Interrupted()
        )

    app = stream_app(registry_data, verified_settings, httpx.MockTransport(respond))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        await client.post("/v1/chat/completions", headers=AUTH, json=STREAM_BODY)
        samples = parse((await client.get("/metrics", headers=AUTH)).text)
    attempts = "zerocost_provider_attempts_total"
    assert sum(v for (n, _), v in samples.items() if n == attempts) == 1
    assert value(samples, attempts, provider="openrouter", outcome="success") == 0
    assert ledger(verified_settings) == ["UNKNOWN"]


def test_unused_routing_candidate_is_not_an_attempt(registry_data, verified_settings):
    providers = {"m-one": Upstream(), "o-one": Upstream()}
    service = CompletionService(
        verified_settings,
        None,
        lambda _: "synthetic-secret",
        registry=fallback_registry(registry_data),
        provider_factory=lambda target, model: providers[target.id],
    )
    with TestClient(create_app(verified_settings, service)) as client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body("auto-free"))
        samples = scrape(client)
    assert response.status_code == 200
    assert providers["m-one"].calls == 1 and providers["o-one"].calls == 0
    attempts = "zerocost_provider_attempts_total"
    assert sum(v for (n, _), v in samples.items() if n == attempts) == 1
    assert value(samples, "zerocost_routing_fallback_attempts_total") == 0
    assert value(samples, "zerocost_quota_reservations_total") == 1


def broken_labels(metrics):
    def fail(name, labels):
        raise RuntimeError("synthetic collector failure")

    metrics._key = fail


def test_collector_failure_is_counted_once_and_never_recursive():
    metrics = Metrics("live")
    broken_labels(metrics)
    metrics.inc("zerocost_quota_reservations_total")
    metrics.observe("zerocost_cache_lookup_duration_seconds", 0.1)
    metrics.provider_attempt("groq", "success", 0.1)  # inc fails, observe fails
    metrics.confirmed_usage("groq", object())  # no token attributes at all
    samples = parse(metrics.render())
    assert value(samples, "zerocost_metrics_errors_total") == 5
    assert "synthetic collector failure" not in metrics.render()


def test_in_flight_gauge_cannot_drift_when_label_updates_fail():
    metrics = Metrics("live")
    metrics.request_started()
    broken_labels(metrics)  # every labelled update fails from here on
    during = parse(metrics.render())
    metrics.request_finished("success", 200, None, 0.1)
    after = parse(metrics.render())
    assert value(during, "zerocost_gateway_requests_in_flight", mode="live") == 1
    assert value(after, "zerocost_gateway_requests_in_flight", mode="live") == 0
    assert value(after, "zerocost_metrics_errors_total") >= 1


@pytest.mark.parametrize("error", [None, ProviderTimeoutError(), RuntimeError("private")])
def test_collector_failure_never_prevents_quota_reconciliation(
    verified_settings, monkeypatch, error
):
    from zerocost_gateway.observability import metrics as module

    def fail(provider_id):
        raise RuntimeError("synthetic collector failure")

    client, upstream, service = live_client(verified_settings, Upstream(error=error))
    monkeypatch.setattr(module, "provider_family", fail)  # attempt and token observations
    with client:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body())
        broken_labels(service.metrics)
        second = client.post("/v1/chat/completions", headers=AUTH, json=body(prompt="again"))
        samples = parse(service.metrics.render())
    expected = 200 if error is None else 503 if isinstance(error, RuntimeError) else error.status
    assert response.status_code == second.status_code == expected
    assert upstream.calls == 2
    assert ledger(verified_settings) == ["COMMITTED" if error is None else "UNKNOWN"] * 2
    assert value(samples, "zerocost_metrics_errors_total") >= 2
    assert value(samples, "zerocost_gateway_requests_in_flight", mode="live") == 0


# --- security ------------------------------------------------------------------------------


def test_no_secret_prompt_identifier_or_path_is_exposed(verified_settings, base):
    client, _, settings = cache_client(verified_settings, base)
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        client.post("/v1/chat/completions", headers=AUTH, json=body("x" * 100))
        text = client.get("/metrics", headers=AUTH).text
    for forbidden in (
        PROMPT,
        ANSWER,
        GATEWAY_KEY,
        STORAGE_KEY,
        str(base),
        "example-model",
        "example-account",
        "example-credential",
        "TEST_PROVIDER_KEY",
        "gpt-oss",
        "legacy:",
        "x" * 100,
        "chatcmpl",
    ):
        assert forbidden not in text, forbidden


def test_hostile_input_cannot_grow_the_exposition(verified_settings):
    client, _, _ = live_client(verified_settings)
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body("model-0"))
        baseline = len(client.get("/metrics", headers=AUTH).text.splitlines())
        hostile = ['a"} 1\nzerocost_injected 1 #', "m" * 128, "ü", "../../etc", "{{x}}"]
        for index in range(200):
            alias = hostile[index % len(hostile)] + str(index)
            client.post("/v1/chat/completions", headers=AUTH, json=body(alias[:128]))
            client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {alias.encode('ascii', 'replace').decode()}"},
                json=body(),
            )
        text = client.get("/metrics", headers=AUTH).text
    assert len(text.splitlines()) <= baseline + 8  # only new fixed series (status, codes)
    assert "injected" not in text and "etc" not in text and "{{" not in text


def test_storage_is_not_modified_by_scraping(verified_settings, base):
    client, _, settings = cache_client(verified_settings, base)
    with client:
        client.post("/v1/chat/completions", headers=AUTH, json=body())
        paths = [Path(settings.storage_database + s) for s in ("", "-wal")]
        before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths if p.exists()]
        for _ in range(5):
            scrape(client)
        after = [(p.stat().st_mtime_ns, p.read_bytes()) for p in paths if p.exists()]
    assert before == after


def test_build_service_and_offline_metrics_open_no_live_database(base):
    settings = Settings(
        _env_file=None,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        quota_database=str(base / "never.sqlite3"),
    )
    service = build_service(settings)
    with TestClient(create_app(settings, service)) as client:
        scrape(client)
    assert service._quota_manager is None and not Path(settings.quota_database).exists()


# --- offline example ---------------------------------------------------------------------

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "metrics_offline.py"


def run_example(tmp_path, extra_env=None):
    import subprocess
    import sys

    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **(extra_env or {})}
    return subprocess.run(
        [sys.executable, str(EXAMPLE)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_offline_example_demonstrates_every_step(tmp_path):
    result = run_example(tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "metrics_offline: PASS" in result.stdout
    for step in range(1, 12):
        assert result.stdout.count(f"  ok  {step}. ") == 1
    assert sorted(os.listdir(tmp_path)) == []


def test_offline_example_refuses_any_zerocost_environment(tmp_path):
    result = run_example(tmp_path, {"ZEROCOST_GATEWAY_API_KEY": "x"})
    assert result.returncode != 0 and "Unset every ZEROCOST_" in result.stderr
