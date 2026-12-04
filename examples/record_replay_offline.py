"""M07.3 offline demonstration: RECORD once, restart in REPLAY, replay offline.

Everything runs in this process with synthetic data: a synthetic gateway key, a
throw-away storage key, a synthetic quota policy, a synthetic legacy live target and a
counting in-process provider. The OpenAI SDK talks to the gateway through FastAPI's
in-process TestClient, so no socket is opened; sockets and DNS are blocked anyway.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/record_replay_offline.py

It refuses to run if any ZEROCOST_* variable is set, so the owner's real configuration,
keys and databases can never be picked up. All files live in a new temporary directory
that is removed at the end.
"""

import json
import os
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
ALIAS = "demo-model"
PROMPT = "Synthetic demo prompt: name one primary colour."
RECORDED_TEXT = "Synthetic recorded answer: blue."


class CountingProvider:
    """The simulated upstream: no network, deterministic text, real-looking usage."""

    def __init__(self):
        self.calls = 0

    async def complete(self, request, target, credential):
        from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage

        self.calls += 1
        return CompletionResult("chatcmpl-demo", 1, RECORDED_TEXT, "stop", TokenUsage(12, 6, 18))


def live_settings(work):
    from pydantic import SecretStr

    from zerocost_gateway.settings import Settings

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
    return Settings(
        _env_file=None,
        execution_mode="record",
        recording_consent=True,
        live_inference_enabled=True,
        gateway_api_key=SecretStr(GATEWAY_KEY),
        public_model=ALIAS,
        provider_id="groq",
        provider_model="groq/openai/gpt-oss-20b",
        account_id="demo-account",
        credential_id="demo-credential",
        credential_env="SYNTHETIC_DEMO_PROVIDER_KEY",
        target_authorized=True,
        model_approved=True,
        legacy_pricing_verified=True,
        legacy_context_window=4096,
        legacy_verified_account_id="demo-account",
        legacy_verified_credential_id="demo-credential",
        legacy_verified_provider_model="groq/openai/gpt-oss-20b",
        verification_source="provider_verified",
        account_eligibility="verified",
        billing_policy="free_only",
        billing_protection="verified",
        owner_evidence_reference="synthetic-demo-evidence-only",
        verification_reference="https://console.groq.com/docs/rate-limits",
        verified_at=now - timedelta(minutes=5),
        verification_expires_at=now + timedelta(hours=1),
        quota_policy_file=str(policy),
        quota_database=str(work / "quotas.sqlite3"),
        quota_scope_ids=("demo-scope",),
        quota_scopes_verified=True,
        **storage_values(work),
    )


def storage_values(work):
    from pydantic import SecretStr

    from zerocost_gateway.storage.crypto import generate_master_key

    if not hasattr(storage_values, "key"):
        storage_values.key = generate_master_key()  # throw-away; never printed or stored
    return {
        "storage_enabled": True,
        "storage_database": str(work / "storage" / "protected.sqlite3"),
        "storage_key": SecretStr(storage_values.key),
    }


def replay_settings(work):
    from pydantic import SecretStr

    from zerocost_gateway.settings import Settings

    return Settings(
        _env_file=None,
        execution_mode="replay",
        gateway_api_key=SecretStr(GATEWAY_KEY),
        replay_aliases=(ALIAS,),
        quota_database=str(work / "replay-quotas-never-created.sqlite3"),
        **storage_values(work),
    )


def openai_client(app):
    from fastapi.testclient import TestClient
    from openai import OpenAI

    return OpenAI(
        api_key=GATEWAY_KEY,
        base_url="http://testserver/v1",
        http_client=TestClient(app),
        max_retries=0,  # never retry automatically
    )


def ask(client, prompt=PROMPT):
    return client.chat.completions.with_raw_response.create(
        model=ALIAS, messages=[{"role": "user", "content": prompt}], max_tokens=32
    )


def reservations(path):
    if not Path(path).exists():
        return []
    with sqlite3.connect(path) as db:
        return [state for (state,) in db.execute("SELECT state FROM reservations")]


def check(condition, label):
    if not condition:
        raise SystemExit(f"record_replay_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from openai import NotFoundError

    from zerocost_gateway.core.service import CompletionService, build_service
    from zerocost_gateway.main import create_app
    from zerocost_gateway.storage.config import open_protected_store

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-record-replay-")))
    try:
        print("RECORD (synthetic live target, simulated upstream)")
        recorder = live_settings(work)
        provider = CountingProvider()
        service = CompletionService(
            recorder,
            provider,
            lambda reference: "synthetic-provider-credential",
            store=open_protected_store(recorder),
        )
        raw = ask(openai_client(create_app(recorder, service)))
        completion = raw.parse()
        check(completion.choices[0].message.content == RECORDED_TEXT, "1. RECORD request served")
        check(provider.calls == 1, "2. exactly one simulated upstream invocation")
        check(reservations(recorder.quota_database) == ["COMMITTED"], "3. COMMITTED accounting")
        check(raw.headers.get("x-zerocost-recording") == "recorded", "4. one protected recording")
        check(service.store.stats()["entries"]["recording"] == 1, "   store holds 1 recording")
        check("x-zerocost-synthetic" not in raw.headers, "   RECORD output is not synthetic")

        print("REPLAY (restarted gateway, offline)")
        replayer = replay_settings(work)
        replay_service = build_service(replayer)
        check(
            replay_service.provider is None and replay_service.registry is None,
            "5. restarted in REPLAY without provider or registry",
        )
        client = openai_client(create_app(replayer, replay_service))
        raw = ask(client)
        replayed = raw.parse()
        check(replayed.choices[0].message.content == RECORDED_TEXT, "6. identical request replayed")
        check(raw.headers.get("x-zerocost-synthetic") == "replay", "   marked as a replay")
        check(replayed.usage is None, "   no historical usage reported as new usage")
        check(replayed.system_fingerprint == "zerocost-replay-v1", "   replay fingerprint")
        check(not replayer.credential_env, "7. no provider credential configured")
        check(provider.calls == 1, "8. zero upstream calls during replay")
        check(
            not Path(replayer.quota_database).exists()
            and reservations(recorder.quota_database) == ["COMMITTED"],
            "9. zero live quota reservations during replay",
        )
        try:
            ask(client, PROMPT + " (modified)")
            check(False, "10. modified request misses")
        except NotFoundError as error:
            code = error.response.json()["error"]["code"]
            check(code == "replay_not_found", "10. modified request: explicit replay_not_found")
        print("record_replay_offline: PASS")
    finally:
        shutil.rmtree(work)  # only the directory this run created


if __name__ == "__main__":
    sys.exit(main())
