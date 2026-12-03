import json
import runpy
from pathlib import Path


def test_smoke_sends_only_one_bounded_request_without_proxy_or_redirect(monkeypatch, capsys):
    script = runpy.run_path(str(Path(__file__).parents[2] / "examples" / "smoke_groq.py"))
    monkeypatch.setenv("ZEROCOST_SMOKE_CONFIRM", "I_HAVE_VERIFIED_FREE_BILLING")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setenv("ZEROCOST_PUBLIC_MODEL", "example-model")
    calls = []

    class Response:
        status = 200

        def read(self, _):
            return json.dumps(
                {
                    "object": "chat.completion",
                    "model": "example-model",
                    "choices": [{"message": {"role": "assistant", "content": "Hello"}}],
                    "usage": None,
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Opener:
        def open(self, request, timeout):
            calls.append((request, timeout))
            return Response()

    def fake_build_opener(proxy, redirect):
        assert proxy.proxies == {}
        assert type(redirect).__name__ == "NoRedirect"
        assert redirect.redirect_request(None, None, 302, "", {}, "http://other") is None
        return Opener()

    monkeypatch.setattr("urllib.request.build_opener", fake_build_opener)
    script["main"]()
    assert len(calls) == 1
    request, timeout = calls[0]
    assert request.full_url == "http://127.0.0.1:8000/v1/chat/completions"
    assert json.loads(request.data)["max_tokens"] == 16
    assert timeout == 60
    assert "synthetic-gateway-key" not in capsys.readouterr().out


def test_smoke_explicit_alias_and_sanitized_output(monkeypatch, capsys):
    script = runpy.run_path(str(Path(__file__).parents[2] / "examples" / "smoke_groq.py"))
    monkeypatch.setenv("ZEROCOST_SMOKE_CONFIRM", "I_HAVE_VERIFIED_FREE_BILLING")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    monkeypatch.setenv("ZEROCOST_PUBLIC_MODEL", "other-alias")

    class Response:
        status = 200

        def read(self, _):
            return json.dumps(
                {
                    "object": "chat.completion",
                    "model": "selected-alias",
                    "choices": [{"message": {"role": "assistant", "content": "Hi"}}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Opener:
        def open(self, request, timeout):
            assert json.loads(request.data)["model"] == "selected-alias"
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: Opener())
    script["main"]("selected-alias")
    output = capsys.readouterr().out
    assert "selected-alias" in output and "Text: Hi" in output and "Total tokens: 4" in output
    assert "synthetic-gateway-key" not in output


def test_smoke_rejects_malformed_response_without_dumping_it(monkeypatch, capsys):
    import pytest

    script = runpy.run_path(str(Path(__file__).parents[2] / "examples" / "smoke_groq.py"))
    monkeypatch.setenv("ZEROCOST_SMOKE_CONFIRM", "I_HAVE_VERIFIED_FREE_BILLING")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")

    class Response:
        status = 200

        def read(self, _):
            return b'{"model":"response-secret"}'

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Opener:
        def open(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: Opener())
    with pytest.raises(SystemExit) as exc:
        script["main"]("selected-alias")
    assert "response-secret" not in str(exc.value)
    assert not capsys.readouterr().out
