# M00 — Project Bootstrap & Architecture report

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

## 1. Executive summary

**Status: READY_FOR_REVIEW.** The operational scaffold, architecture and policy documentation, examples, tests, lockfile, CI and container configuration are in place. Local lint, formatting, tests, Compose validation and image build/startup checks passed. The owner alone may mark M00 VALIDATED; M01 has not begun.

## 2. Initial repository state

The working directory contained only `.git`. `git status --short` was clean and `git ls-files` was empty. There were no existing project files or unrelated user changes. Python 3.12.2 and Docker/Compose were available; uv was not on PATH. The sandbox could not reach the package index or Docker daemon.

## 3. Files created

- Root: `AGENTS.md`, `README.md`, `LICENSE`, `pyproject.toml`, `uv.lock`, `.gitignore`, `.dockerignore`, `.env.example`, `Dockerfile`, `compose.yaml`.
- Configuration: `config/providers.example.yaml`, `config/models.example.yaml`, `config/policies.example.yaml`.
- Documentation: `docs/ARCHITECTURE.md`, `docs/REQUIREMENTS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/TESTING.md`, six ADRs in `docs/decisions/`, and this report.
- Application: `src/zerocost_gateway/__init__.py`, `main.py`, `settings.py`.
- Tests: `tests/unit/test_settings.py`, `tests/integration/test_app.py`.
- CI: `.github/workflows/ci.yml`.

All project files are untracked at report time; no commit or push was made.

## 4. Files modified

No pre-existing project files were modified. Files created during M00 were refined during implementation.

## 5. Implemented functionality

FastAPI factory and application, typed environment settings, `GET /health`, and `GET /version` sourced from installed package metadata. Startup requires no provider credentials. Settings default to mock mode with live inference and paid fallback disabled; settings do not implement execution. No inference endpoints or integrations exist. Example YAML is illustrative and not loaded.

## 6. Architecture decisions

The ADRs document a modular monolith, OpenAI-compatible target interface, SQLite initial persistence, LiteLLM behind provider adapters, multi-account and overlapping quota scopes, and fail-closed zero-cost enforcement. Target domain entities, lifecycle, authorization, fallback and streaming boundaries are documented in the architecture. These are future designs except the M00 scaffold.

## 7. Deviations from specification

Empty future module/test/example directories were omitted until they contain code or fixtures: Git does not track empty directories, and creating placeholder files would add no functional boundary. Boundaries are documented instead. uv was installed into `/private/tmp/zerocost-uv` rather than globally; a sandbox-specific uv system-configuration panic required running the final uv checks outside the sandbox in offline mode. Provider example names are generic placeholders, avoiding claims of integration. No other material deviations.

## 8. Dependencies installed

uv 0.9.26 was installed temporarily. `uv sync --all-groups` resolved 28 packages and installed the project and 26 packages locally, including FastAPI 0.165.0, Pydantic 2.14.4, pydantic-settings 2.16.3, Uvicorn 0.55.0, HTTPX 0.29.0, pytest 9.2.0, pytest-asyncio 1.5.0 and Ruff 0.17.6. `uv.lock` records resolved versions and hashes. The Docker build installed the locked runtime subset. LiteLLM, SQLAlchemy and SQLite persistence are deferred; LangChain is not a dependency. Python 3.12 compatibility was checked by successful local and container resolution, installation and execution.

## 9. Tests added

Tests cover credential-free app startup, exact health and package-version responses, absence of unimplemented endpoints, default security settings, invalid modes and boolean settings, and a fresh-process import with network connection and DNS functions blocked. Tests use no provider credentials or live provider access.

## 10. Commands actually executed

- Repository and tool inspection: `pwd`, `rg --files --hidden ...`, `ls -la`, `git status --short`, `git ls-files`, `python3 --version`, `python3 -m pip list`, `docker --version`, `docker compose version`, `docker info`.
- Setup: `python3 -m pip install --target /private/tmp/zerocost-uv 'uv==0.9.26'`, `curl` for the Apache Foundation license text, and `UV_CACHE_DIR=/private/tmp/zerocost-uv-cache /private/tmp/zerocost-uv/bin/uv sync --all-groups` with network access.
- Validation: `uv run --locked --offline ruff check .`, `uv run --locked --offline ruff format --check .`, and `uv run --locked --offline pytest -v`, using the temporary uv binary and cache path. The equivalent tools were also invoked directly from `.venv/bin`.
- Container: `docker compose config`, `docker compose build`, `docker run --rm -d --network none --name zerocost-m00-validation zero-cost-llm-gateway-gateway`, `docker exec` with Python HTTP requests to local `/health` and `/version` and UID inspection, and `docker stop zerocost-m00-validation`.
- A targeted `rg` scan checked common API-key and private-key patterns in project files; `git status --short --untracked-files=all` checked repository state.

