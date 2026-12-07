# M09.3 — Final Consolidation & GitHub Release

Date: 2026-12-07. **Status: IN_PROGRESS.** M09 remains IN_PROGRESS. M09.3 stays IN_PROGRESS until the owner confirms the final hosted CI run and the actual publication of the tag and release.

Scope: ZeroCost LLM Gateway 0.1.0, Apache-2.0, a **source-only experimental release** at https://github.com/Arnaudtav42/LLM-gateway. No PyPI package, prebuilt container image or GHCR package is published, and no wheel or sdist is attached to the release.

What was not done:
- no live inference;
- no provider credential, private configuration, owner database, storage key, private backup or private mapping was read;
- no history rewrite, ref deletion, backup deletion or image deletion;
- no push, tag, visibility change or release publication by the agent;
- no new feature: this sub-milestone changes documentation and status records only.

## 1. Consolidation (2026-12-06)

- **M09.2 consolidation commit:** `6bcc69b939b8c037fb69072f6a3758c49a4a5018`, "chore(m09.2): prepare v0.1.0 release candidate". Its parent is `731c0da778769b19fe1ba4d72b7f08514b3f4151` (M09.1). It contains 24 reviewed files. The author and committer are the repository-local identity `Arnaudtav42` with the GitHub no-reply address.
- **`main`:** fast-forwarded from `m09-release-audit` to `6bcc69b`. It has 12 commits, in a linear history. The other branches and the local-only checkpoint refs were not changed.
- **Pre-push verification of everything reachable from `main`** (all PASS):
  - 1168 offline tests passed;
  - Ruff check and format are clean;
  - `uv lock --check`, `git diff --check` and the Compose configuration are clean;
  - documentation links: 0 broken;
  - actionlint: 0 errors;
  - commit identities: all 12 commits show only the no-reply identity;
  - personal-data scan of every blob, path and message: no personal data. Three report lines match a broad path heuristic; they are pattern descriptions and a redacted template, reviewed as false positives;
  - gitleaks: only the known synthetic example in `M07_1_VALIDATION_REPORT.md`;
  - a clean-checkout run from `git archive main` passed the quickstart, the README examples, the offline demos and the CLIs, and the wheel and sdist inspection.

## 2. Publication gates

