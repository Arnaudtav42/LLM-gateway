import json
import runpy
from pathlib import Path

import pytest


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
    assert "Result: USABLE_TEXT" in output
    assert "synthetic-gateway-key" not in output


def test_smoke_rejects_malformed_response_without_dumping_it(monkeypatch, capsys):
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


def _smoke(monkeypatch):
    script = runpy.run_path(str(Path(__file__).parents[2] / "examples" / "smoke_groq.py"))
    monkeypatch.setenv("ZEROCOST_SMOKE_CONFIRM", "I_HAVE_VERIFIED_FREE_BILLING")
    monkeypatch.setenv("ZEROCOST_GATEWAY_API_KEY", "synthetic-gateway-key")
    return script


def _raising_opener(monkeypatch, error):
    class Opener:
        def open(self, *_args, **_kwargs):
            raise error

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: Opener())


def _http_error(status, body):
    import io
    import urllib.error

    return urllib.error.HTTPError(
        "http://127.0.0.1:8000/v1/chat/completions", status, "x", {}, io.BytesIO(body)
    )


@pytest.mark.parametrize(
    "status, code, error_type, category",
    [
        (502, "provider_response", "upstream_error", "provider_response_rejected_by_gateway"),
        (502, "provider_authentication", "upstream_error", "provider_rejected_credential"),
        (503, "provider_unavailable", "upstream_error", "provider_error_or_network"),
        (504, "provider_timeout", "upstream_error", "provider_timeout"),
        (401, "authentication_error", "authentication_error", "gateway_client_key_rejected"),
        (403, "zero_cost_policy", "permission_error", "zero_cost_guard_denied"),
        (429, "local_quota_exhausted", "rate_limit_error", "local_quota_exhausted"),
    ],
)
def test_smoke_reports_only_sanitized_gateway_error_fields(
    monkeypatch, capsys, status, code, error_type, category
):
    script = _smoke(monkeypatch)
    body = json.dumps(
        {"error": {"message": "secret-upstream-text", "type": error_type, "code": code}}
    ).encode()
    _raising_opener(monkeypatch, _http_error(status, body))
    with pytest.raises(SystemExit) as exc:
        script["main"]("smoke-groq")
    assert exc.value.code == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert f"Gateway status: {status}" in captured.err
    assert f"Error code: {code}" in captured.err
    assert f"Error type: {error_type}" in captured.err
    assert f"Failure category: {category}" in captured.err
    for leaked in ("secret-upstream-text", "synthetic-gateway-key", "Bearer"):
        assert leaked not in captured.err


@pytest.mark.parametrize(
    "body",
    [
        b'{"error":{"code":"Bearer sk-synthetic-leak","type":"x\\ny","message":"m"}}',
        b"not json sk-synthetic-leak",
        b'{"error":{"code":"' + b"a" * 5000 + b'"}}',
    ],
)
def test_smoke_never_echoes_unsafe_error_values(monkeypatch, capsys, body):
    script = _smoke(monkeypatch)
    _raising_opener(monkeypatch, _http_error(502, body))
    with pytest.raises(SystemExit):
        script["main"]("smoke-groq")
    err = capsys.readouterr().err
    assert "Error code: unavailable" in err and "Error type: unavailable" in err
    assert "Failure category: unrecognized_gateway_error" in err
    assert "sk-synthetic-leak" not in err and "aaaa" not in err


def test_smoke_reports_unreachable_gateway_and_timeout(monkeypatch, capsys):
    import urllib.error

    script = _smoke(monkeypatch)
    _raising_opener(monkeypatch, urllib.error.URLError(ConnectionRefusedError("secret-detail")))
    with pytest.raises(SystemExit):
        script["main"]("smoke-groq")
    err = capsys.readouterr().err
    assert "Gateway status: none" in err and "Failure category: gateway_unreachable" in err
    assert "secret-detail" not in err
    _raising_opener(monkeypatch, TimeoutError("secret-detail"))
    with pytest.raises(SystemExit):
        script["main"]("smoke-groq")
    err = capsys.readouterr().err
    assert "client_timeout_waiting_for_gateway" in err and "secret-detail" not in err


def test_smoke_reports_length_truncation_and_bounds_max_tokens(monkeypatch, capsys):
    script = _smoke(monkeypatch)
    sent = []

    class Response:
        status = 200

        def read(self, _):
            return json.dumps(
                {
                    "object": "chat.completion",
                    "model": "smoke-groq",
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": None},
                            "finish_reason": "length",
                        }
                    ],
                    "usage": {"prompt_tokens": 75, "completion_tokens": 64, "total_tokens": 139},
                }
            ).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    class Opener:
        def open(self, request, timeout):
            sent.append(json.loads(request.data))
            return Response()

    monkeypatch.setattr("urllib.request.build_opener", lambda *_: Opener())
    with pytest.raises(SystemExit) as exc:
        script["main"]("smoke-groq", 64)
    assert exc.value.code == 2
    out = capsys.readouterr().out
    assert sent[0]["max_tokens"] == 64
    assert "Result: COMPLETED_WITHOUT_TEXT" in out and "USABLE_TEXT" not in out.replace(
        "WITHOUT_TEXT", ""
    )
    assert "Finish reason: length" in out and "Text: (empty" in out and "Total tokens: 139" in out
    for invalid in (0, 257, "64", True):
        with pytest.raises(SystemExit):
            script["main"]("smoke-groq", invalid)
    assert len(sent) == 1
