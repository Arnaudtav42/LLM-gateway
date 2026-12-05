"""M08.1 offline demonstration: authenticated, process-local gateway metrics.

Separate in-process gateway instances, one per trusted execution mode (there is no runtime
mode switching): MOCK, LIVE with the exact cache against a counting in-process provider,
RECORD, then REPLAY. Synthetic gateway key, throw-away storage key, synthetic quota
policy, temporary databases; the HTTP client is FastAPI's in-process TestClient, and
sockets and DNS are blocked.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/metrics_offline.py

It refuses to run if any ZEROCOST_* variable is set. All files live in a new temporary
directory that is removed at the end.
"""

import json
import os
import re
import shutil
import socket
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def block_network():
    def forbidden(*args, **kwargs):
        raise RuntimeError("network access is not allowed in this offline demonstration")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    socket.getaddrinfo = forbidden


GATEWAY_KEY = "synthetic-demo-gateway-key"
AUTH = {"Authorization": f"Bearer {GATEWAY_KEY}"}
ALIAS = "demo-model"
PROMPT = "SYNTHETIC-DEMO-PROMPT: name one primary colour."
ANSWER = "SYNTHETIC-DEMO-ANSWER: green."
SAMPLE = re.compile(r"^([a-z_]+)(?:\{(.*)\})? (\S+)$")


class CountingProvider:
    def __init__(self):
        self.calls = 0

    async def complete(self, request, target, credential):
        from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage

        self.calls += 1
        return CompletionResult("chatcmpl-demo", 1, ANSWER, "stop", TokenUsage(12, 6, 18))


def storage(work):
    from pydantic import SecretStr

    from zerocost_gateway.storage.crypto import generate_master_key

    if not hasattr(storage, "key"):
        storage.key = generate_master_key()  # throw-away; never printed or stored
    return {
        "storage_enabled": True,
        "storage_database": str(work / "storage" / "protected.sqlite3"),
        "storage_key": SecretStr(storage.key),
    }


def live_values(work, quota_name):
    now = datetime.now(timezone.utc)
    policy = work / "quota-policy.yaml"
    limits = [
        {
            "id": f"demo-{metric.lower()}",
            "scope_id": "demo-scope",
            "metric": metric,
            "capacity": capacity,
            "window": {"type": "rolling", "duration_seconds": 3600},
            "accounting_basis": "actual",
            "source": "local",
            "allow_estimates": metric == "TOKENS",
            "enabled": True,
        }
        for metric, capacity in (("REQUESTS", 10), ("TOKENS", 100000))
    ]
    policy.write_text(json.dumps({"quota_limits": limits}))  # JSON is valid YAML
    return {
        "live_inference_enabled": True,
        "public_model": ALIAS,
        "provider_id": "groq",
        "provider_model": "groq/openai/gpt-oss-20b",
        "account_id": "demo-account",
        "credential_id": "demo-credential",
        "credential_env": "SYNTHETIC_DEMO_PROVIDER_KEY",
        "target_authorized": True,
        "model_approved": True,
        "legacy_pricing_verified": True,
        "legacy_context_window": 4096,
        "legacy_verified_account_id": "demo-account",
        "legacy_verified_credential_id": "demo-credential",
        "legacy_verified_provider_model": "groq/openai/gpt-oss-20b",
        "verification_source": "provider_verified",
        "account_eligibility": "verified",
        "billing_policy": "free_only",
        "billing_protection": "verified",
        "owner_evidence_reference": "synthetic-demo-evidence-only",
        "verification_reference": "https://console.groq.com/docs/rate-limits",
        "verified_at": now - timedelta(minutes=5),
        "verification_expires_at": now + timedelta(hours=1),
        "quota_policy_file": str(policy),
        "quota_database": str(work / quota_name),
        "quota_scope_ids": ("demo-scope",),
        "quota_scopes_verified": True,
    }


def settings(**values):
    from pydantic import SecretStr

    from zerocost_gateway.settings import Settings

    return Settings(_env_file=None, gateway_api_key=SecretStr(GATEWAY_KEY), **values)


def client_for(config, service=None):
    from fastapi.testclient import TestClient

    from zerocost_gateway.main import create_app

    return TestClient(create_app(config, service))


def ask(client, model=ALIAS, prompt=PROMPT):
    return client.post(
        "/v1/chat/completions",
        headers=AUTH,
        json={"model": model, "messages": [{"role": "user", "content": prompt}], "max_tokens": 32},
    )


def metrics(client):
    response = client.get("/metrics", headers=AUTH)
    if response.status_code != 200:
        raise SystemExit("metrics_offline: FAIL (metrics endpoint)")
    samples = {}
    for line in response.text.splitlines():
        match = SAMPLE.match(line)
        if match:
            name, labels, value = match.groups()
            key = (name, frozenset(re.findall(r'([a-z_]+)="([^"]*)"', labels or "")))
            samples[key] = float(value)
    return samples, response.text


def value(samples, name, **labels):
    return samples.get((name, frozenset(labels.items())), 0.0)


