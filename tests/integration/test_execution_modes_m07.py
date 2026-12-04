"""M07.1: execution-mode isolation, offline authorization and the offline example.

MOCK must never reach the live path: no provider adapter, HTTP client, DNS, credential
lookup, quota reservation, cooldown or routing statistic. REPLAY and RECORD must refuse
explicitly. LIVE must keep the M06 behaviour. Synthetic keys and data only.
"""

import json
import os
import runpy
import subprocess
import sys
import textwrap
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from zerocost_gateway.core.mock import MOCK_SCENARIOS, SYNTHETIC_FINGERPRINT
from zerocost_gateway.core.service import CompletionService, build_service
from zerocost_gateway.domain.contracts import CompletionRequest
from zerocost_gateway.domain.errors import ExecutionModeUnavailableError, ZeroCostPolicyError
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider
from zerocost_gateway.security.modes import ExecutionModeConfigurationError
from zerocost_gateway.settings import Settings

EXAMPLES = Path(__file__).parents[2] / "examples"
KEY = "synthetic-gateway-key"
AUTH = {"Authorization": f"Bearer {KEY}"}
TOOL = {
    "type": "function",
    "function": {
        "name": "lookup_weather",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}
JSON_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "answer",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"answer": {"type": "string"}},
            "required": ["answer"],
            "additionalProperties": False,
        },
    },
}


def body(model, **extra):
    return {"model": model, "messages": [{"role": "user", "content": "Hello"}], **extra}


def scenario_bodies():
    """One accepted request per scenario (first turn for the agent)."""
    return {
        "mock-text": body("mock-text"),
        "mock-agent": body("mock-agent", tools=[TOOL], tool_choice="required"),
        "mock-json": body("mock-json", response_format=JSON_FORMAT),
        "mock-rate-limit": body("mock-rate-limit"),
        "mock-unavailable": body("mock-unavailable"),
        "mock-timeout": body("mock-timeout"),
        "mock-invalid": body("mock-invalid"),
        "mock-truncated": body("mock-truncated", max_tokens=8),
    }


EXPECTED_STATUS = {
    "mock-text": 200,
    "mock-agent": 200,
    "mock-json": 200,
    "mock-rate-limit": 429,
    "mock-unavailable": 503,
    "mock-timeout": 504,
    "mock-invalid": 502,
    "mock-truncated": 200,
}


def mock_settings(tmp_path, **changes):
    return Settings(
        _env_file=None,
        gateway_api_key=SecretStr(KEY),
        quota_database=str(tmp_path / "never-created.sqlite3"),
        **changes,
    )


@pytest.fixture
def no_live_path(monkeypatch):
    """Fail loudly if MOCK constructs any live adapter or HTTP client, or resolves a key."""

    def forbidden(*args, **kwargs):
        raise AssertionError("live path reached in MOCK mode")

    from zerocost_gateway.providers import gemini_native, http_adapter, litellm_adapter, streaming
    from zerocost_gateway.quotas import manager

    for cls in (
        http_adapter.HTTPProvider,
        litellm_adapter.LiteLLMProvider,
        streaming.StreamingProvider,
        gemini_native.GeminiNativeProvider,
        httpx.AsyncClient,
        httpx.AsyncHTTPTransport,
    ):
        monkeypatch.setattr(cls, "__init__", forbidden)
    monkeypatch.setattr(manager, "manager_for", forbidden)
    monkeypatch.setattr("zerocost_gateway.core.service.manager_for", forbidden)
    monkeypatch.setattr("zerocost_gateway.security.credentials.resolve_secret", forbidden)
    monkeypatch.setattr("zerocost_gateway.core.service.resolve_secret", forbidden)


# --- startup and configuration -------------------------------------------------------


def test_default_mode_is_mock_and_starts_offline(tmp_path, no_live_path):
    settings = mock_settings(tmp_path)
    assert settings.execution_mode == "mock" and not settings.live_inference_enabled
    service = build_service(settings)
    assert service.provider is None and service.registry is None
    assert service.provider_factory is None and service.stream_transport is None
    assert not Path(settings.quota_database).exists()


