# ZeroCost LLM Gateway

**Develop, test and run LLM-powered applications with explicit cost controls.**

ZeroCost LLM Gateway is a self-hosted, security-focused gateway that speaks the OpenAI chat-completions API and sends requests to free-tier LLM providers. It enforces transactional quotas, and it adds deterministic mock execution, encrypted recording and replay, and exact response caching.

> **Status: v0.1.0, experimental.** This is a single-machine tool for developers who control their own provider accounts. It is not a production-certified security product, it cannot guarantee that a provider will never charge you, and it does not implement every OpenAI endpoint.
>
> **Distribution: source only.** v0.1.0 is published as source code in this repository. No prebuilt container image, container-registry package or PyPI package is published, and no wheel or sdist is attached to the release. Build and run everything from the source, including the Docker image.

## Why

Free-tier LLM APIs are useful for prototypes, agents and tests, but each one has its own limits, rules and billing conditions. Mistakes are easy to make: a retry loop, a misrouted fallback, a request sent to a paid model. This gateway puts one fail-closed checkpoint between your application and those providers:

- **Requests are refused unless every check passes:** the target is authorized, the model is approved, and free-tier and billing evidence is current. There is never a fallback to a paid provider.
- **Every provider attempt is charged against a local SQLite quota ledger before it is sent.** It is reconciled afterwards, and ambiguous outcomes stay conservatively charged.
- **Your application can be developed and tested fully offline,** against a deterministic mock or exact replays of earlier responses.

It is intended for individual developers and small teams who run the gateway on their own machine or a host they trust.

## Main capabilities

- **OpenAI-compatible API:** `/v1/chat/completions` and `/v1/models`, plus `/health`, `/version` and authenticated `/metrics`.
- **Providers:** Groq (through LiteLLM), Gemini (native API) and OpenRouter, all configured from a registry with per-target credential references.
- **Quotas:** multi-scope limits (requests, tokens, concurrency) with atomic reservations bound to each dispatch, crash recovery and an operator recovery CLI.
- **Routing:** deterministic virtual models with explicit, bounded fallback between independent, authorized targets.
- **Agent support:** client-executed function tools, tool results, SSE streaming and bounded structured output, each enabled per model. The gateway never runs tools.
- **Offline modes:** MOCK, plus encrypted RECORD and offline REPLAY. An opt-in exact cache is available in LIVE mode.
- **Operations:** read-only `doctor` diagnostics, an optional transactional quota audit history, and process-local metrics with no external telemetry.

## Execution modes

| Mode | Network | Use |
| --- | --- | --- |
| `mock` (default) | none | Deterministic synthetic responses for development and tests. No provider key. |
| `live` | provider APIs | Real inference through authorized targets, guarded by quotas and evidence. |
| `record` | provider APIs | `live`, plus encrypted storage of eligible responses. Requires explicit consent. |
| `replay` | none | Serves recorded responses exactly, offline. A changed request is a miss. |

The exact cache is an opt-in addition to `live` mode only. Details: [Architecture](docs/ARCHITECTURE.md).

## Quickstart (offline, no provider account)

This quickstart uses MOCK mode. It needs no provider key, account, payment method or hosted LLM. Every response comes from a synthetic engine, not a language model: it carries the header `X-ZeroCost-Synthetic: mock`, `"usage": null` and `"system_fingerprint": "zerocost-mock-v1"`.

