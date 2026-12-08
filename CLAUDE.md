# Claude Code instructions

[AGENTS.md](AGENTS.md) is the shared source of engineering rules. Read and follow it; this file only adds session guidance and does not override it.

## Start of every session

1. Read `AGENTS.md`, `docs/ROADMAP.md` and the latest report in `docs/milestones/` (currently `docs/hackathon/H04_1_VALIDATION_REPORT.md`, `docs/hackathon/H04_VALIDATION_REPORT.md`, `docs/hackathon/H03_VALIDATION_REPORT.md` with `docs/hackathon/AGENT_GUIDE.md`, `docs/hackathon/H02_VALIDATION_REPORT.md`, `docs/hackathon/H01_VALIDATION_REPORT.md` and `docs/hackathon/H00_READINESS_REPORT.md` for the hackathon readiness cycle, and `M09_3_VALIDATION_REPORT.md`, section 6 for the v0.1.0 publication and M09 validation; see also `M09_2_VALIDATION_REPORT.md` (section 25 for the M09.2 validation), `M09_1_VALIDATION_REPORT.md`, `M08_4_VALIDATION_REPORT.md`, `M08_3_VALIDATION_REPORT.md`, `M08_2_VALIDATION_REPORT.md`, `M08_1_VALIDATION_REPORT.md`, `M07_4_VALIDATION_REPORT.md`, `M07_3_VALIDATION_REPORT.md`, `M07_2_VALIDATION_REPORT.md`, `M07_1_VALIDATION_REPORT.md` and `M06_VALIDATION_REPORT.md`).
   Current state: **v0.1.0 RELEASED** (2026-12-07; source-only GitHub pre-release; annotated tag `v0.1.0` on `6f7ce84` on `main`). Never move, delete or recreate the `v0.1.0` tag or release. Hackathon readiness cycle IN_PROGRESS on branch `hackathon-readiness` (authorized 2026-12-07; not a release; never merge into `main`, push or tag without explicit owner authorization): H00 readiness review VALIDATED (owner, 2026-12-07; `docs/hackathon/H00_READINESS_REPORT.md`); H01 Agent Compatibility Baseline VALIDATED (owner, 2026-12-07; `docs/hackathon/H01_VALIDATION_REPORT.md`; commit `test(h01): establish multi-provider agent compatibility baseline`); H02 Targeted Agent Compatibility Improvements VALIDATED (owner, 2026-12-07; `docs/hackathon/H02_VALIDATION_REPORT.md`; commit `feat(h02): improve bounded agent and structured output compatibility`; offline only, new capabilities NOT VERIFIED live); H03 Hackathon Configuration and Operator Guide VALIDATED (owner, 2026-12-07, offline scope; `docs/hackathon/H03_VALIDATION_REPORT.md`; commit `docs(h03): add hackathon agent configuration and operator guide`); H04 Secure Container Rehearsal VALIDATED (owner, 2026-12-08, offline container rehearsal scope; `docs/hackathon/H04_VALIDATION_REPORT.md`; commit `test(h04): validate hardened container agent execution`; the owner ledger migration in its section 10 is owner-operated and needs separate approval); H04.1 Pre-Live Dispatch and Accounting Corrections VALIDATED (owner, 2026-12-08, offline validation scope; `docs/hackathon/H04_1_VALIDATION_REPORT.md`; commit `fix(h04.1): release reservations on proven pre-dispatch rejection`); H05.0 Live Campaign Operational Readiness IN_PROGRESS (authorized 2026-12-08; no live inference, no credential access, no owner database access or migration; no H05.0 commit, push or merge without owner authorization). Framework tests need the complete locked groups: use the isolated `.venv-agents` from H01 report section 13.1, never modify `.venv-local`. v0.2.0 or any other later work needs explicit owner authorization. M09 VALIDATED (owner, 2026-12-07) on branch `m09-release-audit`; M09.1 Final Security & Dependency Audit VALIDATED — CONDITIONAL GO (owner, 2026-12-06; commit `731c0da` on `m09-release-audit`; F10 author e-mail resolved by the 2026-12-06 privacy history rewrite); M09.2 Release Candidate & Distribution Readiness VALIDATED (owner, 2026-12-06; consolidated by the commit `chore(m09.2): prepare v0.1.0 release candidate`, fast-forwarded to `main`); M09.3 Final Consolidation & GitHub Release VALIDATED (owner, 2026-12-07; authorized 2026-12-06): the owner performed the first push of `main` only, hosted CI, the visibility change, Private Vulnerability Reporting, the `v0.1.0` tag and the release. Done (owner, 2026-12-07): `main` pushed at `6bcc69b`, hosted CI passed, repository public with remote `origin`, Private Vulnerability Reporting enabled; release documentation finalized by the local commit `chore(release): finalize v0.1.0 documentation`. Then (owner, 2026-12-07): `6f7ce84` pushed, tagged `v0.1.0` and released; all six hosted workflow runs (CI #1–#3, CodeQL #1–#2, dependency graph) succeeded; no CodeQL alerts (owner-reported). Never push, tag, change visibility or publish yourself; never push `--mirror`, `--all` or `refs/codex/*`; never publish the private backups, mappings or replacement rules. Earlier M09.2 notes: not tagged, pushed or published; final distribution review done for a source-only v0.1.0 release: no prebuilt image, registry, PyPI or release attachments; repository https://github.com/Arnaudtav42/LLM-gateway; Git history privacy remediation EXECUTED 2026-12-06 under explicit owner authorization (Option B: all 11 commits rewritten; personal e-mail and home paths removed from the five branches). Commit identifiers in reports dated before 2026-12-06 refer to the pre-rewrite history and do not resolve; find those commits by their milestone subject. The private backup and old-to-new mapping are outside the repository; never read, publish or reference them in tracked files. Never rewrite history again, delete refs or push `refs/codex/*` without explicit owner authorization). Work after v0.1.0 needs explicit authorization. M08 is VALIDATED (2026-12-05, offline integration, fault-injection and trusted-host scope) and consolidated on `main`: M08.1 `e42322e`, M08.2 `ca2e507`, M08.3 `0722f1f`, M08.4 `9bee912` on `m08-observability`. M07 is VALIDATED (2026-12-05, offline integration only; real-provider RECORD and CACHE not validated). The v0.1.0 functional scope is frozen. Each sub-milestone needs explicit owner authorization.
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
- Never amend, rebase or otherwise rewrite a commit that already exists (in particular the M07.1 commit `2f9455d`) unless the owner explicitly authorizes it. Its one-time privacy rewrite on 2026-12-06 was explicitly authorized. Fix mistakes in a new commit.
- Commits use the repository-local identity `Arnaudtav42` with the GitHub no-reply address (set in `.git/config`). Never change it or the global Git configuration, and never commit with a personal e-mail address.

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
