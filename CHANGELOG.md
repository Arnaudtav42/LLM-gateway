# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-07

First public release. **Experimental:** suitable for single-machine development and evaluation by developers who control their own provider accounts. Source only: no package or prebuilt image is published.

### Added

- OpenAI-compatible endpoints: `POST /v1/chat/completions` and `GET /v1/models`, protected by a bearer gateway key. Public `GET /health` and `GET /version`; authenticated `GET /metrics` (Prometheus text format).
- Provider registry with per-target credential references and explicit evidence for free tier, billing and quota scopes. Adapters for Groq (LiteLLM), Gemini (native API) and OpenRouter (httpx). Every provider is disabled by default.
- Zero-cost guard: requests are refused unless authorization, model approval, pricing and billing evidence are current. There is no paid fallback.
- Transactional SQLite quota ledger. It supports request, token and concurrency limits over multiple scopes, atomic reservations bound to each provider dispatch, conservative `UNKNOWN` charging for ambiguous outcomes, and crash recovery.
- Deterministic routing through virtual models, with bounded, explicitly authorized fallback after an upstream HTTP 429 and physical-alias pinning for agent turns.
- Agent support: client-executed function tools, tool results, OpenAI-compatible SSE streaming and bounded structured output (`json_object`, a safe `json_schema` subset), each enabled per model. Native Gemini tool continuation is available with `gemini_signature_policy`. The gateway never executes tools.
- Execution modes: deterministic offline `mock` (the default), `live`, encrypted `record` with explicit consent, and offline `replay`. An opt-in exact response cache is available in `live` mode.
- Protected storage: an AES-GCM envelope, principal-bound entries and a local administration CLI.
- Operations: read-only `doctor` diagnostics, a quota recovery CLI, an opt-in transactional quota audit history with an outbox, and process-local metrics with fixed labels and no external telemetry.
- Container image, built locally from the source: non-root (uid 10001), designed for a read-only root filesystem with no capabilities and `no-new-privileges`. It has an offline synthetic validation script and ships third-party licence notices in `/app/licenses/`.

### Distribution

- **Source only.** v0.1.0 is distributed as source code: there is no prebuilt container image, container-registry package or PyPI package, and no wheel or sdist is attached to the release.
- Prebuilt image distribution stays blocked until the project decides how to meet the GPL and LGPL source obligations for the Debian packages in the image ([docs/OPERATIONS.md §7](docs/OPERATIONS.md#7-distribution-notices-in-the-container-image)).
- The sdist excludes the agent instructions (`AGENTS.md`, `CLAUDE.md`) and the milestone validation reports, which remain in the repository.

### Security

- Fail-closed authorization before every provider attempt and before every cache hit.
- Provider responses are bounded: the gateway requests identity encoding, refuses compressed or oversized bodies, and caps bodies at 1 MiB.
- Request, tool, schema and output limits have fixed hard ceilings. Error messages are sanitized.
- Container base images are pinned by digest. The image carries patched OpenSSL 3.5.10 and contains no pip.
- A security audit (M09.1) found no unresolved applicable HIGH or CRITICAL issue in project code. Residual Debian base-image findings have no fix available and are documented in [docs/milestones/M09_1_VALIDATION_REPORT.md](docs/milestones/M09_1_VALIDATION_REPORT.md).

### Supported providers (owner-reported live evidence, one model each)

- Groq `openai/gpt-oss-20b`: text, tools, text streaming and streamed tool calls.
- Gemini `gemini-3.5-flash-lite`: text and native non-streaming tool continuation.
- OpenRouter: text with one free model.

See [docs/CAPABILITIES.md](docs/CAPABILITIES.md).

### Deferred

- Gemini text streaming and tool streaming.
- OpenRouter tool calling and streaming.
- Complete streaming agent loops, which were not tested live.
- Upstream 429 fallback against real providers (verified offline only).
- RECORD and the exact cache against real providers (verified offline only).
- Hot reload of the registry.

### Known limitations

- Zero cost is enforced by local checks on owner-attested evidence. It is not guaranteed: provider billing is outside the gateway's control.
- Single machine, local filesystem, and one gateway key per trust domain.
- Local counters are not provider truth. Gemini continuation state is held in process memory.
- No secure deletion in protected storage. Audit metadata is not encrypted.
- Not a prompt-injection defence. No external penetration test or certification has been performed.

[Unreleased]: https://github.com/Arnaudtav42/LLM-gateway/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/Arnaudtav42/LLM-gateway/releases/tag/v0.1.0