**Prerequisites:** Git, [uv](https://docs.astral.sh/uv/) and `curl`. uv installs Python 3.12 if it is missing.

```sh
git clone https://github.com/Arnaudtav42/LLM-gateway.git zerocost-gateway
cd zerocost-gateway
uv sync --locked --all-groups
```

**Start the gateway.** The *gateway key* below is a local secret that your clients send to the gateway. It is **not** a provider API key. Generate a fresh one, and never reuse a published example value:

```sh
export ZEROCOST_EXECUTION_MODE=mock
export ZEROCOST_GATEWAY_API_KEY="$(uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --locked uvicorn zerocost_gateway.main:app --host 127.0.0.1 --port 8000
```

Settings come only from `ZEROCOST_*` environment variables; no `.env` file is loaded. Before you start, check that your shell exports no other `ZEROCOST_*` variable (`env | grep ZEROCOST_`).

**In a second terminal,** export the same `ZEROCOST_GATEWAY_API_KEY` value, then:

```sh
curl -s http://127.0.0.1:8000/health
curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" http://127.0.0.1:8000/v1/models
curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model": "mock-text", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 32}' \
  http://127.0.0.1:8000/v1/chat/completions
```

The completion returns `"content": "Synthetic response from the ZeroCost mock engine."`.

**OpenAI SDK and LangChain:** the bundled example runs text, a two-turn tool call, JSON output and two error scenarios. It refuses to continue if a response is not marked synthetic.

```sh
uv run --locked python examples/mock_offline.py
uv run --locked python examples/mock_offline.py --client langchain   # optional
```

**Stop:** press `Ctrl+C` in the gateway terminal.

**With Docker Compose instead.** Compose builds the image locally from this checkout; no prebuilt image is published. It binds `127.0.0.1:8000` and runs with a read-only root filesystem, no capabilities and a non-root user:

```sh
export ZEROCOST_GATEWAY_API_KEY="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker compose up --build --wait
docker compose down        # add -v to also delete the quota-data volume
```

Mock aliases: `mock-text`, `mock-agent`, `mock-json`, `mock-rate-limit`, `mock-unavailable`, `mock-timeout`, `mock-invalid` and `mock-truncated`.

## OpenAI SDK compatibility

Point any OpenAI client at the gateway, and use the gateway key as the API key:

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key=os.environ["ZEROCOST_GATEWAY_API_KEY"],
    max_retries=0,
)
reply = client.chat.completions.create(
    model="mock-text",
    messages=[{"role": "user", "content": "Hello"}],
    max_tokens=32,
)
print(reply.choices[0].message.content)
```

Only chat completions and model listing are implemented; embeddings, images, audio and the Assistants or Responses APIs are not. Unsupported parameters are refused, not ignored.

## Minimal agent example

The gateway returns tool calls. Your code runs the tool and sends the result back:

```python
tools = [
    {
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
]
messages = [{"role": "user", "content": "Weather in Paris?"}]

first = client.chat.completions.create(
    model="mock-agent", messages=messages, tools=tools, tool_choice="auto", max_tokens=64
)
call = first.choices[0].message.tool_calls[0]
messages += [
    first.choices[0].message,
    {"role": "tool", "tool_call_id": call.id, "content": "Paris is sunny."},
]
final = client.chat.completions.create(
    model="mock-agent", messages=messages, tools=tools, max_tokens=64
)
print(final.choices[0].message.content)
```

`examples/mock_offline.py` contains the complete, tested version.

## Providers and capability boundaries

The v0.1.0 live evidence is narrow. In an owner-operated campaign on 2026-12-04, one free-tier model per provider was tested (owner-reported, not independently observed):

| Provider (tested model) | Validated live | Deferred or disabled |
| --- | --- | --- |
| Groq (`openai/gpt-oss-20b`) | text, two-turn tools, text streaming, streamed tool calls | complete streaming agent loop (not live-tested) |
| Gemini (`gemini-3.5-flash-lite`) | text, native non-streaming tool continuation | text streaming, tool streaming |
| OpenRouter (one free "Flint" model) | text | tool calling, streaming |

Structured output, RECORD, REPLAY and the exact cache are verified offline only. Results for one model do not carry over to other models, and providers change models, limits and terms on their own schedule. Full matrix: [docs/CAPABILITIES.md](docs/CAPABILITIES.md).

## Security and cost-control assumptions

- **Zero cost is enforced locally, not guaranteed.** Free-tier status, billing protection and quota limits are *attested by you* in the configuration. The gateway checks that this evidence exists and is current, but it cannot see your provider account. Use the billing controls each provider offers.
- **One deployment, one trust domain:** one machine, a local filesystem, and a single gateway key shared by every client of that instance.
- **Fail closed:** missing evidence, an unknown policy, an expired verification or an ambiguous provider failure stops the request. It never triggers a silent retry or a paid fallback.
- **Model output is untrusted data.** The gateway bounds sizes and never executes tools, but it is **not** a prompt-injection defence.
- **Using this gateway does not change provider rules.** Respect each provider's terms; the gateway must not be used to evade quotas or account restrictions.

Read [docs/SECURITY.md](docs/SECURITY.md) before any live use.

## Documentation

| Topic | Document |
| --- | --- |
| Architecture and request lifecycle | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| Provider capability matrix | [docs/CAPABILITIES.md](docs/CAPABILITIES.md) |
| Security model and limitations | [docs/SECURITY.md](docs/SECURITY.md) |
| Operations: diagnostics, recovery, backups, image updates | [docs/OPERATIONS.md](docs/OPERATIONS.md) |
| Registry and providers | [docs/M02_CONFIGURATION.md](docs/M02_CONFIGURATION.md) |
| Quotas | [docs/M03_QUOTAS.md](docs/M03_QUOTAS.md) |
| Routing | [docs/M04_ROUTING.md](docs/M04_ROUTING.md) |
| Dispatch security | [docs/M05_SECURITY.md](docs/M05_SECURITY.md) |
| Agents, tools, streaming | [docs/M06_AGENT_COMPATIBILITY.md](docs/M06_AGENT_COMPATIBILITY.md) |
| Owner-operated live validation | [docs/LIVE_VALIDATION.md](docs/LIVE_VALIDATION.md) |
| Testing strategy | [docs/TESTING.md](docs/TESTING.md) |
| Roadmap and milestone reports | [docs/ROADMAP.md](docs/ROADMAP.md), [docs/milestones/](docs/milestones/) |
| Changes | [CHANGELOG.md](CHANGELOG.md) |

## Known limitations

- Single process, single machine. SQLite needs a local filesystem; network filesystems are unsupported.
- Local counters are not provider truth. Usage from other clients of the same account is invisible.
- The registry loads at startup; changes need a restart.
- Gemini continuation state is held in process memory and lost on restart.
- Protected storage offers no secure deletion. The audit history keeps sanitized metadata only, and that metadata is not encrypted.
- How real providers react to `Accept-Encoding: identity`, the 1 MiB response cap, and recovery after physical storage failure are not verified.
- No external penetration test or independent certification has been performed.
- Container builds have been run and validated offline on linux/arm64 (locally) and on GitHub's hosted `ubuntu-latest` runner (x86-64) in CI. Vulnerability scans of the image covered the arm64 build only.

See [docs/SECURITY.md](docs/SECURITY.md) for the complete list.

## Development and contributing

```sh
uv sync --locked --all-groups
uv run --locked pytest -q            # offline; sockets and DNS are blocked
uv run --locked ruff check .
uv run --locked ruff format --check .
sh scripts/validate_docker.sh        # optional, needs Docker; synthetic and offline
```

No provider credential is needed for any of these. Read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and [docs/SECURITY.md](docs/SECURITY.md#reporting-a-vulnerability) before reporting a vulnerability.

## Licence

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE). Third-party dependencies keep their own licences; an image you build ships their notices under `/app/licenses/`. If you **redistribute** a built image, the licence obligations of its contents, including making the source of its GPL and LGPL Debian packages available, are yours: read [OPERATIONS.md §7](docs/OPERATIONS.md#7-distribution-notices-in-the-container-image) first.
