# M01 — Core Gateway & Provider Abstraction report

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

> Historical snapshot: statements below about live inference not being verified describe the time of the original report. The later owner-confirmed Groq evidence is recorded at the end of this file; it does not constitute formal milestone validation.

## 1. Executive summary

**Status: READY_FOR_REVIEW for offline implementation.** Authenticated non-streaming OpenAI-compatible text endpoints, a single static Groq target, a provider abstraction, a LiteLLM adapter, a deterministic injected fake and a basic fail-closed guard are implemented and tested offline. **Live Groq inference is NOT VERIFIED** and was not attempted. The owner explicitly authorized M01 development but did not explicitly mark M00 VALIDATED; M00 remains READY_FOR_REVIEW pending administrative validation. Apache 2.0 license confirmation is also pending. M02 has not begun.

## 2. Initial repository state

All M00 files were untracked and no Git commits existed. Git showed no tracked changes; existing untracked M00 files were retained. No unrelated files were intentionally modified. The project already had a local Python 3.12 environment and temporary uv 0.9.26 installation.

## 3. M00 baseline validation

Before implementation, `.venv/bin/ruff check .` and `.venv/bin/ruff format --check .` passed; `.venv/bin/pytest -v` passed **5 tests**, with one Starlette test-client deprecation warning. `docker compose config` passed. The M00 operational endpoint and setting tests remain, while the two old assertions that `/v1` paths returned 404 were updated to expect 401 for the newly protected endpoints.

## 4. Files created

- `src/zerocost_gateway/domain/contracts.py`, `domain/errors.py`, `core/service.py`.
- `src/zerocost_gateway/providers/base.py`, `providers/fake.py`, `providers/litellm_adapter.py`.
- `src/zerocost_gateway/security/credentials.py`, `security/guard.py`.
- `tests/conftest.py`, `tests/unit/test_gateway.py`, `tests/unit/test_litellm_adapter.py`, `tests/integration/test_api.py`.
- `examples/smoke_groq.py` and this report.

## 5. Files modified

`.dockerignore`, `.env.example`, `README.md`, `pyproject.toml`, `uv.lock`, the three `config/*.example.yaml` files, `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`, `src/zerocost_gateway/main.py`, `src/zerocost_gateway/settings.py`, and `tests/integration/test_app.py`. `AGENTS.md`, Dockerfile, Compose, workflow, license and M00 report remain unchanged. The Docker ignore rules were adjusted to include nested Python modules while retaining an allowlisted build context.

## 6. Architecture changes

FastAPI authenticates and validates bounded requests; an injected completion service resolves the single alias and target, checks policy, resolves its environment secret reference and invokes one provider. Domain contracts and guard do not depend on FastAPI or LiteLLM. The adapter fixes the official Groq URL and a single provider model. There is no router, provider fallback, database, quota accounting, public mock mode, or automatic account creation. The test fake is injected, never selected by a production endpoint.

## 7. Domain contracts

Typed message and completion request contracts accept only text system/user/assistant messages and allowlisted generation parameters. Domain structures represent a model, routing target (including account, optional project, credential and quota-scope identifiers and a secret reference, without API keys), result and optional actual token usage. A generated request ID is kept in the service for sanitized logging rather than being an input field. The M01 result contract represents a single choice rather than a general choices list. Both are deliberate minimal deviations from the suggested conceptual shape.

## 8. API endpoints

Public `/health` and `/version` are preserved. Bearer-protected `/v1/models` lists the configured eligible public alias, without promising quota availability; `/v1/chat/completions` accepts text, `model`, `max_tokens`, `temperature`, `top_p`, `stop` and `stream: false`. Unknown fields, streaming, tools and multimodal content fail validation. Requests and output tokens are bounded. Upstream usage is returned only when actually supplied; otherwise it is null. Account and credential identifiers are absent from public responses.

## 9. Provider abstraction

An async Protocol accepts a normalized request, target and separately resolved credential. FakeProvider supports deterministic text/usage, configurable normalized errors and an invocation count. LiteLLM uses `acompletion`, a fixed endpoint, finite timeout, zero retry settings and a custom single-attempt HTTP transport. The latter is necessary because the pinned LiteLLM HTTP handler contains a connection-error retry independent of the simple retry parameter. Tests exercise the actual SDK path with fake HTTP responses and connection/read/timeout errors; no automatic retry or fallback occurred. Raw usage is read from the original upstream JSON because library normalization may fill missing fields. A narrow compatibility workaround supplies `service_tier: null` only to LiteLLM when absent; the original response is retained for public normalization.

## 10. Groq integration

The implemented identifier is `groq/openai/gpt-oss-20b`, mapped by LiteLLM to the Groq model `openai/gpt-oss-20b` at `https://api.groq.com/openai/v1`. Groq documentation checked on 2026-12-01 lists the model and a free-plan limit entry, but provider policies change and this does not verify any account. No account or provider credential was supplied or used; live integration remains NOT VERIFIED.

