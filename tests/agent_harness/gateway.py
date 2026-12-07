"""Build the real gateway application around scripted fake providers (tests only)."""

import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
from pathlib import Path

import httpx
from openai import AsyncOpenAI

from zerocost_gateway.config.registry import GatewayConfig, Registry
from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.quotas.manager import target_scopes

GATEWAY_KEY = "gateway-test-secret"
# Physical aliases of the shared test registry (tests/conftest.py ``registry_data``).
ALIASES = {"groq": "g-one", "gemini": "m-one", "openrouter": "o-one"}
MODEL_INDEX = {"groq": 0, "gemini": 2, "openrouter": 3}
AGENT_CAPABILITIES = ("tool_calling", "tool_history")


def configure(
    registry_data,
    provider,
    capabilities=AGENT_CAPABILITIES,
    *,
    context_window=131072,
    maximum_output_tokens=1024,
    signature_policy="required",
    supported_parameters=None,
    token_capacity=None,
    request_capacity=None,
):
    """Assert exactly ``capabilities`` (plus text) on one provider's synthetic model."""
    model = registry_data["models"][MODEL_INDEX[provider]]
    dimensions = {"text_generation": True, **{name: True for name in capabilities}}
    model["upstream_capabilities"] = dict(dimensions)
    model["gateway_capabilities"] = dict(dimensions)
    model["context_window"] = context_window
    model["maximum_output_tokens"] = maximum_output_tokens
    if supported_parameters is not None:
        model["supported_parameters"] = list(supported_parameters)
    if provider == "gemini" and signature_policy:
        model["gemini_signature_policy"] = signature_policy
    scope = {"groq": "g-shared", "gemini": "gemini-scope", "openrouter": "openrouter-scope"}[
        provider
    ]
    for limit in registry_data["quota_limits"]:
        if limit["scope_id"] != scope:
            continue
        if limit["metric"] == "TOKENS" and token_capacity is not None:
            limit["capacity"] = token_capacity
        if limit["metric"] == "REQUESTS" and request_capacity is not None:
            limit["capacity"] = request_capacity
    return registry_data


def add_virtual_alias(registry_data, alias, target_ids, *, attempts=1):
    registry_data.setdefault("routing_profiles", []).append(
        {
            "id": f"{alias}-profile",
            "strategy": "balanced",
            "max_provider_attempts": attempts,
            "max_candidate_evaluations": 8,
            "deadline_seconds": 30,
            "allow_rate_limit_fallback": False,
        }
    )
    registry_data.setdefault("virtual_models", []).append(
        {
            "id": alias,
            "routing_profile_id": f"{alias}-profile",
            "target_ids": list(target_ids),
            "enabled": True,
        }
    )
    return registry_data


class RecordingASGI:
    """Wraps the gateway app and records each client request body exactly as sent."""

    def __init__(self, app):
        self.app, self.bodies = app, []

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        chunks = []

        async def recording_receive():
            message = await receive()
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
            return message

        if scope["path"] == "/v1/chat/completions":
            self.bodies.append(chunks)
        return await self.app(scope, recording_receive, send)

    def last_body(self):
        return b"".join(self.bodies[-1]) if self.bodies else b""


@dataclass
class Gateway:
    app: RecordingASGI
    service: CompletionService
    registry: Registry
    settings: object
    upstream: object

    def http(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://gw")

    @asynccontextmanager
    async def openai(self):
        async with self.http() as http:
            async with AsyncOpenAI(
                api_key=GATEWAY_KEY, base_url="http://gw/v1", http_client=http, max_retries=0
            ) as client:
                yield client

    # -- ledger inspection (temporary synthetic database only, opened read-only) ---------
    def _read(self, query, params=()):
        path = Path(self.settings.quota_database)
        if not path.exists():
            return []
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
            try:
                return db.execute(query, params).fetchall()
            except sqlite3.OperationalError:  # not initialized yet
                return []

    def reservations(self):
        return self._read(
            "SELECT id, target_id, state, inflight FROM reservations ORDER BY created, rowid"
        )

    def states(self):
        result = {}
        for row in self.reservations():
            result[row[2]] = result.get(row[2], 0) + 1
        return result

    def entries(self, reservation_id):
        rows = self._read(
            "SELECT limit_id, reserved, consumed FROM entries WHERE reservation_id=?",
            (reservation_id,),
        )
        return {limit: (reserved, consumed) for limit, reserved, consumed in rows}

    def remaining(self, target_id, request):
        manager = self.service._get_quota_manager()
        target = self.registry.get_target(target_id)
        scopes, verified = target_scopes(self.registry, target, self.settings)
        snapshot = manager.availability(target_id, scopes, verified, request)
        return {item["limit_id"]: item["remaining"] for item in snapshot["limits"]}


def build(registry_data, settings, upstream, *, provider, stream=False):
    """The real ``CompletionService`` and app; ``upstream`` is a scripted transport."""
    registry = Registry(GatewayConfig.model_validate(registry_data))
    transport = upstream.transport()

    def factory(target, model):
        if target.provider_id == "groq":
            return LiteLLMProvider(model.external_model_id, 3, transport)
        return HTTPProvider(
            target.provider_id,
            model.external_model_id,
            3,
            target.openrouter_provider,
            transport,
            reasoning_exclude=model.openrouter_reasoning == "exclude",
        )

    service = CompletionService(
        settings,
        None,
        lambda _: "synthetic-provider-secret",
        registry,
        factory,
        stream_transport=transport if stream else None,
    )
    app = RecordingASGI(create_app(settings, service))
    return Gateway(app, service, registry, settings, upstream)