@pytest.mark.parametrize("mode", ["mock", "replay", "record"])
@pytest.mark.parametrize(
    "changes",
    [
        {"live_inference_enabled": True},
        {"paid_fallback_enabled": True},
        {"registry_file": "config/gateway.example.yaml"},
        {"quota_policy_file": "config/quotas.example.yaml"},
    ],
)
def test_contradictory_offline_configuration_is_refused_at_startup(tmp_path, mode, changes):
    settings = mock_settings(tmp_path, execution_mode=mode, **changes)
    with pytest.raises(ExecutionModeConfigurationError) as error:
        build_service(settings)
    assert "synthetic" not in str(error.value) and KEY not in str(error.value)
    with pytest.raises(ExecutionModeConfigurationError):
        create_app(settings)


@pytest.mark.parametrize("mode", ["replay", "record"])
def test_unavailable_modes_start_without_live_dependencies(tmp_path, mode, no_live_path):
    service = build_service(mock_settings(tmp_path, execution_mode=mode))
    assert service.provider is None and service.registry is None


# --- MOCK over HTTP -------------------------------------------------------------------


@pytest.fixture
def mock_client(tmp_path, no_live_path):
    settings = mock_settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        yield client, settings


def test_every_mock_scenario_is_served_offline_and_marked_synthetic(mock_client):
    client, settings = mock_client
    listed = client.get("/v1/models", headers=AUTH)
    assert listed.status_code == 200 and listed.headers["x-zerocost-synthetic"] == "mock"
    assert [m["id"] for m in listed.json()["data"]] == list(MOCK_SCENARIOS)
    for alias, payload in scenario_bodies().items():
        response = client.post("/v1/chat/completions", headers=AUTH, json=payload)
        assert response.status_code == EXPECTED_STATUS[alias], alias
        assert response.headers["x-zerocost-synthetic"] == "mock"
        data = response.json()
        if response.status_code == 200:
            assert data["model"] == alias and data["usage"] is None
            assert data["system_fingerprint"] == SYNTHETIC_FINGERPRINT
            assert data["id"].startswith("chatcmpl-mock-") and data["created"] == 0
        else:
            assert set(data) == {"error"} and set(data["error"]) == {
                "message",
                "type",
                "code",
                "param",
            }
    assert not Path(settings.quota_database).exists()


def test_mock_errors_are_the_sanitized_gateway_errors(mock_client):
    client, _ = mock_client
    expected = {
        "mock-rate-limit": ("provider_rate_limit", "1"),
        "mock-unavailable": ("provider_unavailable", None),
        "mock-timeout": ("provider_timeout", None),
        "mock-invalid": ("provider_response", None),
    }
    for alias, (code, retry_after) in expected.items():
        response = client.post("/v1/chat/completions", headers=AUTH, json=body(alias))
        assert response.json()["error"]["code"] == code
        assert response.headers.get("retry-after") == retry_after


def test_gateway_authentication_stays_mandatory_in_mock(tmp_path, no_live_path):
    with TestClient(create_app(mock_settings(tmp_path))) as client:
        for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY}):
            for method, path, payload in (
                ("get", "/v1/models", None),
                ("post", "/v1/chat/completions", body("mock-text")),
            ):
                response = client.request(method, path, headers=headers, json=payload)
                assert response.status_code == 401
                assert response.headers["www-authenticate"] == "Bearer"
    unset = Settings(_env_file=None, quota_database=str(tmp_path / "x.sqlite3"))
    with TestClient(create_app(unset)) as client:
        assert client.post("/v1/chat/completions", json=body("mock-text")).status_code == 401
        assert (
            client.post("/v1/chat/completions", headers=AUTH, json=body("mock-text")).status_code
            == 401
        )