## 11. Authentication implementation

A separate server-side gateway Bearer secret uses `hmac.compare_digest`; missing server configuration or invalid/missing credentials return a safe 401 and `WWW-Authenticate: Bearer`. No default key is supplied. Provider credentials are resolved separately via an environment-variable name, never returned or included in normalized errors. The service can start without either credential.

## 12. Zero Cost Guard implementation

Live calls require explicit live mode and enabled live inference, disabled paid fallback, an authorized target and approved Groq model, account and credential identifiers, free-only billing, verified eligibility and provider-side protection assertions, a private owner-evidence reference, an allowed official Groq URL and timezone-aware verification dates no more than 30 days apart and not expired. Missing or placeholder secrets fail before provider invocation; configured output limits also apply. Mock/replay/record settings never execute live. These metadata are operator assertions, not independent evidence that a provider will not charge; the owner must verify account eligibility and effective provider-side billing controls. There is no quota reservation or local quota counter.

## 13. Error handling

Safe OpenAI-shaped envelopes map invalid input to 400, client authentication to 401, unknown alias to 404, guard rejection to 403, provider authentication/malformed response to 502, rate limit to 429, unavailability to 503 and timeout to 504. Safe numeric `Retry-After` values are preserved. Raw upstream exception messages are not returned; the minimal structured request log excludes prompts, responses, keys and unknown model strings.

## 14. Dependencies added

LiteLLM **1.111.1** is explicitly pinned, HTTPX is now a direct runtime dependency, and OpenAI Python **3.61.0** is used for compatibility testing (also a LiteLLM transitive dependency). `uv.lock` resolves 74 packages; locked offline sync, Python 3.12 tests and a Python 3.12 container build passed. LiteLLM's large transitive dependency set is a trade-off. No LangChain or database was added. The build backend and base image tags are not fully digest-pinned; locked application dependencies are reproducible but the whole image is not bit-for-bit reproducible.

Reviewed LiteLLM's and PyPI's published 2026 supply-chain incident reports and the maintainer's security advisory index. The pinned release is outside the named compromised releases and PyPI reports provenance, but that is not proof of safety. No comprehensive automated advisory scan or artifact source audit was performed.

## 15. Tests added

The default test fixture blocks socket connections and DNS. Tests cover validation, supported and unsupported input, independent gateway authentication, missing key, secret resolution and isolation, fail-closed policy cases with zero provider calls, normalized error mapping, deterministic fake behavior and single invocation, sensitive logging, request limits, actual LiteLLM mock-transport success/failure paths, missing usage, malformed response, and an official OpenAI SDK call against in-process ASGI. No external provider access is required.

## 16. Commands actually executed

- Initial inspection: `git status --short --untracked-files=all`, `git log -1 --oneline` (no commits), reads of the requested M00 files, Python/Docker/uv inspection.
- Baseline: `.venv/bin/ruff check .`, `.venv/bin/ruff format --check .`, `.venv/bin/pytest -v`, `docker compose config`.
- Dependency resolution: `UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv/bin/uv sync --all-groups`; after changing the direct HTTPX declaration, `uv lock --offline` and `uv sync --locked --offline --all-groups` with the same temporary binary/cache. Network access was used to fetch packages, never to invoke inference.
- Iterative formatting, lint and pytest commands used `.venv/bin/ruff` and `.venv/bin/pytest`; temporary diagnostic scripts used only synthetic values and HTTPX mock transports.
- Final locked checks: temporary `uv sync --locked --offline --all-groups`, `uv run --locked --offline ruff check .`, `uv run --locked --offline ruff format --check .`, and `uv run --locked --offline pytest -q`, with the temporary uv cache/binary. uv ran outside the sandbox to avoid the M00 macOS system-configuration panic.
- Container: `docker compose config`, `docker compose build`, `docker run --rm -d --network none` with a synthetic gateway key, `docker exec` endpoint/UID checks and an in-container injected-fake API check, then `docker stop` to remove the temporary container.
- Targeted `rg` checks reviewed source/SDK behavior and common secret patterns; `git status --short --untracked-files=all` checked repository state.

## 17. Actual test results

Final locked offline lint and formatting passed; **61 tests passed**. Initial adapter tests exposed the LiteLLM optional `service_tier` issue and timeout normalization issue; these were corrected and rerun successfully. The final suite emitted no warning in the reported run. The initial M00 baseline warning was not reproduced in the final suite after dependency resolution added the newer test-client transport. A search for common key patterns returned no matches; it is not a comprehensive secret audit. No live inference calls were made.

## 18. Docker validation

Compose configuration and image build passed with locked runtime dependencies. A network-isolated container ran as UID 10001, served `/health` and `/version`, and returned an empty authenticated model list with no configured target. An in-container ASGI check using a synthetic, explicitly injected fake returned a successful completion with exactly one invocation. The temporary container was stopped and removed. Docker's scheduled health status and GitHub-hosted CI execution were not separately verified.

