"""Shared offline setup for the H03 agent examples (synthetic data only).

The real gateway application runs in-process; every provider is a scripted synthetic
model from the test harness (``tests/agent_harness``), reached through an
``httpx.MockTransport``. No socket is opened: network access is blocked before anything
else runs. The setup refuses to run if any ``ZEROCOST_*`` variable is set, so the
owner's configuration, keys and databases can never be picked up. The quota ledger
lives in a temporary directory that is removed at the end.
"""

import os
import socket
import sys
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _guard():
    if any(name.startswith("ZEROCOST_") for name in os.environ):
        sys.exit("refusing to run: unset every ZEROCOST_* variable (offline example only)")

    def forbidden(*args, **kwargs):
        raise RuntimeError("network access is not allowed in this offline example")

    socket.socket.connect = forbidden
    socket.socket.connect_ex = forbidden
    socket.create_connection = forbidden
    socket.getaddrinfo = forbidden
    sys.path.insert(0, str(ROOT / "tests"))


_guard()

import httpx  # noqa: E402
from agent_harness import gateway as gw  # noqa: E402
from agent_harness.synthetic import synthetic_registry, synthetic_settings  # noqa: E402
from agent_harness.tools import Toolbox, ToolError  # noqa: E402,F401
from agent_harness.upstream import ScriptedModel  # noqa: E402

HOSTS = {"groq": "api.groq.com", "openrouter": "openrouter.ai", "gemini": "generativelanguage"}


class Upstreams:
    """One scripted synthetic model per provider, selected by the request host."""

    def __init__(self, scripts):
        self.models = {
            provider: ScriptedModel(script, wire="gemini" if provider == "gemini" else "openai")
            for provider, script in scripts.items()
        }

    def transport(self):
        async def handler(request):
            for provider, model in self.models.items():
                if HOSTS[provider] in request.url.host:
                    return await model(request)
            raise RuntimeError("no synthetic provider for this request")

        return httpx.MockTransport(handler)


@asynccontextmanager
async def offline_gateway(
    scripts, capabilities=None, configure=None, *, extend=None, output_tokens=512
):
    """The real gateway over synthetic providers.

    ``scripts`` maps a provider (``groq``, ``gemini``, ``openrouter``) to its scripted
    answers; ``capabilities`` maps a provider to the capability names asserted for its
    synthetic model (defaults: tool calling and tool history); ``configure`` maps a
    provider to extra ``agent_harness.gateway.configure`` arguments, for example a
    request capacity; ``extend`` may change the registry further (for example add a
    virtual alias). ``output_tokens`` is the explicit gateway output cap
    (``ZEROCOST_MAX_OUTPUT_TOKENS``) used by the example.
    """
    registry = synthetic_registry()
    for provider in scripts:
        gw.configure(
            registry,
            provider,
            (capabilities or {}).get(provider, gw.AGENT_CAPABILITIES),
            **(configure or {}).get(provider, {}),
        )
    if extend:
        extend(registry)
    with tempfile.TemporaryDirectory(prefix="zcgw-agent-example-") as directory:
        settings = synthetic_settings(Path(directory)).model_copy(
            update={"max_output_tokens": output_tokens}
        )
        yield gw.build(registry, settings, Upstreams(scripts), provider=None)


def report(name, ok, **facts):
    details = ", ".join(f"{key}={value}" for key, value in facts.items())
    print(f"{name}: {'PASS' if ok else 'FAIL'} ({details})")
    if not ok:
        sys.exit(1)


def run_tool(toolbox, name, arguments):
    """Run one allowlisted synthetic tool; a refused call becomes a fixed error object."""
    try:
        return toolbox.execute(name, arguments)
    except ToolError as error:
        return '{"error":"%s"}' % error.code