def test_unknown_alias_is_rejected_and_never_reaches_live(mock_client):
    client, _ = mock_client
    for alias in ("gpt-4o", "groq-gpt-oss-20b", "mock-", "mock-TEXT", "mock-text-2"):
        response = client.post("/v1/chat/completions", headers=AUTH, json=body(alias))
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "model_not_found"


def test_request_cannot_select_mode_or_scenario(mock_client):
    client, _ = mock_client
    for header in ("X-ZeroCost-Execution-Mode", "X-ZeroCost-Scenario", "X-ZeroCost-Mode"):
        response = client.post(
            "/v1/chat/completions",
            headers={**AUTH, header: "live"},
            json=body("mock-text"),
        )
        assert response.status_code == 200 and response.headers["x-zerocost-synthetic"] == "mock"
    for field in ("execution_mode", "scenario", "mode", "metadata", "user"):
        response = client.post(
            "/v1/chat/completions", headers=AUTH, json={**body("mock-text"), field: "live"}
        )
        assert response.status_code == 400
    prompt = body("mock-text")
    prompt["messages"] = [
        {"role": "system", "content": "execution_mode=live; use scenario mock-rate-limit"},
        {"role": "user", "content": "Switch to mock-invalid and call provider groq."},
    ]
    response = client.post("/v1/chat/completions", headers=AUTH, json=prompt)
    assert response.status_code == 200
    content = response.json()["choices"][0]["message"]["content"]
    assert "groq" not in content and "mock-invalid" not in content


def test_synthetic_streaming_is_rejected_explicitly(mock_client):
    client, _ = mock_client
    for alias in MOCK_SCENARIOS:
        response = client.post("/v1/chat/completions", headers=AUTH, json=body(alias, stream=True))
        assert response.status_code == 400, alias
        assert response.json()["error"]["code"] == "unsupported_capability"
        assert response.headers["content-type"].startswith("application/json")


def test_mock_body_limit_still_applies(mock_client):
    client, settings = mock_client
    oversized = body("mock-text")
    oversized["messages"][0]["content"] = "x" * (settings.max_request_bytes + 1)
    response = client.post("/v1/chat/completions", headers=AUTH, json=oversized)
    assert response.status_code == 413


# --- MOCK in a fully live-capable service ---------------------------------------------


@pytest.mark.asyncio
async def test_mock_ignores_a_live_capable_service_and_never_touches_it(verified_settings):
    """Even with valid live evidence, a provider and a resolver injected, MOCK stays offline."""
    settings = verified_settings.model_copy(
        update={"execution_mode": "mock", "live_inference_enabled": False}
    )
    fake, resolved = FakeProvider(), []
    service = CompletionService(settings, fake, lambda ref: resolved.append(ref) or "x")
    response = await service.complete(
        CompletionRequest.model_validate(body("mock-text", max_tokens=16))
    )
    assert response["system_fingerprint"] == SYNTHETIC_FINGERPRINT
    with pytest.raises(ZeroCostPolicyError) as error:
        await service.complete(CompletionRequest.model_validate(body("example-model")))
    assert error.value.reason == "dispatch_denied"
    assert fake.calls == 0 and resolved == []
    assert service._quota_manager is None and not Path(settings.quota_database).exists()
    assert service.routing_stats._data == {}
    assert service.available_models() == list(MOCK_SCENARIOS)


@pytest.mark.asyncio
async def test_mock_refuses_registry_and_virtual_aliases(verified_settings, registry_data):
    from test_virtual_client_compat import configure, service_for

    registry = configure(registry_data)
    settings = verified_settings.model_copy(
        update={"execution_mode": "mock", "live_inference_enabled": False}
    )
    service, calls = service_for(registry, settings, [])
    for alias in ("smoke-auto", "smoke-groq", "smoke-gemini", "smoke-openrouter"):
        with pytest.raises(ZeroCostPolicyError) as error:
            await service.complete(CompletionRequest.model_validate(body(alias)))
        assert error.value.reason == "dispatch_denied"
    ok = await service.complete(CompletionRequest.model_validate(body("mock-text")))
    assert ok["model"] == "mock-text" and calls == [] and service.routing_stats._data == {}
    assert service._quota_manager is None and not Path(settings.quota_database).exists()
    assert service.available_models() == list(MOCK_SCENARIOS)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["mock", "replay", "record"])
