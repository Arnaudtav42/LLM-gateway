import httpx
import pytest

from zerocost_gateway.core.service import CompletionService
from zerocost_gateway.main import create_app
from zerocost_gateway.providers.fake import FakeProvider


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "local_mode,client,base_url,headers,expected",
    [
        (True, ("127.0.0.1", 4000), "http://127.0.0.1:8000", {}, 200),
        (False, ("127.0.0.1", 4000), "http://127.0.0.1:8000", {}, 403),
        (True, ("203.0.113.1", 4000), "http://127.0.0.1:8000", {}, 403),
        (True, ("127.0.0.1", 4000), "http://0.0.0.0:8000", {}, 403),
        (True, ("127.0.0.1", 4000), "http://127.0.0.1:8000", {"X-Forwarded-For": "127.0.0.1"}, 403),
        (True, ("127.0.0.1", 4000), "http://127.0.0.1:8000", {"Forwarded": "for=127.0.0.1"}, 403),
    ],
)
async def test_owner_policy_requires_trusted_local_launcher(
    owner_settings, local_mode, client, base_url, headers, expected
):
    fake = FakeProvider()
    service = CompletionService(owner_settings, fake, lambda _: "synthetic-key")
    app = create_app(owner_settings, service, local_development=local_mode)
    headers = {**headers, "Authorization": "Bearer gateway-test-secret"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=client), base_url=base_url
    ) as conn:
        listing = await conn.get("/v1/models", headers=headers)
        response = await conn.post(
            "/v1/chat/completions",
            headers=headers,
            json={
                "model": "example-model",
                "messages": [{"role": "user", "content": "Hi"}],
                "max_tokens": 16,
            },
        )
    assert response.status_code == expected
    assert bool(listing.json()["data"]) == (expected == 200)
    assert fake.calls == (1 if expected == 200 else 0)


def test_local_launcher_fixes_bind_and_disables_proxy_headers(monkeypatch, owner_settings):
    from zerocost_gateway import local_server

    calls = []
    monkeypatch.setattr(local_server, "Settings", lambda: owner_settings)
    monkeypatch.setattr(local_server, "runtime_supported", lambda *_: True)
    monkeypatch.setattr(local_server.uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    local_server.main()
    assert len(calls) == 1
    assert calls[0][1] == {
        "host": "127.0.0.1",
        "port": 8000,
        "proxy_headers": False,
        "access_log": False,
    }


def test_local_runtime_rejects_unpatched_versions():
    from zerocost_gateway.local_server import runtime_supported

    assert runtime_supported((3, 12, 16), (3, 5, 0, 9, 0))
    assert not runtime_supported((3, 12, 2), (3, 5, 0, 9, 0))
    assert not runtime_supported((3, 12, 16), (3, 2, 0, 1, 0))
    assert not runtime_supported((3, 12, 16), (3, 6, 0, 0, 0))
    assert not runtime_supported((3, 13, 1), (3, 5, 0, 9, 0))
