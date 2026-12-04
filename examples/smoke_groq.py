"""Opt-in single request through an already configured local gateway's normal guard.

Failures print only sanitized diagnostics: the gateway HTTP status, the gateway's
normalized error code and type (when they are short plain identifiers), and a fixed
failure category. Keys, headers, raw bodies, messages and exception text are never
printed.
"""

import argparse
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

MAX_ERROR_BODY = 4096
DEFAULT_MAX_TOKENS = 16
MAX_TOKENS_LIMIT = 256  # explicit --max-tokens only; the gateway still applies its own caps
SAFE_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,63}")
# Public gateway aliases only: no "/" (provider model IDs such as "openai/gpt-oss-20b").
PUBLIC_ALIAS = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
CATEGORIES = {
    "authentication_error": "gateway_client_key_rejected",
    "invalid_request": "request_rejected_by_gateway",
    "model_not_found": "alias_not_available",
    "zero_cost_policy": "zero_cost_guard_denied",
    "local_quota_exhausted": "local_quota_exhausted",
    "quota_configuration": "local_quota_configuration",
    "quota_persistence": "local_quota_persistence",
    "invalid_reservation": "local_dispatch_authorization",
    "provider_authentication": "provider_rejected_credential",
    "provider_rate_limit": "provider_rate_limited",
    "provider_timeout": "provider_timeout",
    "provider_unavailable": "provider_error_or_network",
    "provider_response": "provider_response_rejected_by_gateway",
    "routing_unavailable": "no_eligible_target",
    "routing_budget_exhausted": "routing_budget_exhausted",
}


def bounded_tokens(maximum):
    """argparse type: a plain decimal integer from 1 to ``maximum`` (no signs, spaces or _)."""

    def parse(text):
        if not re.fullmatch(r"[1-9][0-9]{0,4}", text) or int(text) > maximum:
            raise argparse.ArgumentTypeError(f"must be an integer from 1 to {maximum}")
        return int(text)

    return parse


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_alias(text):
    """argparse type for --allow-resolved: one configured physical public alias."""
    if not PUBLIC_ALIAS.fullmatch(text):
        raise argparse.ArgumentTypeError("must be a configured public alias")
    return text


def resolved_alias(requested, returned, allowed):
    """The response model the client accepts, or ValueError.

    Without an allowlist (a physical alias) the gateway must return the requested alias.
    With one (a virtual alias) it must return a different, explicitly authorized
    physical alias.
    """
    if not isinstance(returned, str):
        raise ValueError
    if not allowed:
        if returned != requested:
            raise ValueError
    elif returned == requested or returned not in allowed:
        raise ValueError
    return returned


def safe_identifier(value) -> str | None:
    return value if isinstance(value, str) and SAFE_IDENTIFIER.fullmatch(value) else None


def report_failure(status=None, code=None, error_type=None, category="unrecognized") -> None:
    print("Smoke test failed.", file=sys.stderr)
    print("Gateway status:", status if status is not None else "none", file=sys.stderr)
    print("Error code:", code or "unavailable", file=sys.stderr)
    print("Error type:", error_type or "unavailable", file=sys.stderr)
    print("Failure category:", category, file=sys.stderr)
    sys.exit(1)


def report_http_error(error: urllib.error.HTTPError) -> None:
    code = error_type = None
    try:
        body = error.read(MAX_ERROR_BODY + 1)
        if len(body) <= MAX_ERROR_BODY:
            details = json.loads(body).get("error", {})
            code = safe_identifier(details.get("code"))
            error_type = safe_identifier(details.get("type"))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    status = error.code if isinstance(error.code, int) and 100 <= error.code <= 599 else None
    category = CATEGORIES.get(code, "unrecognized_gateway_error")
    if status in {301, 302, 303, 307, 308}:
        category = "redirect_refused"
    report_failure(status, code, error_type, category)


