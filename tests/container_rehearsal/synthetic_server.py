"""H04 instrumented gateway server: TEST-ONLY, synthetic upstreams, never used live.

It runs only in the test-only image built by ``Dockerfile.synthetic`` on top of the
unchanged production image, in a container started with ``--network none``. It serves the
REAL gateway application (``create_app`` with ``local_development=True``) on 127.0.0.1:8000
exactly like ``zerocost_gateway.local_server``: same runtime check, same owner-attested
loopback rule, same registry, quota ledger, credential resolver and dispatch path. Only the
provider transports are replaced by an in-process ``httpx.MockTransport`` that answers from
fixed synthetic scripts, so no request can leave the container.

The scenario is selected by a ``[h04:<name>]`` tag in the first user message. Each upstream
request is logged as one sanitized JSON line (provider, scenario, turn and whether the
expected synthetic credential arrived), never the credential or any body.
"""

import hashlib
import json
import os
import re
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
import yaml  # noqa: E402
from agent_harness.upstream import ScriptedModel, Turn, final, loop_script, tool_turn  # noqa: E402

from zerocost_gateway.config.registry import GatewayConfig  # noqa: E402

HERE = Path(__file__).resolve().parent
TAG = re.compile(r"\[h04:([a-z0-9_]+)\]")
HOSTS = {"api.groq.com": "groq", "openrouter.ai": "openrouter"}
CREDENTIAL_ENV = {
    "groq": "ZC_H04_GROQ",
    "gemini": "ZC_H04_GEMINI",
    "openrouter": "ZC_H04_OPENROUTER",
}


def rec(n):
    return json.dumps({"record_id": f"rec-{n:03d}"}, separators=(",", ":"))


NESTED = {"site": {"name": "gamma", "code": "G-3"}, "note": None, "records": ["rec-002"]}
FINDINGS = {"sites": ["beta", "gamma"], "summary": "Two synthetic records reviewed."}
SCRIPTS = {
    "text": [final("Synthetic text answer.")],
    "loop3": loop_script(3),
    "loop20": loop_script(20),
    "multi": [tool_turn(("lookup_record", rec(1)), ("lookup_record", rec(2))), final("Two.")],
    "nested": [final(json.dumps(NESTED))],
    "json_after": [tool_turn(("lookup_record", rec(2))), final(json.dumps({"site": "gamma"}))],
    "gloop5": loop_script(5),
    "tamper": loop_script(3),
    "lc": loop_script(3) + [final(json.dumps(FINDINGS))],
    "lg": loop_script(3),
    "pin": loop_script(3),
    "quota": loop_script(6),
    "hang": [Turn(fault="hang")],
    "after_restart": [final("Synthetic answer after restart.")],
}

# Rehearsal overlay (documented in the H04 report): per-minute caps are raised so that the
# 20-turn loop and the other scenarios fit; the concurrency caps and the Gemini
# continuation guard (240 per 1800 s) stay as configured; OpenRouter gets a 3-request cap
# so that the quota-exhaustion scenario is reached deterministically.
OVERLAY = {
    "agent-groq-requests-minute": 500,
    "agent-groq-tokens-minute": 5_000_000,
    "agent-groq-tokens-day": 5_000_000,
    "agent-gemini-requests-minute": 500,
    "agent-gemini-tokens-day": 5_000_000,
    "agent-openrouter-requests-day": 3,
    "agent-openrouter-tokens-day": 5_000_000,
}


GROQ_MODEL = "groq/openai/gpt-oss-20b"


def log(**fields):
    print(json.dumps(fields, sort_keys=True), flush=True)


