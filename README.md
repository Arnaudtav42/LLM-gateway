# ZeroCost LLM Gateway

A self-hosted modular gateway for authorized free-tier remote LLM inference. It does not host models. M06 adds client-executed function tools, bounded structured output, OpenAI-compatible SSE and opt-in Gemini native tool continuation for explicitly asserted models (offline verified only). M05 consolidates zero-cost authorization and binds reservations to their intended dispatch. M04 adds deterministic virtual-model routing and explicitly constrained fallback. M03 adds persistent local quota accounting, atomic reservations and recovery. M02 adds a configuration-driven registry, target-bound credentials and Groq, Gemini and OpenRouter adapters to the OpenAI-compatible text API. No provider is enabled by default. M00–M05 are owner-validated within their offline scope. M06 and M06.1 are owner-VALIDATED within a scoped v0.1.0 capability matrix and M06.2 is VALIDATED (owner decision, 2026-12-04). The owner-operated live campaign did not meet its original zero-`UNKNOWN` criterion; the owner accepted the narrower scope. The [capability matrix](docs/milestones/M06_VALIDATION_REPORT.md) lists what passed live and what is deferred (see the [roadmap](docs/ROADMAP.md)). Provider compatibility beyond that matrix, exact usage reconciliation and zero cost are not guaranteed: free-tier eligibility and billing remain owner responsibilities.

## Install and run