| Gate | Status | Evidence |
| --- | --- | --- |
| First push of `main` only (`6bcc69b`) | DONE | Owner-reported. Locally, the remote-tracking ref `origin/main` is `6bcc69b`, and `origin` is the only remote. No other branch or ref was pushed by the agent. |
| Hosted CI on `6bcc69b` | PASS | Owner-reported, and observed by the agent on the repository's public Actions run list (read-only, unauthenticated). Workflow `CI` (`.github/workflows/ci.yml`, event `push`, branch `main`, head `6bcc69b939b8`) completed with `success`. Its two jobs, `checks` and `docker`, both succeeded on `ubuntu-latest`. |
| Repository visibility: public | DONE | Owner-reported; consistent with unauthenticated access to the public run list. |
| Private Vulnerability Reporting | ENABLED | Owner-reported; not observed by the agent. [SECURITY.md](../SECURITY.md#reporting-a-vulnerability) updated. |
| Other GitHub security settings | Owner-reported as configured | Not observed by the agent. The public run list shows the dependency graph update for `uv` succeeding on `6bcc69b`. |
| CodeQL (GitHub code scanning) | **NOT VERIFIED** | The `CodeQL Setup` run on `6bcc69b` was `in_progress` when the agent checked it. Results are not recorded until the hosted analysis completes and the owner reviews them. |
| Final documentation commit pushed and hosted CI on it | PENDING | Owner-operated (section 5). |
| Annotated `v0.1.0` tag | PENDING | Owner-operated; no tag exists locally. |
| GitHub release (source only, no attachments) | PENDING | Owner-operated. |

The hosted `checks` job runs `uv lock --check`, `uv sync --locked --all-groups`, Ruff, Ruff format and the offline pytest suite. The `docker` job runs `docker compose config --quiet` and the offline container validation (`scripts/validate_docker.sh`). It is the first container build and validation on an x86-64 host; vulnerability scans of the image covered the arm64 build only.

## 3. Release documentation changes

The local commit "chore(release): finalize v0.1.0 documentation" contains documentation only.

- **docs/SECURITY.md:** Private Vulnerability Reporting is the reporting channel. Its status is now **enabled (2026-12-07)**. A fallback remains: if the button is ever unavailable, open a public issue asking for a private contact, without details. There is still no security e-mail address.
- **CHANGELOG.md:**
  - `## [0.1.0] - 2026-12-07` replaces "Unreleased (release candidate)", and the introduction now describes the first public release (experimental, source only);
  - link references were added for `[Unreleased]` (compare `v0.1.0...HEAD`) and `[0.1.0]` (the release page). Both resolve only once the owner pushes the tag and publishes the release.
  - The date assumes publication on 2026-12-07. If publication slips, the date must be corrected in a new commit before tagging.
- **README.md:**
  - the status line now reads "v0.1.0, experimental" instead of "release candidate";
  - the platform limitation now records the hosted x86-64 CI container validation, and says that image vulnerability scans covered arm64 only.
- **docs/ROADMAP.md, CLAUDE.md:** M09.3 progress and the remaining owner-operated gates.
- **This report.**

Functional scope, the capability matrix, the residual risks in [SECURITY.md](../SECURITY.md#supported-deployment-model-and-limitations-v010) and the M09.1 and M09.2 findings are unchanged. No independent security audit, penetration test or certification has been performed, and zero cost is not guaranteed.

## 4. Verification of the final documentation commit (offline, before committing)

Commands ran in the reviewed local environment (`.venv-local`, Python 3.12.16) with `env -i PATH=/usr/bin:/bin`.

| Check | Result |
| --- | --- |
| Branch, parent and identity | PASS: `main` at `6bcc69b`, equal to `origin/main`; local no-reply identity; nothing staged beforehand |
| Changed set | PASS: 6 files (`CHANGELOG.md`, `CLAUDE.md`, `README.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, this report); `src/`, `tests/` and every build, CI and container file unchanged |
| Full offline suite | PASS: 1168 passed |
| Security and packaging tests | PASS: 69 passed |
| Ruff check and format | PASS |
| `git diff --check` and `git diff --cached --check` | PASS |
| Compose configuration | PASS |
| Documentation links (relative links and anchors) | PASS: 0 broken |
| Personal-data scan of the changed files and of every blob, path and message reachable from `main` | PASS: no personal data. The three reviewed false positives in `M09_2_VALIDATION_REPORT.md` (section 1) are the only path-heuristic matches |
| Commit identities reachable from `main` | PASS: only the no-reply identity |
| Credential scan (gitleaks 8.30.1, working tree and `main` history) | PASS: only the known synthetic example in `M07_1_VALIDATION_REPORT.md` |

This report is part of the commit it describes, so it cannot quote that commit's identifier. The identifier is recorded in the owner-facing results and in the next status update.

## 5. Remaining owner-operated steps

1. Push the final documentation commit, on `main` only:
   `git push origin refs/heads/main:refs/heads/main` (a fast-forward from `6bcc69b`; never `--force`, `--mirror` or `--all`, and never `refs/codex/*`).
2. Confirm that hosted CI passes on that commit, and review CodeQL once it completes.
3. Create the annotated tag on that exact commit, after checking `git rev-parse main`:
   `git tag -a v0.1.0 -m "ZeroCost LLM Gateway 0.1.0" <final-commit>`.
4. Push only the tag: `git push origin refs/tags/v0.1.0`.
5. Publish the GitHub release from `v0.1.0`: source only, with no attached binaries. Marking it as a pre-release is the owner's choice; the release notes say that the release is experimental.
6. Report the evidence. The owner then decides whether M09.3, and M09, are VALIDATED.