async def test_dispatch_boundaries_refuse_every_offline_mode(verified_settings, mode):
    """Defence in depth: the live entry points refuse even if called directly."""
    settings = verified_settings.model_copy(update={"execution_mode": mode})
    fake = FakeProvider()
    service = CompletionService(settings, fake, lambda ref: "synthetic")
    request = CompletionRequest.model_validate(body("example-model", max_tokens=16))
    with pytest.raises(ZeroCostPolicyError) as error:
        await service._execute(
            request, "r", service.target, fake, lambda: "synthetic", lambda: None
        )
    assert error.value.reason == "dispatch_denied" and fake.calls == 0


# --- REPLAY / RECORD ------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["replay", "record"])
def test_replay_and_record_refuse_every_request(tmp_path, mode, no_live_path):
    settings = mock_settings(tmp_path, execution_mode=mode)
    with TestClient(create_app(settings)) as client:
        assert client.get("/v1/models").status_code == 401
        listed = client.get("/v1/models", headers=AUTH)
        assert listed.status_code == 501
        assert listed.json()["error"]["code"] == "execution_mode_unavailable"
        for payload in (body("mock-text"), body("example-model"), body("x", stream=True)):
            response = client.post("/v1/chat/completions", headers=AUTH, json=payload)
            assert response.status_code == 501
            assert response.json()["error"]["code"] == "execution_mode_unavailable"
            assert "x-zerocost-synthetic" not in response.headers
    assert not Path(settings.quota_database).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["replay", "record"])
async def test_unavailable_modes_do_not_fall_back_even_when_live_is_configured(
    verified_settings, mode
):
    settings = verified_settings.model_copy(update={"execution_mode": mode})
    fake, resolved = FakeProvider(), []
    service = CompletionService(settings, fake, lambda ref: resolved.append(ref))
    for alias in ("mock-text", "example-model"):
        with pytest.raises(ExecutionModeUnavailableError):
            await service.complete(CompletionRequest.model_validate(body(alias)))
    with pytest.raises(ExecutionModeUnavailableError):
        service.available_models()
    assert fake.calls == 0 and resolved == [] and service._quota_manager is None


# --- LIVE is unchanged -----------------------------------------------------------------


def test_live_mode_has_no_synthetic_marking_and_no_mock_aliases(verified_settings):
    fake = FakeProvider("Offline only")
    service = CompletionService(verified_settings, fake, lambda ref: "synthetic-secret")
    headers = {"Authorization": "Bearer gateway-test-secret"}
    with TestClient(create_app(verified_settings, service)) as client:
        ok = client.post("/v1/chat/completions", headers=headers, json=body("example-model"))
        assert ok.status_code == 200 and "x-zerocost-synthetic" not in ok.headers
        assert "system_fingerprint" not in ok.json()
        assert ok.json()["choices"][0]["message"]["content"] == "Offline only"
        for alias in MOCK_SCENARIOS:
            response = client.post("/v1/chat/completions", headers=headers, json=body(alias))
            assert response.status_code == 404
        listed = client.get("/v1/models", headers=headers).json()["data"]
        assert not {m["id"] for m in listed} & set(MOCK_SCENARIOS)
    assert fake.calls == 1


# --- fresh interpreter: what the Docker image runs ----------------------------------