def first_user_text(body):
    if "contents" in body:
        for item in body["contents"]:
            if item.get("role") == "user":
                return " ".join(p.get("text", "") for p in item.get("parts", []))
        return ""
    for message in body.get("messages", []):
        if message.get("role") == "user":
            content = message.get("content")
            if isinstance(content, list):
                return " ".join(b.get("text", "") for b in content if isinstance(b, dict))
            return content or ""
    return ""


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Upstreams:
    """One scripted model per (provider, scenario), chosen by host and tag."""

    def __init__(self):
        self.models = {}
        self.expected = {p: digest(os.environ.get(v, "")) for p, v in CREDENTIAL_ENV.items()}

    def provider(self, request):
        if request.url.host.startswith("generativelanguage"):
            return "gemini"
        return HOSTS.get(request.url.host)

    def credential_ok(self, provider, request):
        if provider == "gemini":
            supplied = request.headers.get("x-goog-api-key", "")
        else:
            supplied = request.headers.get("authorization", "").removeprefix("Bearer ")
        return digest(supplied) == self.expected[provider]

    async def __call__(self, request):
        provider = self.provider(request)
        body = json.loads(request.content)
        match = TAG.search(first_user_text(body))
        if provider is None or match is None or match.group(1) not in SCRIPTS:
            log(upstream="refused", reason="unknown_scenario_or_host")
            return httpx.Response(404, json={"error": {"message": "synthetic"}})
        scenario = match.group(1)
        key = (provider, scenario)
        if key not in self.models:
            wire = "gemini" if provider == "gemini" else "openai"
            self.models[key] = ScriptedModel(SCRIPTS[scenario], wire=wire)
        model = self.models[key]
        log(
            upstream=provider,
            scenario=scenario,
            turn=model.turn_index(body) + 1,
            credential_ok=self.credential_ok(provider, request),
        )
        return await model(request)

    def transport(self):
        return httpx.MockTransport(self)


def overlay(path):
    """The rehearsal registry: the mounted synthetic registry plus the H05 candidates and the
    rehearsal overlay. Written to the tmpfs and used by EVERY service in this process:
    importing ``zerocost_gateway.main`` already builds one service from
    ``ZEROCOST_REGISTRY_FILE`` (its module-level ``app``)."""
    data = yaml.safe_load(Path(path).read_text())
    candidates = yaml.safe_load((HERE / "agent.h05-candidates.example.yaml").read_text())
    models = {m["id"]: m for m in data["models"]}
    for candidate in candidates["candidates"]:
        models[candidate["id"]].update(
            {k: v for k, v in candidate.items() if k not in {"id", "stage"}}
        )
    for model in data["models"]:
        # LiteLLM chooses its request transformation from its own model map; an unknown
        # Groq model ID gets JSON-schema output rewritten (and denied by the outbound
        # guard). The rehearsal therefore uses the model ID already live-validated by the
        # owner (H00 section 2), so that it exercises the transformation H05 will use. No
        # request leaves the container: the transport is synthetic.
        if model["provider_id"] == "groq":
            model["external_model_id"] = GROQ_MODEL
    for limit in data["quota_limits"]:
        if limit["id"] in OVERLAY:
            limit["capacity"] = OVERLAY[limit["id"]]
    GatewayConfig.model_validate(data)
    target = Path("/tmp/h04-rehearsal-registry.yaml")
    target.write_text(yaml.safe_dump(data, sort_keys=False))
    return target


def main():
    mounted = os.environ.get("ZEROCOST_REGISTRY_FILE")
    if os.environ.get("ZEROCOST_VERIFICATION_SOURCE") != "owner_attested" or not mounted:
        raise SystemExit("The rehearsal server requires owner-attested evidence and a registry.")
    os.environ["ZEROCOST_REGISTRY_FILE"] = str(overlay(mounted))

    # Imported only now: zerocost_gateway.main builds a service at import time.
    from zerocost_gateway.config.registry import load_config
    from zerocost_gateway.core.service import CompletionService
    from zerocost_gateway.local_server import runtime_supported
    from zerocost_gateway.main import create_app
    from zerocost_gateway.providers.http_adapter import HTTPProvider
    from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
    from zerocost_gateway.quotas.manager import manager_for
    from zerocost_gateway.settings import Settings

    if not runtime_supported(sys.version_info, ssl.OPENSSL_VERSION_INFO):
        raise SystemExit("Local live preparation requires patched Python 3.12 and OpenSSL.")
    settings = Settings()
    loaded = load_config(settings.registry_file)
    transport = Upstreams().transport()
    timeout = settings.provider_timeout_seconds

    def factory(target, model):
        if target.provider_id == "groq":
            return LiteLLMProvider(model.external_model_id, timeout, transport)
        return HTTPProvider(
            target.provider_id,
            model.external_model_id,
            timeout,
            target.openrouter_provider,
            transport,
            reasoning_exclude=model.openrouter_reasoning == "exclude",
        )

    if any(limit.enabled for limit in loaded.config.quota_limits):
        manager_for(settings, loaded)  # opens the ledger and runs recovery at startup
    service = CompletionService(settings, None, registry=loaded, provider_factory=factory)
    log(event="rehearsal_server_start", instrumented=True)
    uvicorn.run(
        create_app(settings, service, local_development=True),
        host="127.0.0.1",
        port=8000,
        proxy_headers=False,
        access_log=False,
    )


if __name__ == "__main__":
    main()
