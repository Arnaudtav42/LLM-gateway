"""Opt-in single request through an already configured local gateway's normal guard."""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def main(model_alias: str | None = None) -> None:
    if os.getenv("ZEROCOST_SMOKE_CONFIRM") != "I_HAVE_VERIFIED_FREE_BILLING":
        sys.exit("Set ZEROCOST_SMOKE_CONFIRM after verifying authorization and billing controls.")
    key = os.getenv("ZEROCOST_GATEWAY_API_KEY", "")
    model = model_alias or os.getenv("ZEROCOST_PUBLIC_MODEL", "")
    if not key or not model:
        sys.exit("Set the gateway client key and configured public model alias.")
    body = json.dumps(
        {"model": model, "messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 16}
    ).encode()
    request = urllib.request.Request(
        "http://127.0.0.1:8000/v1/chat/completions",
        data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        started = time.monotonic()
        with opener.open(request, timeout=60) as response:
            data = response.read(1048577)
            if len(data) > 1048576 or response.status != 200:
                raise ValueError
            payload = json.loads(data)
            if payload["model"] != model or payload["object"] != "chat.completion":
                raise ValueError
            message = payload["choices"][0]["message"]
            content = message["content"]
            if message["role"] != "assistant" or not isinstance(content, str):
                raise ValueError
            usage = payload.get("usage")
            if usage is not None and any(
                type(usage.get(k)) is not int or usage[k] < 0
                for k in ("prompt_tokens", "completion_tokens", "total_tokens")
            ):
                raise ValueError
            safe_content = "".join(c for c in content if c in "\n\t" or ord(c) >= 32)
            print("Gateway status:", response.status)
            print("Model:", model)
            print("Text:", safe_content)
            for label, key_name in (
                ("Prompt tokens", "prompt_tokens"),
                ("Completion tokens", "completion_tokens"),
                ("Total tokens", "total_tokens"),
            ):
                print(f"{label}:", usage[key_name] if usage is not None else "unavailable")
            print("Duration (ms):", round((time.monotonic() - started) * 1000))
    except (urllib.error.URLError, ValueError, KeyError, TypeError, IndexError, UnicodeDecodeError):
        sys.exit("Smoke test failed; inspect only sanitized gateway errors.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="One opt-in local gateway smoke request")
    parser.add_argument("--model", help="Configured public model alias")
    main(parser.parse_args().model)