Install Python 3.12 and [uv](https://docs.astral.sh/uv/):

```sh
uv sync --locked --all-groups
uv run --locked uvicorn zerocost_gateway.main:app --host 127.0.0.1 --port 8000
```

`GET /health` and `GET /version` remain public. `GET /v1/models` and `POST /v1/chat/completions` require `Authorization: Bearer <gateway key>`, configured separately as `ZEROCOST_GATEWAY_API_KEY`. An unset key blocks protected endpoints. The service can start without keys or external network access. `.env.example` is illustrative and not automatically loaded.

`/v1/models` lists configured, authorized and policy-eligible aliases; a listing does not guarantee remaining quota. Completion supports text, function tools, tool results and OpenAI-compatible SSE for explicitly enabled compatible registry models. JSON-object and a bounded subset of JSON Schema output are available for explicitly verified models. Gemini tool continuation requires an explicit per-model `gemini_signature_policy` and is non-streaming only; without it, and for other unsupported combinations, requests fail closed. Requests, tools and output tokens have finite limits. Usage is `null` when unavailable. Errors use `{"error":{"message":...,"type":...,"code":...,"param":null}}`; client authentication failures are 401, provider authentication failures are 502, and policy rejections are 403.

## Live configuration and billing

Live use requires an authorized account and credential and independent verification of current model availability, account free-tier eligibility, effective provider-side billing protection and quota scopes. Configuration must bind current evidence to the exact target. See [.env.example](.env.example) and [registry setup](docs/M02_CONFIGURATION.md). The guard rejects stale or missing verification, unapproved models, unknown policies, invalid secrets, disabled live execution and enabled paid fallback. Mock and replay are offline and cannot execute live; record is an explicitly consented live mode. It does **not** independently check the provider account or verify that the evidence exists. A local Boolean or evidence string is not proof of provider-side protection. SQLite quotas enforce configured local limits but cannot see provider usage from other clients.

On 2026-12-01, [Groq's model list](https://console.groq.com/docs/models) included `openai/gpt-oss-20b`, its [rate-limit documentation](https://console.groq.com/docs/rate-limits) showed a free-plan entry, and its [LiteLLM documentation](https://console.groq.com/docs/litellm) showed the `groq/` provider prefix. [Billing documentation](https://console.groq.com/docs/billing-faqs) distinguishes Free and paid Developer plans. None verifies a particular account. The implementation uses the official Groq API endpoint. The owner reports that a localhost smoke request returned HTTP 200 and subsequently appeared on the Groq usage dashboard. This was not independently observed; no response content, latency or token usage was supplied.

Strict zero-cost operation requires effective provider-side billing controls. Local checks and estimates cannot guarantee that an external provider will not charge. See [SECURITY.md](docs/SECURITY.md).

For the current owner-operated, provider-by-provider live validation procedure, see [docs/LIVE_VALIDATION.md](docs/LIVE_VALIDATION.md). For the original M01 owner-attested localhost-only path, see the [M01-V.1 validation report](docs/milestones/M01_VALIDATION_REPORT.md). It documents scoped evidence, expiry, a dedicated loopback launcher, hidden local credential entry, and the one-request smoke command. Do not run it in CI. The normal application entry point does not permit owner-attested execution.

## Multi-provider registry (M02)

[Registry setup](docs/M02_CONFIGURATION.md) describes accounts, optional projects, environment secret references, explicit targets, shared quota-scope associations, provider-specific evidence and an owner-only smoke command. Set `ZEROCOST_REGISTRY_FILE` to opt in; otherwise the existing M01 Groq environment configuration continues to work. The [example](config/gateway.example.yaml) is illustrative and disabled. Gemini and OpenRouter require separate account/model evidence and credentials; neither has been live verified. Registry changes require restart. The smoke client accepts `--model <public-alias>`.

## Quota configuration

Live execution now requires explicitly configured quota scopes and limits, including on the legacy Groq path. See [M03 quotas](docs/M03_QUOTAS.md) for the mandatory migration, SQLite persistence, estimator limitations and local read-only inspection. Local counters are not authoritative provider usage; no quota values in the examples describe a real provider.

## Security configuration (M05)

[Dispatch security and migration](docs/M05_SECURITY.md) describes the common evidence policy, new legacy and OpenRouter verification fields, target-bound reservations, and safe operator recovery. Existing configurations require review before live use; the gateway cannot independently guarantee provider billing protection.

## Virtual models and routing

[Routing setup](docs/M04_ROUTING.md) documents explicit virtual aliases, mandatory checks, strategy weights, attempt and deadline limits, conservative fallback and read-only inspection. The response `model` is the selected physical public alias. Examples are disabled, and real-provider routing has not been live-verified.

## Agent compatibility (M06, VALIDATED within the scoped v0.1.0 matrix)

[Agent setup and limitations](docs/M06_AGENT_COMPATIBILITY.md) describes model-specific capability assertions, local tool execution, physical-alias pinning, structured outputs, stream accounting and owner-only examples. Gemini non-streaming tool continuation uses opt-in native metadata preservation; Gemini tool streaming remains disabled.

Live owner-reported results:
- **Passed live:** Groq text, non-streaming tools, text streaming and streamed tool-call reconstruction; Gemini text and native non-streaming tool continuation; OpenRouter Flint text; virtual text and agent routing on Groq.
- **Deferred:** Gemini text streaming, OpenRouter tool calling and OpenRouter streaming. OpenRouter Nemotron is not a validated release target.

Automated tests never use live providers.

## OpenAI SDK example

With the separate OpenAI Python SDK installed and an authorized target configured:

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8000/v1",
    api_key=os.environ["ZEROCOST_GATEWAY_API_KEY"],
    max_retries=0,
)
response = client.chat.completions.create(
    model=os.environ["ZEROCOST_PUBLIC_MODEL"],
    messages=[{"role": "user", "content": "Hello"}],
    max_tokens=64,
)
print(response.choices[0].message.content)
```

## Tests and Docker

```sh
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -v
docker compose up --build
```

### Offline mock (M07.1)

`ZEROCOST_EXECUTION_MODE=mock` is the default. It is fully synthetic: it needs no provider key and makes no network call. Only the gateway key is required:

```sh
ZEROCOST_GATEWAY_API_KEY=<any-local-test-value> uvicorn zerocost_gateway.main:app --host 127.0.0.1 --port 8000
ZEROCOST_GATEWAY_API_KEY=<same-value> python examples/mock_offline.py            # OpenAI SDK
ZEROCOST_GATEWAY_API_KEY=<same-value> python examples/mock_offline.py --client langchain
```

Scenario aliases: `mock-text`, `mock-agent`, `mock-json`, `mock-rate-limit`, `mock-unavailable`, `mock-timeout`, `mock-invalid`, `mock-truncated`. Responses carry `X-ZeroCost-Synthetic: mock` and report `usage: null`. The prefix `mock-` is reserved: live registry and legacy aliases using it are refused at startup. Streaming is not mocked. See [execution modes](docs/ARCHITECTURE.md#m071-execution-modes-and-deterministic-mock).

### Protected storage foundation (M07.2)

`src/zerocost_gateway/storage/` contains encrypted, principal-bound storage primitives. It is **disabled by default**; RECORD and REPLAY (M07.3) and the opt-in LIVE exact cache (M07.4) use it. Generate a synthetic or test key with `python -m zerocost_gateway.storage.keygen`, and store real keys like credentials, outside the repository. See [ARCHITECTURE](docs/ARCHITECTURE.md#m072-protected-storage-foundation) and [SECURITY](docs/SECURITY.md#m072-protected-storage-threat-model).

### Record and offline replay (M07.3)

`ZEROCOST_EXECUTION_MODE=record` runs the normal live pipeline and stores eligible completions (non-streaming text or validated JSON, no tools, complete, `COMMITTED` accounting) in the protected store. It needs every live setting plus `ZEROCOST_RECORDING_CONSENT=true` and protected storage. Completion text can be sensitive even when encrypted: record only workloads you are authorized to keep. Responses carry `X-ZeroCost-Recording: recorded` or `not_recorded` with a reason.

`ZEROCOST_EXECUTION_MODE=replay` serves those exact recordings offline for the aliases listed in `ZEROCOST_REPLAY_ALIASES` (JSON list), with no provider key, quota or network. Responses carry `X-ZeroCost-Synthetic: replay` and `usage: null`; a changed request is a 404 `replay_not_found`. Replay is not a cache. Offline demonstration (synthetic, in-process):

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/record_replay_offline.py
```

See [ARCHITECTURE](docs/ARCHITECTURE.md#m073-secure-record-and-offline-replay) and [SECURITY](docs/SECURITY.md#m073-record-and-replay-threat-model).

### Exact cache and storage administration (M07.4)

In LIVE mode, `ZEROCOST_CACHE_ENABLED=true` with `ZEROCOST_CACHE_CONSENT=true` and protected storage enables an exact completion cache. It covers non-streaming text and validated JSON without tools. Every hit is re-authorized against the current zero-cost policy and evidence. A hit makes no provider call and no quota reservation, and it reports `usage: null` with `X-ZeroCost-Cache: hit`. A hit reuses one earlier sampled answer: do not enable the cache when every call needs fresh sampling. The cache is refused in MOCK, REPLAY and RECORD.

`python -m zerocost_gateway.storage.admin {stats,list,delete,cleanup,purge}` administers protected entries locally. It shows metadata only and is limited to the principal of `ZEROCOST_GATEWAY_API_KEY`. Keys come from the environment. It deletes single entries, never files. Offline demonstration (synthetic, in-process):

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/exact_cache_offline.py
```

See [ARCHITECTURE](docs/ARCHITECTURE.md#m074-exact-cache-live-opt-in) and [SECURITY](docs/SECURITY.md#m074-exact-cache-and-storage-administration-threat-model).

`sh scripts/validate_docker.sh` reproducibly validates the image offline with synthetic data ([details](docs/TESTING.md#m06-v-operational-validation)). Tests block socket connections and DNS and use injected fake providers or HTTP mock transports; they require no credentials. Compose binds localhost only. Building requires the base images and locked packages. The gateway image runs as a non-root user.

## Metrics (M08.1)

`GET /metrics` returns process-local gateway metrics in the Prometheus text format, and requires the gateway key:

```sh
curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" http://127.0.0.1:8000/metrics
```

It covers requests, status classes, sanitized error codes, in-flight requests and durations; upstream attempts and their latency; quota transitions reported by the ledger; confirmed provider tokens; and cache, replay, recording and mock outcomes. Labels come from fixed sets: never prompts, aliases, keys or identifiers. Counters reset when the process restarts, and each worker has its own. Metrics are not quota accounting or billing evidence. There is no external telemetry. Offline demonstration:

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/metrics_offline.py
```

See [ARCHITECTURE](docs/ARCHITECTURE.md#m081-observability-and-metrics) and [SECURITY](docs/SECURITY.md#m081-metrics-privacy-and-trust-boundary).

## Quota audit history (M08.2)

Opt-in, LIVE and RECORD only. With `ZEROCOST_AUDIT_ENABLED=true` and an owner-only `ZEROCOST_AUDIT_DATABASE`, every quota ledger transition is written to an outbox in the same transaction. It is then delivered at least once, without duplicates, to a separate audit database, where UNKNOWN reservations remain after the ledger prunes them. The history holds sanitized events only (states, reasons, amounts, provider token counts), never prompts, keys or identifiers of targets or accounts. It never affects enforcement: if the outbox fills, only new reservations are refused (`audit_backpressure`), and accepted requests always reconcile. Enabling it migrates the ledger to schema v5 (additive, never downgraded; older gateway versions refuse v5, so back up the ledger first if you may roll back). Retention is 30 days by default and is applied by an explicit cleanup. `deactivate --confirm END_AUDIT_COVERAGE` is refused while events are pending or work is open.

```sh
python -m zerocost_gateway.audit.admin status
python -m zerocost_gateway.audit.admin drain
python -m zerocost_gateway.audit.admin history --limit 20
python -m zerocost_gateway.audit.admin export > audit.jsonl
python -m zerocost_gateway.audit.admin cleanup --confirm
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/audit_offline.py   # offline demo
```

See [ARCHITECTURE](docs/ARCHITECTURE.md#m082-durable-quota-audit-history) and [SECURITY](docs/SECURITY.md#m082-quota-audit-history-privacy-integrity-and-failure-model).

## Operator diagnostics (M08.3)

`python -m zerocost_gateway.doctor` checks configuration, evidence, quota, protected storage and audit health without changing anything. It never migrates, recovers, renews, drains, decrypts or contacts a provider. Each check is OK, WARNING, ERROR, DISABLED, NOT_APPLICABLE or NOT_VERIFIED, with a basis (local fact, owner-attested, recorded evidence). Quota figures are local accounting with UTC reset and release times. `--json` gives a versioned contract. Exit codes are 0 OK, 1 WARNING, 2 ERROR, 3 internal failure and 64 usage.

Unresolved reservations are recovered explicitly, with the gateway stopped and a backup taken:

```sh
python -m zerocost_gateway.doctor --json
python -m zerocost_gateway.quotas.admin unresolved
python -m zerocost_gateway.quotas.admin preview --reservation <id>
python -m zerocost_gateway.quotas.admin recover-orphans --confirm RECOVER_ORPHANED_DISPATCHES
python -m zerocost_gateway.quotas.admin release-slot --reservation <id> --confirm CONFIRMED_TERMINAL_PROVIDER_REQUEST
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/doctor_offline.py   # offline demo
```

`release-slot` frees only the concurrent slot of an UNKNOWN reservation; its conservative charge stays until the window releases it. See [OPERATIONS](docs/OPERATIONS.md) for the workflow, backups and maintenance.

## Reliability (M08.4)

Failures stay conservative. A lost response, a killed gateway or a failed reconciliation is charged as UNKNOWN at its estimate, never as zero, and is never retried. Audit, metrics and storage failures never cause a retry, a fallback or an accounting reset. The ledger refuses a clock that steps behind its last committed time. Demo and tests: `env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/reliability_offline.py` and `tests/integration/test_reliability_m08.py`. Operational notes are in [OPERATIONS](docs/OPERATIONS.md#5-reliability-notes-m084).

## Scope and license

The registry is startup-loaded. Hot reload and the exact cache are not implemented; RECORD and REPLAY are described above. Automatic fallback is limited to explicitly authorized independent targets after provider 429 and never after streamed bytes. Fake responses exist only for explicit test injection. See [architecture](docs/ARCHITECTURE.md), [requirements](docs/REQUIREMENTS.md), [testing](docs/TESTING.md), and [roadmap](docs/ROADMAP.md). LangChain is an optional example dependency, not a gateway runtime dependency.

Licensed under the [Apache License, Version 2.0](LICENSE). Copyright 2026 Arnaudtav42; see [NOTICE](NOTICE). Third-party dependencies keep their own licenses.