## 19. Provider documentation sources

Checked 2026-12-01: [Groq supported models](https://console.groq.com/docs/models), [Groq LiteLLM integration](https://console.groq.com/docs/litellm), [Groq rate limits](https://console.groq.com/docs/rate-limits), [Groq billing FAQ](https://console.groq.com/docs/billing-faqs), and [LiteLLM completion parameters](https://docs.litellm.ai/docs/completion/input). These document model identifiers, the provider prefix, free-plan limits, billing distinctions and retry parameters; none confirms account-specific eligibility or protection.

## 20. Live smoke test status

**NOT VERIFIED.** `examples/smoke_groq.py` is an explicit opt-in client of the normal local gateway and guard, with a short prompt and output bound. It was not executed, and no personal credential or account evidence was supplied. No end-to-end live readiness is claimed.

## 21. Security considerations

All live controls default to denial. Client and provider keys are separate; credentials stay server-side; tests use synthetic values and block outbound network. Provider responses are untrusted and errors sanitized. Official endpoint, disabled proxy environment, disabled redirects and single-attempt transport limit accidental rerouting or duplicate requests. A locally asserted verification status cannot prove that a provider cannot charge. Provider-side controls, current account eligibility, provider quotas and access policies must be independently verified by the owner. LiteLLM supply-chain exposure remains a material risk. No live quota management is implemented.

## 22. Specification deviations

The credential is passed as a separate provider-interface argument after secret resolution rather than stored in RoutingTarget; fake injection supplies a synthetic resolver. Request IDs are internal service metadata; the result contract has one choice. The compatibility workaround for absent Groq `service_tier` modifies only the library's in-memory input and preserves original response/usage. The smoke example calls localhost through the normal API rather than invoking the adapter directly. The original M00 404 assertions were updated because the endpoints now exist and require authentication. No other material deviations.

## 23. Acceptance criteria matrix

| Criterion | Status | Evidence |
| --- | --- | --- |
| M00 regression behavior | PASS | Baseline 5 tests passed; health, version, defaults and offline import preserved. |
| Provider interface, LiteLLM/Groq adapter and deterministic fake | PASS | Protocol and real SDK mock-transport tests; live provider not verified. |
| Client authentication, model listing and completions | PASS | Offline ASGI integration tests and in-container fake completion. |
| OpenAI response compatibility | PASS | Official OpenAI SDK against in-process ASGI. |
| Unsupported features and request bounds | PASS | Validation, request size, output limits and unsupported parameter tests. |
| Basic fail-closed guard; rejection causes no external call | PASS | Synthetic policy matrix and no-provider-call assertions; no live account verified. |
| Secrets protected and errors normalized | PASS | Authentication, resolver, error and logging tests; limited pattern scan only. |
| No automatic retry or fallback | PASS | Actual LiteLLM path tested with connection/read/timeout/401/429/503 mock failures; one transport call. |
| Unit/integration tests and Ruff | PASS | Locked offline lint, formatting and 61 tests passed. |
| Docker configuration and startup | PASS | Compose config/build and network-isolated non-root runtime; injected fake succeeded. |
| Documentation and milestone report | PASS | Documentation and this report updated. |
| M02–M09 remain TODO | PASS | Roadmap unchanged for future milestones. |
| Live provider smoke test | NOT VERIFIED | Not authorized or performed; account eligibility and billing protection unknown. |
| GitHub-hosted CI execution | NOT VERIFIED | Workflow retained; no GitHub run or push. |
| Full dependency advisory/artifact audit | NOT VERIFIED | Primary incident/advisory sources reviewed, not a comprehensive scan. |
| M00 formal validation and license confirmation | NOT VERIFIED | Owner did not explicitly validate M00 or confirm the license. |

## 24. Remaining limitations

Live Groq execution and account billing protection are unverified. No dynamic registry, quota accounting, fallback, tools, streaming, caching, recording, replay, public mock, database or production observability exists. Local metadata can become stale and cannot guarantee zero cost. LiteLLM and dependencies require continued security review. Base image/build backend are not fully pinned. Docker scheduled health status and hosted CI have not been independently checked.

## 25. Recommendations for M02

After explicit M01 owner validation, implement authorized multi-account registry and credential isolation without storing plaintext secrets. Preserve the guard, explicit provider selection, single-attempt behavior, mode isolation, and offline tests; defer quota accounting to M03. Before any separately authorized live smoke test, verify current model availability, account free eligibility, provider-side billing controls, quotas, and dependency advisories.

## Owner-confirmed live verification (reported 2026-12-01)

The project owner reports that the localhost Groq smoke test returned HTTP 200 and that the request subsequently appeared in the Groq usage dashboard. The owner explained that usage reporting was delayed. This is owner-provided evidence; the assistant did not run or independently observe the request. Response content, latency and token usage were not supplied. Formal M01 validation and license confirmation have not been inferred.
