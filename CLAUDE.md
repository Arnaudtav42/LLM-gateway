# Claude Code instructions

[AGENTS.md](AGENTS.md) is the shared source of engineering rules. Read and follow it; this file only adds session guidance and does not override it.

## Start of every session

1. Read `AGENTS.md`, `docs/ROADMAP.md` and the latest report in `docs/milestones/` (currently `M09_1_VALIDATION_REPORT.md`; see also `M08_4_VALIDATION_REPORT.md`, `M08_3_VALIDATION_REPORT.md`, `M08_2_VALIDATION_REPORT.md`, `M08_1_VALIDATION_REPORT.md`, `M07_4_VALIDATION_REPORT.md`, `M07_3_VALIDATION_REPORT.md`, `M07_2_VALIDATION_REPORT.md`, `M07_1_VALIDATION_REPORT.md` and `M06_VALIDATION_REPORT.md`).
   Current milestone: M09 (IN_PROGRESS) on branch `m09-release-audit`; M09.1 Final Security & Dependency Audit VALIDATED — CONDITIONAL GO (owner, 2026-12-06; committed on `m09-release-audit`); M09.2 Release Candidate & Distribution Readiness authorized 2026-12-06 (M09.3 and later need explicit authorization; publication is not authorized). M08 is VALIDATED (2026-12-05, offline integration, fault-injection and trusted-host scope) and consolidated on `main`: M08.1 `34fa176`, M08.2 `3e4d9f3`, M08.3 `005c861`, M08.4 committed on `m08-observability`. M07 is VALIDATED (2026-12-05, offline integration only; real-provider RECORD and CACHE not validated). The v0.1.0 functional scope is frozen. Each sub-milestone needs explicit owner authorization.
2. Inspect the repository: `git status --short`, `git log` (the repository may still have no commits, so untracked files are real project code).
3. Work only on the milestone the owner has explicitly authorized. Stop after it, report, and wait. Never start the next milestone and never mark a milestone VALIDATED: only the owner does.

## Architecture and security

- Respect the existing modular monolith (`src/zerocost_gateway/`: api `main.py`, `core/`, `domain/`, `providers/`, `credentials/`, `quotas/`, `routing/`, `security/`, `config/`). Domain code must not import FastAPI or provider SDKs. Details: `docs/ARCHITECTURE.md`, ADRs in `docs/decisions/`.
- Preserve every invariant in `AGENTS.md`, `docs/SECURITY.md` and `docs/M05_SECURITY.md`: fail closed, no paid fallback, bound reservations for every provider attempt, no fallback after ambiguous failures or streamed output, the gateway never executes tools.
- Never weaken a security check or a regression assertion to make tests, examples or providers work.

## Credentials and live inference

- Never read, print or request real secrets. Do not open `.env.local`, `.env.owner-local`, `config/*.local.yaml` or other private files; use `.env.example` and `config/*.example.yaml`.
- Never read, generate for, or use the owner's protected storage key (`ZEROCOST_STORAGE_KEY`) or the owner's protected storage database. Tests use synthetic keys and temporary databases only.
- Never run RECORD against a real provider: it is live inference. Use the synthetic harness (`examples/record_replay_offline.py`, `tests/integration/test_record_replay_m07.py`).
- Never run the audit CLI (`python -m zerocost_gateway.audit.admin`) or enable `ZEROCOST_AUDIT_ENABLED` against the owner's quota ledger or audit database: activation migrates the ledger to schema v5. Tests and examples use synthetic ledgers only.
- The exact cache is LIVE-only: never enable it against a real provider yourself. Use `examples/exact_cache_offline.py` and `tests/integration/test_exact_cache_m07.py`. Never run the storage CLI (`python -m zerocost_gateway.storage.admin`) against the owner's store or key; tests and examples use temporary stores and synthetic keys only.
- Never run the doctor (`python -m zerocost_gateway.doctor`) or the quota recovery CLI (`python -m zerocost_gateway.quotas.admin`) against the owner's configuration, ledger, store or audit database: both are owner-operated. Tests, examples and the Docker probe use synthetic temporary data only.
- Never run live inference. Live smoke tests are owner-operated only ([docs/LIVE_VALIDATION.md](docs/LIVE_VALIDATION.md)); document the exact command for the owner instead.

## Git

- Do not commit, push, stage everything, reset, `git clean`, or do destructive checkouts without explicit owner authorization. Never delete untracked files.
- When a commit is authorized, every mandatory check (`git diff --cached --check`, the credential scan, pytest, Ruff) must pass first. Chain them with `&&` or `set -e`, never `;`: a failing check stops staging and committing. Fix the problem, then rerun all checks.
- Never amend, rebase or otherwise rewrite a commit that already exists (in particular the M07.1 commit `a1d571a`) unless the owner explicitly authorizes it. Fix mistakes in a new commit.

## Local checks (offline)

`uv` is not on the default PATH of this machine; the reviewed environment is `.venv-local` (Python 3.12.16, OpenSSL 3.5.9). Run in a clean environment:

```sh
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet
sh scripts/validate_docker.sh   # needs a running Docker daemon; offline, synthetic only
```

Where `uv` is available (CI), use `uv sync --locked --all-groups` then `uv run --locked --all-groups pytest -v`. Tests block sockets/DNS and must never need real keys.

## Reporting

Write milestone reports in English in `docs/milestones/`. Report actual commands and results; use PASS / FAIL / NOT VERIFIED; distinguish implemented, offline verified, live verified (owner-reported vs observed) and planned.