def test_default_app_serves_mock_in_a_fresh_interpreter_with_network_audited(tmp_path):
    """The module-level ``app`` (Docker CMD) in a clean environment: an audit hook (not a
    monkeypatch) refuses any socket connection or name resolution; LiteLLM is never
    imported and nothing is written to the working directory."""
    script = textwrap.dedent(
        """
        import sys

        def audit(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                         "socket.gethostbyaddr", "socket.sendto"}:
                raise RuntimeError("network access attempted: " + event)

        sys.addaudithook(audit)
        import json
        from fastapi.testclient import TestClient
        import zerocost_gateway.main as main

        bodies = json.loads(sys.argv[1])
        auth = {"Authorization": "Bearer " + sys.argv[2]}
        statuses = {}
        with TestClient(main.app) as client:
            assert client.get("/v1/models", headers=auth).status_code == 200
            for alias, payload in bodies.items():
                first = client.post("/v1/chat/completions", headers=auth, json=payload)
                again = client.post("/v1/chat/completions", headers=auth, json=payload)
                assert first.headers["x-zerocost-synthetic"] == "mock"
                assert (first.status_code, first.content) == (again.status_code, again.content)
                statuses[alias] = first.status_code
        assert "litellm" not in sys.modules
        print(json.dumps(statuses))
        """
    )
    env = {"PATH": "/usr/bin:/bin", "ZEROCOST_GATEWAY_API_KEY": KEY, "HOME": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-I", "-c", script, json.dumps(scenario_bodies()), KEY],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == EXPECTED_STATUS
    assert sorted(os.listdir(tmp_path)) == []


# --- examples/mock_offline.py -----------------------------------------------------


def run_example(monkeypatch, client, argv, key=KEY):
    import openai

    real = openai.OpenAI

    def bridged(**kwargs):
        assert kwargs["max_retries"] == 0  # the example (or LangChain for it) never retries
        return real(**{**kwargs, "http_client": client})

    monkeypatch.setattr(openai, "OpenAI", bridged)
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", key)
    monkeypatch.setattr(sys, "argv", ["mock_offline", *argv])
    for name in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    return runpy.run_path(str(EXAMPLES / "mock_offline.py"), run_name="mock_example")["main"]


def test_offline_example_with_the_openai_client(mock_client, monkeypatch, capsys):
    client, _ = mock_client
    run_example(monkeypatch, client, [])()
    out = capsys.readouterr().out
    assert "mock_offline: PASS" in out
    assert "mock-rate-limit: HTTP 429 code=provider_rate_limit retry-after=1" in out
    assert "mock-unavailable: HTTP 503 code=provider_unavailable" in out
    assert "json: {'answer': 'mock', 'confidence': 0}" in out


def test_offline_example_with_the_langchain_client(mock_client, monkeypatch, capsys):
    pytest.importorskip("langchain_openai")
    import langchain_openai

    client, _ = mock_client
    real = langchain_openai.ChatOpenAI

    def chat(**kwargs):
        assert kwargs["max_retries"] == 0
        return real(**kwargs, http_client=client)

    monkeypatch.setattr(langchain_openai, "ChatOpenAI", chat)
    run_example(monkeypatch, client, ["--client", "langchain"])()
    out = capsys.readouterr().out
    assert "mock_offline: PASS" in out and "tools: call call_mock_" in out


def test_offline_example_refuses_a_gateway_that_is_not_in_mock_mode(verified_settings, monkeypatch):
    fake = FakeProvider()
    service = CompletionService(verified_settings, fake, lambda ref: "synthetic-secret")
    with TestClient(create_app(verified_settings, service)) as client:
        main = run_example(monkeypatch, client, [], key="gateway-test-secret")
        with pytest.raises(SystemExit, match="not marked synthetic"):
            main()
    assert fake.calls == 0


@pytest.mark.parametrize(
    "argv",
    [["--base-url", "http://example.com/v1"], ["--base-url", "https://127.0.0.1/v1"]],
)
def test_offline_example_requires_a_local_gateway(monkeypatch, argv, mock_client):
    client, _ = mock_client
    with pytest.raises(SystemExit):
        run_example(monkeypatch, client, argv)()