def main(
    model_alias: str | None = None,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    allowed_resolved: tuple[str, ...] = (),
) -> None:
    if os.getenv("ZEROCOST_SMOKE_CONFIRM") != "I_HAVE_VERIFIED_FREE_BILLING":
        sys.exit("Set ZEROCOST_SMOKE_CONFIRM after verifying authorization and billing controls.")
    key = os.getenv("ZEROCOST_GATEWAY_API_KEY", "")
    model = model_alias or os.getenv("ZEROCOST_PUBLIC_MODEL", "")
    if not key or not model:
        sys.exit("Set the gateway client key and configured public model alias.")
    if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_TOKENS_LIMIT:
        sys.exit(f"max_tokens must be an integer from 1 to {MAX_TOKENS_LIMIT}.")
    allowed = frozenset(allowed_resolved)
    if any(not isinstance(a, str) or not PUBLIC_ALIAS.fullmatch(a) for a in allowed) or (
        model in allowed
    ):
        sys.exit("--allow-resolved takes physical public aliases other than --model.")
    body = json.dumps(
        {
            "model": model,
            "messages": [{"role": "user", "content": "Say hello."}],
            "max_tokens": max_tokens,
        }
    ).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:8000/v1/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    started = time.monotonic()
    try:
        with opener.open(request, timeout=60) as response:
            status = response.status
            data = response.read(1048577)
    except urllib.error.HTTPError as error:
        report_http_error(error)
        return
    except (TimeoutError, socket.timeout):
        report_failure(category="client_timeout_waiting_for_gateway")
        return
    except urllib.error.URLError as error:
        timed_out = isinstance(error.reason, (TimeoutError, socket.timeout))
        report_failure(
            category="client_timeout_waiting_for_gateway" if timed_out else "gateway_unreachable"
        )
        return
    except OSError:
        report_failure(category="gateway_connection_error")
        return
    try:
        if len(data) > 1048576 or status != 200:
            raise ValueError
        payload = json.loads(data)
        resolved = resolved_alias(model, payload["model"], allowed)
        if payload["object"] != "chat.completion":
            raise ValueError
        choice = payload["choices"][0]
        message = choice["message"]
        content = message["content"]
        finish = choice.get("finish_reason")
        if message["role"] != "assistant" or not (
            isinstance(content, str) or (content is None and finish == "length")
        ):
            raise ValueError
        usage = payload.get("usage")
        if usage is not None and any(
            type(usage.get(k)) is not int or usage[k] < 0
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        ):
            raise ValueError
    except (ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError, AttributeError):
        report_failure(status, category="malformed_gateway_response")
        return
    safe_content = "".join(c for c in content or "" if c in "\n\t" or ord(c) >= 32)
    print("Gateway status:", status)
    print("Requested model:", model)
    print("Resolved model:", resolved)
    usable = bool(safe_content.strip())
    # Exit 0 only for usable text; exit 2 means the request completed (and was
    # accounted) but produced no visible text, which is not a smoke-test pass.
    print("Result:", "USABLE_TEXT" if usable else "COMPLETED_WITHOUT_TEXT")
    print("Finish reason:", safe_identifier(finish) or "unavailable")
    if usable:
        print("Text:", safe_content)
    elif finish == "length":
        print("Text: (empty: the output limit was reached before visible text)")
    else:
        print("Text: (empty)")
    for label, key_name in (
        ("Prompt tokens", "prompt_tokens"),
        ("Completion tokens", "completion_tokens"),
        ("Total tokens", "total_tokens"),
    ):
        print(f"{label}:", usage[key_name] if usage is not None else "unavailable")
    print("Duration (ms):", round((time.monotonic() - started) * 1000))
    if not usable:
        sys.exit(2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="One opt-in local gateway smoke request")
    parser.add_argument("--model", help="Configured public model alias")
    parser.add_argument(
        "--max-tokens",
        type=bounded_tokens(MAX_TOKENS_LIMIT),
        default=DEFAULT_MAX_TOKENS,
        help=f"Output token limit, 1 to {MAX_TOKENS_LIMIT} (default {DEFAULT_MAX_TOKENS})",
    )
    parser.add_argument(
        "--allow-resolved",
        action="append",
        type=public_alias,
        default=[],
        metavar="ALIAS",
        help="For a virtual --model: a physical public alias it may resolve to (repeatable)",
    )
    arguments = parser.parse_args()
    main(arguments.model, arguments.max_tokens, tuple(arguments.allow_resolved))
