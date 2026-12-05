"""M07.4 offline demonstration: LIVE exact cache miss, hit, administration and deletion.

Everything runs with synthetic data: a synthetic gateway key, a throw-away storage key, a
synthetic quota policy (3 requests per hour), a synthetic legacy live target and a
counting in-process provider. The OpenAI SDK talks to the gateway through FastAPI's
in-process TestClient, so no socket is opened; sockets and DNS are blocked anyway. The
storage CLI runs as a child process with the same synthetic configuration.

    env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/exact_cache_offline.py

It refuses to run if any ZEROCOST_* variable is set, so the owner's real configuration,
keys and databases can never be picked up. All files live in a new temporary directory
that is removed at the end.
"""

import json
import os
import shutil
import socket
import sqlite3
import subprocess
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
ANSWER = "Synthetic cached answer: red."


class CountingProvider:
    """The simulated upstream: no network, deterministic text, real-looking usage."""

    def __init__(self):
        self.calls = 0

    async def complete(self, request, target, credential):
        from zerocost_gateway.domain.contracts import CompletionResult, TokenUsage

        self.calls += 1
        return CompletionResult("chatcmpl-demo", 1, ANSWER, "stop", TokenUsage(12, 6, 18))


def storage_key():
    from zerocost_gateway.storage.crypto import generate_master_key

    if not hasattr(storage_key, "value"):
        storage_key.value = generate_master_key()  # throw-away; never printed or stored
    return storage_key.value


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
        for metric, capacity in (("REQUESTS", 3), ("TOKENS", 100000))
    ]
    policy.write_text(json.dumps({"quota_limits": limits}))  # JSON is valid YAML
    return Settings(
        _env_file=None,
        execution_mode="live",
        live_inference_enabled=True,
        cache_enabled=True,
        cache_consent=True,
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
        storage_enabled=True,
        storage_database=str(work / "storage" / "protected.sqlite3"),
        storage_key=SecretStr(storage_key()),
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
    with sqlite3.connect(path) as db:
        return [state for (state,) in db.execute("SELECT state FROM reservations")]


def admin(settings, *argv):
    """The storage CLI in a child process, configured only through its environment."""
    env = {
        "PATH": "/usr/bin:/bin",
        "ZEROCOST_STORAGE_ENABLED": "true",
        "ZEROCOST_STORAGE_DATABASE": settings.storage_database,
        "ZEROCOST_STORAGE_KEY": storage_key(),
        "ZEROCOST_QUOTA_DATABASE": settings.quota_database,
        "ZEROCOST_GATEWAY_API_KEY": GATEWAY_KEY,
    }
    result = subprocess.run(
        [sys.executable, "-m", "zerocost_gateway.storage.admin", *argv],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise SystemExit(f"exact_cache_offline: FAIL (storage admin {argv[0]})")
    return json.loads(result.stdout), result.stdout


def check(condition, label):
    if not condition:
        raise SystemExit(f"exact_cache_offline: FAIL ({label})")
    print(f"  ok  {label}")


def main():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        raise SystemExit("Unset every ZEROCOST_* variable first (run with env -i).")
    block_network()
    from openai import RateLimitError

    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.main import create_app
    from zerocost_gateway.storage.config import open_protected_store

    work = Path(os.path.realpath(tempfile.mkdtemp(prefix="zcgw-exact-cache-")))
    try:
        settings = live_settings(work)
        provider = CountingProvider()
        service = CompletionService(
            settings,
            provider,
            lambda reference: "synthetic-provider-credential",
            store=open_protected_store(settings),
        )
        client = openai_client(create_app(settings, service))

        print("LIVE with the opt-in exact cache (synthetic target, simulated upstream)")
        raw = ask(client)
        first = raw.parse()
        check(raw.headers.get("x-zerocost-cache") == "miss", "1. first request is a miss")
        check(provider.calls == 1, "2. exactly one simulated upstream invocation")
        check(reservations(settings.quota_database) == ["COMMITTED"], "3. COMMITTED accounting")
        check(
            raw.headers.get("x-zerocost-cache-write") == "stored"
            and service.store.stats()["entries"]["exact_cache"] == 1,
            "4. one protected cache entry",
        )
        check(first.usage is not None and first.usage.total_tokens == 18, "   live usage")

        raw = ask(client)
        hit = raw.parse()
        check(raw.headers.get("x-zerocost-cache") == "hit", "5. identical request is a hit")
        check(hit.choices[0].message.content == ANSWER, "   same stored text")
        check(provider.calls == 1, "6. no new upstream call")
        check(reservations(settings.quota_database) == ["COMMITTED"], "7. no new reservation")
        check(hit.usage is None, "8. usage is null on a hit")
        check(hit.system_fingerprint == "zerocost-cache-v1", "   cache fingerprint")

        raw = ask(client, PROMPT + " (modified)")
        check(
            raw.headers.get("x-zerocost-cache") == "miss" and provider.calls == 2,
            "9. a changed request misses (and goes live)",
        )

        listing, text = admin(settings, "list", "--category", "exact_cache")
        check(
            listing["count"] == 2
            and ANSWER not in text
            and PROMPT not in text
            and all("fingerprint" not in entry for entry in listing["entries"]),
            "10. the storage CLI lists metadata only",
        )
        # Entry ids are random and say nothing about the request, so delete every listed
        # entry (one by one, by id and category) to be sure the original prompt is gone.
        deleted = []
        for entry in listing["entries"]:
            deletion, _ = admin(
                settings, "delete", "--category", "exact_cache", "--entry-id", entry["entry_id"]
            )
            deleted.append(deletion["deleted"])
        check(
            deleted == [1] * listing["count"],
            f"11. {len(deleted)} entries deleted individually by id and category",
        )
        remaining, _ = admin(settings, "list", "--category", "exact_cache")
        check(remaining["count"] == 0, "    no cache entry remains")

        raw = ask(client)
        check(
            raw.headers.get("x-zerocost-cache") == "miss" and provider.calls == 3,
            "12. after deletion, the lookup misses and goes live again",
        )

        print("Quota exhausted (3 requests per hour, all used)")
        try:
            ask(client, PROMPT + " (another)")
            check(False, "13. a new request is refused by the exhausted quota")
        except RateLimitError:
            check(provider.calls == 3, "13. a new request is refused by the exhausted quota")
        raw = ask(client)
        check(
            raw.headers.get("x-zerocost-cache") == "hit" and provider.calls == 3,
            "14. the cached request is still served while quota is exhausted",
        )
        check(len(reservations(settings.quota_database)) == 3, "    no reservation for hits")
        print("exact_cache_offline: PASS")
    finally:
        shutil.rmtree(work)  # only the directory this run created


if __name__ == "__main__":
    sys.exit(main())
