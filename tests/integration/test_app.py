import os
import subprocess
import sys
from importlib.metadata import version

from fastapi.testclient import TestClient

from zerocost_gateway.main import create_app
from zerocost_gateway.settings import Settings


def test_app_starts_without_credentials_and_serves_operational_endpoints(monkeypatch):
    for key in os.environ:
        if key.startswith("ZEROCOST_") or key in {
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "GEMINI_API_KEY",
            "OPENROUTER_API_KEY",
        }:
            monkeypatch.delenv(key, raising=False)
    with TestClient(create_app(Settings(_env_file=None))) as client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok", "service": "zerocost-gateway"}
        response = client.get("/version")
        assert response.status_code == 200
        assert response.json() == {"version": version("zerocost-gateway")}
        assert client.get("/v1/models").status_code == 401
        assert client.post("/v1/chat/completions").status_code == 401


def test_import_does_not_open_network_connections():
    script = """
import socket

def forbidden(*args, **kwargs):
    raise AssertionError('network connection attempted during import')

socket.socket.connect = forbidden
socket.socket.connect_ex = forbidden
socket.create_connection = forbidden
socket.getaddrinfo = forbidden
import zerocost_gateway.main
"""
    subprocess.run([sys.executable, "-c", script], check=True, timeout=15)