## 11. Actual test results

Final locked, offline checks: Ruff lint **passed**, Ruff format **passed**, pytest **5 passed**. Pytest emitted one Starlette deprecation warning about HTTPX with `TestClient`; this did not fail the tests and should be revisited with dependency updates. The first format check found one file needing formatting; it was formatted and the final check passed. Initial sandboxed `uv run` checks failed with a macOS system-configuration panic; the same locked commands passed outside the sandbox. The initial pip installation attempt failed due to sandbox DNS restrictions; the temporary installation succeeded with network access. No live inference calls were made.

## 12. Docker validation status

`docker compose config` and `docker compose build` passed. A built container started with `--network none`, ran as UID 10001, and returned the expected health and version responses over its own loopback interface; it was stopped and automatically removed. The Dockerfile declares a health check, but waiting for Docker's scheduled health status was **NOT VERIFIED**. Compose service startup and host port binding were not exercised; Compose configuration was validated. Image tags are versioned for uv but base images are not digest-pinned; locked application dependencies are reproducible, while base image contents may change.

## 13. Security considerations

No provider integrations, secrets or inference are present. Example references are placeholders. A limited pattern scan found no matches; it is not a comprehensive secret audit. Live inference and paid fallback default off, but the settings themselves are not a cost enforcement implementation. Sensitive payload logging and recording are not implemented. Future live use requires explicit authorization, fresh provider eligibility/pricing/limits verification and provider-side billing controls; local estimates cannot guarantee zero charges. The proposed Apache 2.0 license requires owner confirmation before public release.

## 14. Acceptance criteria matrix

| Criterion | Status | Evidence / qualification |
| --- | --- | --- |
| Coherent structure and required documentation | PASS | Source, tests, examples, architecture, requirements, security, roadmap, ADRs and report exist. |
| Architecture diagrams and multi-account/shared quota design | PASS | Mermaid architecture, lifecycle and domain diagrams; scopes and relationships described. |
| Security invariants documented | PASS | AGENTS, SECURITY and architecture; future controls identified as unimplemented. |
| Credential-free startup, health and version | PASS | Tests and network-isolated container endpoint checks. |
| Implemented tests | PASS | 5 passed; one dependency deprecation warning. |
| Ruff lint and formatting | PASS | Final locked offline checks passed. |
| Docker configuration | PASS | Compose config, image build and isolated container startup passed; scheduled Docker health status and Compose startup not verified. |
| CI configuration | PASS | Workflow defined with read-only permissions, locked dependencies, lint, formatting and tests. |
| GitHub-hosted CI execution | NOT VERIFIED | Workflow has not run on GitHub. |
| No secrets committed | PASS | Repository has no tracked files or commits; limited pattern scan found no matches. |
| No live inference performed | PASS | No provider implementation or provider calls; container validation used `--network none`. |
| Future milestones remain TODO | PASS | Roadmap lists M01–M09 as TODO. |
| No unrequested functionality | PASS | Only operational endpoints and settings are implemented. |
| M00 report | PASS | This document. |
| Owner validation and proposed license confirmation | NOT VERIFIED | Awaiting project owner. |

## 15. Known limitations

No authentication, inference, provider adapters, storage, policy enforcement, cost guard, cache, record/replay, routing or quota algorithms exist. `.env.example` is not auto-loaded. No actual provider eligibility, pricing or quotas have been verified. CI execution on GitHub and Docker's scheduled health status are unverified. Base images are not digest-pinned.

## 16. Unresolved issues

Owner review and license confirmation remain. Review the Starlette/HTTPX test-client deprecation when updating dependencies. CI needs its first hosted run. These do not imply owner validation or authorization to begin M01.

## 17. Recommendations for M01

After owner validation, implement the public compatibility contract and provider abstraction with offline mock tests, preserving domain/framework separation and all fail-closed invariants. Coordinate any live capability with later authorization, quota and cost guard milestones; do not infer free eligibility or perform live CI calls.