def family(samples, prefix):
    return sum(v for (name, _), v in samples.items() if name.startswith(prefix))


def reservations(path):
    with sqlite3.connect(path) as db:
        return [state for (state,) in db.execute("SELECT state FROM reservations")]


def check(condition, label):
    if not condition:
        raise SystemExit(f"metrics_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.storage.config import open_protected_store

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-metrics-")))
    texts = []
    try:
        print("MOCK gateway (offline)")
        mock = settings(quota_database=str(work / "mock-never-created.sqlite3"))
        with client_for(mock) as client:
            initial, _ = metrics(client)
            check(
                family(initial, "zerocost_gateway_requests_total") == 0
                and family(initial, "zerocost_provider_") == 0,
                "1. initial snapshot: no request, no provider activity",
            )
            ok = ask(client, "mock-text")
            samples, _ = metrics(client)
            check(
                ok.status_code == 200
                and value(samples, "zerocost_mock_completions_total", outcome="success") == 1,
                "2. mock completion counted as synthetic",
            )
            failed = ask(client, "mock-unavailable")
            samples, text = metrics(client)
            texts.append(text)
            check(
                failed.status_code == 503
                and value(samples, "zerocost_mock_completions_total", outcome="scenario_error") == 1
                and family(samples, "zerocost_provider_") == 0,
                "3. synthetic error, never a provider failure",
            )
        check(not Path(mock.quota_database).exists(), "   MOCK opened no quota database")

        print("LIVE gateway with the exact cache (synthetic target, simulated upstream)")
        live = settings(
            execution_mode="live",
            cache_enabled=True,
            cache_consent=True,
            **live_values(work, "live-quotas.sqlite3"),
            **storage(work),
        )
        provider = CountingProvider()
        service = CompletionService(
            live, provider, lambda ref: "synthetic-credential", store=open_protected_store(live)
        )
        with client_for(live, service) as client:
            first = ask(client)
            samples, _ = metrics(client)
            check(first.status_code == 200, "4. simulated live completion")
            check(
                provider.calls == 1
                and value(
                    samples, "zerocost_provider_attempts_total", provider="groq", outcome="success"
                )
                == 1,
                "5. exactly one simulated upstream attempt",
            )
            check(
                reservations(live.quota_database) == ["COMMITTED"]
                and value(samples, "zerocost_quota_transitions_total", state="COMMITTED") == 1,
                "6. COMMITTED accounting (ledger and transition counter agree)",
            )
            hit = ask(client)
            samples, text = metrics(client)
            texts.append(text)
            check(
                hit.headers.get("x-zerocost-cache") == "hit"
                and value(samples, "zerocost_cache_lookups_total", outcome="hit") == 1
                and family(samples, "zerocost_provider_attempts_total") == 1
                and provider.calls == 1,
                "7. cache hit without an additional provider attempt",
            )
            live_samples = samples

        print("RECORD then REPLAY (separate gateways)")
        recorder = settings(
            execution_mode="record",
            recording_consent=True,
            **{**live_values(work, "record-quotas.sqlite3"), **storage(work)},
        )
        record_service = CompletionService(
            recorder,
            CountingProvider(),
            lambda ref: "synthetic-credential",
            store=open_protected_store(recorder),
        )
        with client_for(recorder, record_service) as client:
            ask(client, prompt=PROMPT + " (recorded)")
        replayer = settings(
            execution_mode="replay",
            replay_aliases=(ALIAS,),
            quota_database=str(work / "replay-never-created.sqlite3"),
            **storage(work),
        )
        with client_for(replayer) as client:
            replayed = ask(client, prompt=PROMPT + " (recorded)")
            unauthenticated = client.get("/metrics")
            wrong = client.get("/metrics", headers={"Authorization": "Bearer wrong"})
            samples, text = metrics(client)
            texts.append(text)
        check(
            replayed.status_code == 200
            and value(samples, "zerocost_replay_lookups_total", outcome="hit") == 1
            and family(samples, "zerocost_quota_") == 0
            and family(samples, "zerocost_provider_") == 0
            and not Path(replayer.quota_database).exists(),
            "8. replay hit without quota reservation or provider attempt",
        )
        check(
            unauthenticated.status_code == 401
            and wrong.status_code == 401
            and value(samples, "zerocost_authentication_failures_total", endpoint="metrics") == 2,
            "9. metrics require the gateway key (401 otherwise)",
        )
        secrets = (PROMPT, ANSWER, GATEWAY_KEY, storage.key, str(work), ALIAS, "demo-account")
        check(
            not any(secret in text for text in texts for secret in secrets),
            "10. no prompt, answer, key, alias, account or path in the metrics",
        )
        check(
            value(live_samples, "zerocost_gateway_requests_in_flight", mode="live") == 0
            and value(samples, "zerocost_gateway_requests_in_flight", mode="replay") == 0,
            "11. in-flight requests back to zero",
        )
        print("metrics_offline: PASS")
    finally:
        shutil.rmtree(work)  # only the directory this run created


if __name__ == "__main__":
    sys.exit(main())
