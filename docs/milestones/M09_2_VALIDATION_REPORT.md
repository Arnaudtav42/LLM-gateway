# M09.2 — Release Candidate & Distribution Readiness

Date: 2026-12-06. **Status: VALIDATED** (owner, 2026-12-06; section 25). M09 remains IN_PROGRESS; M09.3 is IN_PROGRESS.

**Revision 2 (2026-12-06):** final distribution review at the owner's request. The release candidate is accepted in principle as a **source-only GitHub release**. Prebuilt Docker images, container-registry packages, PyPI packages and wheel or sdist release attachments are deferred. Sections 20 and 21 hold the owner's runtime validation evidence and the review results; sections 5, 8, 12–19 were updated to match.

**Revision 3 (2026-12-06):** final owner evidence, the confirmed repository identity (`Arnaudtav42/LLM-gateway`) and the history privacy remediation status (sections 22 and 23). The privacy remediation is **pending**: no history was rewritten.

**Revision 4 (2026-12-06):** the owner selected Option B and authorized the history privacy remediation. It was executed and verified (section 24). Commit identifiers in this report now refer to the rewritten history; sections 21.1 and 23 describe the state before the rewrite.

What was not done:
- no live inference;
- no provider credential, private registry or configuration, owner database, backup or storage key was read;
- no ignored private file was opened;
- nothing was staged or committed after the M09.1 consolidation commit;
- no tag, remote, push, upload or publication of any artifact;
- no ref deletion or audit image deletion, and no history rewrite other than the owner-authorized privacy remediation (section 24);
- M09.3 was not started.

Public registry, PyPI, vulnerability-database and GitHub API lookups were made, as authorized.

## 1. M09.1 closure and consolidation commit

- **M09.1:** VALIDATED — CONDITIONAL GO (owner, 2026-12-06). The owner reported macOS results of 1156 passed in 41.27 s (full suite) and 58 passed in 3.33 s (security suite).
- **Consolidation commit:** `731c0da778769b19fe1ba4d72b7f08514b3f4151`, "fix(m09.1): harden security boundaries and complete release audit". It is on `m09-release-audit` with parent `9bee912`, contains 16 files, and was committed locally after every mandatory check passed. It was not amended, rebased, merged or pushed. Its identifier changed only through the owner-authorized privacy rewrite (section 24): content and message are unchanged, and the identifier it had when created is in the owner's private mapping.
- **F10 (author e-mail in commit metadata):** **RESOLVED** (section 24): the owner first accepted it, then replaced it through the authorized privacy rewrite. Superseded record: **ACCEPTED_BY_OWNER** (2026-12-06, owner decision received during M09.2). Existing commit identities and hashes are preserved and no history rewrite is needed; F10 is no longer a publication blocker. This is recorded in the M09.1 report (finding table, F10 section, risk register, conditions), in ROADMAP and in CLAUDE.md.

## 2. Release-candidate baseline

| Item | Value |
| --- | --- |
| Branch and HEAD | `m09-release-audit` at `731c0da`, plus the uncommitted M09.2 working tree (section 15) |
| Package version | `0.1.0`: `pyproject.toml`, `importlib.metadata`, `GET /version` (`{"version":"0.1.0"}`, observed), image label `org.opencontainers.image.version`, wheel and sdist `Version:` and `CHANGELOG.md` `[0.1.0]`. The README carries no version number apart from the status line. |
| Python | 3.12.16: `.venv-local` (macOS, OpenSSL 3.5.9) and the image (Debian 13, OpenSSL 3.5.10) |
| Lock | `uv.lock` unchanged since M09.1; `uv lock --check` PASS (clean checkout) |
| Release-candidate image | `zerocost-gateway-rc:m09-2`, ID `sha256:9a6903be40151fada263e6937e857b8d2454172b314e5c21cd8e4111ae72cfd5`, `linux/arm64`, 501,121,336 bytes, built 2026-12-06T06:26:31Z from the manifest snapshot (section 11) |

A local image ID is not a registry digest: no image was pushed, so no repository digest exists.

## 3. Base image pinning (§2)

Index digests were resolved on 2026-12-06T06:05:49Z with `docker buildx imagetools inspect` (read-only, anonymous):

| Use | Tag | Multi-platform index digest | Platforms in the index |
| --- | --- | --- | --- |
| uv binary (build stage) | `ghcr.io/astral-sh/uv:0.9.26` | `sha256:9a23023be68b2ed09750ae636228e903a54a05ea56ed03a934d00fe9fbeded4b` | linux/amd64, linux/arm64 |
| builder and runtime | `python:3.12-slim` | `sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016` | linux/amd64, arm/v5, arm/v7, arm64/v8, 386, ppc64le and others |

- Every `FROM` line is now `tag@sha256:…`. The Python digest is the one the M09.1 audit image was built from, so the runtime base is unchanged and nothing was downgraded.
- The OpenSSL correction is preserved: `libssl3t64`, `openssl` and `openssl-provider-legacy` stay pinned at `3.5.10-1~deb13u1`, and the image reports `OpenSSL 3.5.10 1 Dec 2026`. The `libzstd1`, `login.defs` and `passwd` pins are unchanged.
- Update procedure: [OPERATIONS.md §6](../OPERATIONS.md#6-updating-container-base-images). The regression test `test_every_base_image_is_pinned_by_digest` fails on any unpinned `FROM`.
- **Platforms:** only `linux/arm64` was built and run (Docker Desktop 20.10.22, kernel 5.15.49-linuxkit). `linux/amd64` and other platforms are **NOT VERIFIED**; the CI `docker` job would build amd64 once hosted CI runs.

## 4. Runtime packaging changes (§3, §4, §6)

**Dockerfile:**
- digest-pinned `FROM` lines;
- the builder generates `/app/licenses/THIRD_PARTY_NOTICES.txt` with `scripts/third_party_notices.py`;
- the runtime stage removes every pip copy (`site-packages/pip`, `pip-25.0.1.dist-info`, `/usr/local/bin/pip`, `pip3`, `pip3.12` and the `ensurepip/_bundled/pip-25.0.1-py3-none-any.whl` wheel);
- it writes `DEBIAN_PACKAGES.tsv` and copies `LICENSE`, `NOTICE` and `SOURCES.txt`;
- `/app/data` is now `chown 10001` with mode `0700` (it was 0755);
- OCI labels: title, description, version, licences and base name.

**Supporting files:**
- `.dockerignore` adds exactly `scripts/third_party_notices.py` and `packaging/SOURCES.txt`;
- `compose.yaml` passes `ZEROCOST_GATEWAY_API_KEY` through from the shell (`${ZEROCOST_GATEWAY_API_KEY:-}`; empty means protected endpoints refuse), with no stored value.

**Verification:**

| Check | Result |
| --- | --- |
| pip removed everywhere | **PASS**. The probe searches `/usr`, `/app` and `/opt` for `**/bin/pip*`, `**/pip/__init__.py` and `**/pip-*`: the RC image matches none, while the M09.1 image matches 6 paths. `find_spec("pip")` is `None`. The venv never had pip. |
| No other vulnerable pip copy | **PASS**. Trivy no longer reports any pip package (section 5). The ensurepip wheel was the only other copy. |
| Runtime dependency versions match the lock | **PASS**. 69 installed distributions, identical name and version to the M09.1 image. The 68 third-party ones equal the locked runtime closure, except `colorama` and `httpx2-jsfetch`, which are platform-conditional and not installed on Linux. |
| Imports, CLIs, examples | **PASS**. `cli`, `doctor`, `quotas.admin`, `storage.admin`, `storage.keygen` and `audit.admin` `--help` all work in the image. The Docker validation exercises the CLIs and the mock, record and replay, cache, audit, doctor and recovery paths (15/15). |
| Hardening preserved | **PASS**. uid 10001, read-only root, `cap_drop: ALL`, `no-new-privileges`, loopback port, tmpfs `/tmp`, no credentials in the image or build context. |
| Compose quickstart | **PASS** (isolated project `zcgw-m092-qs`, removed afterwards with its volume). Healthy; unauthenticated `/v1/models` returns 401; the completion returns 200 with `x-zerocost-synthetic: mock`; uid 10001; `/app/data` is `700 gateway`. |

**Image size:**

| Image | Size |
| --- | --- |
| M09.1 audited image (`zerocost-gateway-audit:m09-1c`) | 500,759,446 bytes |
| RC (`zerocost-gateway-rc:m09-2`) | 501,121,336 bytes (+361,890 bytes, +0.07 %) |

The pip files (8,820 KiB) live in a base-image layer. Deleting them in a later layer hides them from the container filesystem and from scanners, but it cannot shrink the stored base layer. The added notices are about 356 KB. Shrinking the image would need a different base image, which is out of scope.

## 5. Final image vulnerability scan (§5)

| Item | Value |
| --- | --- |
| Scanner | Trivy 0.77.0 (`aquasec/trivy@sha256:6c905f47039ccead7e05e9c452b9a880e02d5a410d7eb6b70fa71fd9f7f54a36`) |
| Database | v2, UpdatedAt 2026-12-06 01:12:45 UTC, downloaded fresh into an empty cache at 06:12:09 UTC; NextUpdate 2026-12-07, so it was current |
| Scan | 2026-12-06T06:27:29Z. Offline (`--network none --offline-scan --skip-db-update --scanners vuln`) against `docker save` of the exact RC image. No severity, ignore or unfixed filters |
| Comparison | M09.1 image `sha256:d2b10da8…` rescanned with the same DB at 06:12:41Z |

| Image | CRITICAL | HIGH | MEDIUM | LOW | UNKNOWN | Total | With a fix |
| --- | --- | --- | --- | --- | --- | --- | --- |
| M09.1 (OS) | 0 | 47 | 62 | 72 | 12 | 193 | 0 |
| M09.1 (Python: pip) | 0 | 0 | 5 | 1 | 0 | 6 | 6 |
| **RC (OS)** | **0** | **47** | **62** | **72** | **12** | **193** | **0** |
| **RC (Python)** | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

- **Resolved (6):** pip 25.0.1 CVE-2025-8869, CVE-2026-13346, CVE-2026-3219, CVE-2026-6357 and CVE-2026-8643 (MEDIUM), and CVE-2026-1703 (LOW).
- **New:** none.
- **Findings with an available fix:** none.
- **Remaining HIGH:** the same 47 package entries for the same 11 advisories as M09.1:
  - util-linux: CVE-2026-76642, -78408, -78409, -78410;
  - acl: CVE-2026-54369;
  - ncurses: CVE-2025-69720;
  - SQLite: CVE-2026-119373, -119374, -119379;
  - systemd: CVE-2026-16742;
  - Perl: CVE-2026-9538.
- **Status mix:** 46 HIGH entries are `affected`; one is `fix_deferred` (Perl).
- **UNKNOWN (12):** the same 12 entries in the M09.1 and RC scans. All are `affected` with no fixed version. Each was checked inside the RC image (offline, `--network none`, read-only, no capabilities). An unknown severity is **not** treated as harmless: it means Debian has not rated the issue yet.

| Package (version) | Advisory | Summary | Applicability in the RC image | Disposition |
| --- | --- | --- | --- | --- |
| dpkg 1.22.22 | CVE-2026-91094 (published 2026-11-13) | Directory traversal when unpacking `3.0 (quilt)` **source** packages | `dpkg-source` is not installed (`/usr/bin/dpkg-source` absent; it belongs to `dpkg-dev`). The gateway never runs dpkg; the root filesystem is read-only and the user is non-root | Not reachable in the supported deployment |
| liblzma5 5.8.1-1+deb13u2 | TEMP-0000000-071C74 (GHSA-vhhh-g38j-pr8q) | LZMA2 **encoder** data corruption | `liblzma.so.5` is present and Python's `_lzma` is **loaded** in the gateway process, because the standard library's `shutil` imports `lzma` at module load (traced). Project code never imports `lzma` and never compresses data | Loaded but no project code path uses the encoder. A dependency calling the encoder in an unexercised path cannot be excluded: **uncertainty remains** |
| liblzma5 | TEMP-0000000-6EAC3E (GHSA-6237-3fq8-r2hg) | x86 BCJ filter deadlock and data corruption | Same as above; the image is arm64, and no project path applies x86 filters | Same as above |
| liblzma5 | TEMP-0000000-BA0480 (GHSA-jvh7-x64f-69mg) | Threaded encoder reinitialization bugs | Same as above; no project path uses the threaded encoder | Same as above |
| libseccomp2 2.6.0-2 | TEMP-0000000-402D17, -414660, -43231F, -AE2C66, -ED49F3, -F88C7E, -FCA4C0 (GHSA-4q85-33p6-j5g6, -35x7-vh54-jvqf, -2hqh-5c36-grrm, -84vx-jqqr-h4f2, -q75f-27j4-2h7j, -qxh5-4cq9-6mjx, -46fr-jh49-xvhx) | Filter generation errors that can weaken seccomp filters, plus heap corruption, double free, segfault and infinite loop when building filters | In the image only `apt` depends on it (`dpkg` status). The gateway never loads it or installs a filter. The container's own seccomp profile is applied by the **host** runtime (runc and Docker Desktop's libseccomp), not by this library | The image copy is not reachable. **Outside the image's scope:** the same advisories may affect the host's container runtime; keep Docker up to date (NOT VERIFIED for the host) |
| perl-base 5.40.1-6+deb13u1 | CVE-2026-40558 (published 2026-11-29) | Net::FTP before 3.17: passive data channel connects to an attacker-chosen address | `Net/FTP.pm` is not installed (no dpkg file list contains it; `perl-modules` is absent). The gateway never runs Perl, and the deployment has no FTP | Not reachable |

None of the 12 changes the release decision. Debian may later rate them, and a future rating could raise one to HIGH or CRITICAL. The liblzma and host-runtime items keep residual uncertainty, recorded in section 16.

**Reachability:** the OS package set, base layers and Python environment are byte-for-byte the M09.1 ones. The only changes are pip's removal and the added text files. The runtime image therefore did not change materially, and the M09.1 per-advisory dispositions (M09.1 report §16) stand unchanged:
- mitigated by `no-new-privileges` and no capabilities (SUID tools);
- not loaded by the gateway process (only libssl, libcrypto, libsqlite3 and libuuid are mapped);
- unsupported deployment conditions (untrusted host or filesystem);
- individual MEDIUM and LOW reachability remains NOT VERIFIED;
- the kernel-dependent dispositions apply to the tested host only.

No unresolved **applicable** HIGH or CRITICAL finding exists, so there is no image release blocker under §5. **The M09.1 dispositions remain valid for the final image:** no Dockerfile, base image, lock or `src/` change was made after this scan. The final-review changes in section 21 reach an image built from the final tree only through the README text in the project's package metadata, which is not runtime code.

Python dependency audit: pip-audit 2.10.1 on 2026-12-06T06:28:27Z, PyPI and OSV services, against the exact locked closures (runtime 70, dev 6, examples 14). Result: **no known vulnerabilities** in any group.

## 6. Licence and redistribution review (§6)

This is a review of shipped metadata and texts, not legal advice or certification.

**Implemented** (the image ships `/app/LICENSE`, `/app/NOTICE` and `/app/licenses/`):

- **`THIRD_PARTY_NOTICES.txt`** (350,316 bytes) is generated at build time from the exact installed environment. For each of the 68 third-party distributions it records the name, version and declared licence, and copies every licence, notice, copying and authors file from its `.dist-info` (81 files). It also carries the full Apache-2.0 text and the CPython licence. It fails the build if an unreviewed distribution lacks a licence file; this is tested.
- **`DEBIAN_PACKAGES.tsv`:** all 87 packages, with version, source package and source version (61 source packages). All 87 `/usr/share/doc/<pkg>/copyright` files are present, because the slim image keeps them.
- **`SOURCES.txt`:** where to obtain the source of the project, the PyPI distributions, the Debian packages (deb.debian.org, snapshot.debian.org) and CPython.

**Specific items:**

| Item | Finding | Disposition |
| --- | --- | --- |
| certifi 2026.11.20 (MPL-2.0, runtime) | Its licence text is in the bundle and its files are unmodified. MPL's source form is the PyPI sdist, referenced in SOURCES.txt | Resolved |
| tqdm 4.70.1 (MPL-2.0 AND MIT, runtime) | Same as certifi | Resolved |
| orjson (MPL-2.0 AND (Apache-2.0 OR MIT), examples group only) | Not in the image or the wheel. The repository references it only through `uv.lock`, not as a copy | No redistribution obligation for this project |
| tokenizers 0.23.3 (Apache-2.0 per classifier) | Its wheel ships no licence file | The bundle states the declared licence and supplies the Apache-2.0 text (`KNOWN_MISSING`). Resolved |
| cryptography 51.0.1 with statically linked OpenSSL 4.1.1 | The wheel's `.dist-info` has no OpenSSL notice | The bundle adds an OpenSSL attribution (Apache-2.0, copyright lines, source URL). Resolved |
| regex (Apache-2.0 AND CNRI-Python) | The CNRI text is shipped in its licence file and copied | Resolved |
| Debian GPL and LGPL packages (77 of 87 copyright files mention GPL or LGPL) | Copyright files are retained. Distributing a binary image carries source-availability obligations (corresponding source, or a written offer), which rest with whoever distributes the image | **Packaging blocker for image publication only** (owner decision, section 13) |

**Obligations by artifact:**

- **Source repository:** Apache-2.0 `LICENSE` and `NOTICE` only. No third-party code is vendored; dependencies are referenced through `pyproject.toml` and `uv.lock`. No unresolved obligation.
- **Python wheel and sdist:** they contain only project files with `LICENSE` and `NOTICE` (`License-File` metadata). Dependencies are not bundled. No unresolved obligation.
- **Container image:** the notices above are implemented. The Debian GPL/LGPL source-offer obligation is **unresolved**. The owner deferred prebuilt image publication for v0.1.0 (section 21). This avoids distributing those Debian binaries now, but it does **not** resolve the obligation: it remains a **blocker for any future prebuilt image distribution**, which needs either the image together with the matching Debian source packages or a written offer. SOURCES.txt states this and does not claim the pointer alone discharges it. Deferral is not a claim that every possible licensing obligation is met.

No source archive was downloaded or bundled.

## 7. F16 disposition (§7)

- **Test:** `tests/integration/test_exact_cache_m07.py::test_native_gemini_targets_are_never_cacheable`.
- **Property:** a Gemini target with `gemini_signature_policy` (native continuation state) must never be served from or written to the exact cache.
- **Why it could skip:** it wrapped `configure()` in `try/except Exception: pytest.skip(...)`. It passed in M09.1 and M09.2 before the change (observed: 1 passed, 0 skipped). However, any future registry change that refused the policy value would silently skip the test and hide the loss of coverage. Other coverage existed (the cache scope checks in `core/cache.py`), but nothing else asserted `target_cacheable` for native Gemini.
- **Change:** the skip is removed and the test is now deterministic, parametrized over `required` and `optional`. It asserts:
  1. a control: without the policy, the Gemini target *is* cacheable;
  2. the policy is actually applied to the resolved model;
  3. the Gemini target is not cacheable;
  4. the Groq, second Groq and OpenRouter targets remain cacheable.

  No assertion was weakened. A refusal by `configure()` now fails the test instead of skipping it.
- **Result:** 2 passed. **Closed.**

## 8. README, documentation and quickstart (§8–§13)

**New and changed documents:**

| File | Change |
| --- | --- |
| `README.md` | Rewritten as a landing page with the suggested positioning and the 13 requested topics. No badges, statistics or endorsements. It explicitly does not claim zero-cost guarantees, production certification, prompt-injection defence, quota evasion or full OpenAI compatibility. |
| `docs/CAPABILITIES.md` (new) | Provider matrix from M06 §27.10, with status categories LIVE (owner-reported), OFFLINE, DEFERRED, UNSUPPORTED and NOT VERIFIED. Gemini streaming and OpenRouter tools are DEFERRED. Structured output, RECORD and the cache are OFFLINE only. Results for one model are not generalized. |
| `docs/ARCHITECTURE.md` | New "v0.1.0 implemented component map", a Mermaid diagram checked against `core/service.py` dispatch order. It names the ledger as the only accounting authority and metrics and audit as observational. |
| `docs/SECURITY.md` | New "Supported deployment model and limitations" section covering all 14 items in §12, and a "Reporting a vulnerability" section. The stale "cache, record/replay and observability remain future requirements" intro was corrected, and so was the "pinned by tag" sentence. |
| `docs/OPERATIONS.md` | §6 base-image update procedure; §7 distribution notices in the image. |
| `CONTRIBUTING.md` (new) | Prerequisites, locked install, offline tests, Ruff, lock check, Docker validation, synthetic fixtures, security-sensitive change expectations, secrets hygiene, bug reports, updating action and image pins. |
| `.github/ISSUE_TEMPLATE/bug_report.md`, `config.yml`, `.github/pull_request_template.md` (new) | A lightweight bug template that redirects vulnerabilities to SECURITY.md, and a five-item PR checklist. No governance obligations added. |
| `CHANGELOG.md` (new) | `[0.1.0] - Unreleased (release candidate)`: capabilities, security properties, providers, deferred items, limitations and experimental status. No invented history. |

**Vulnerability reporting:** GitHub **Private Vulnerability Reporting** is the intended channel (section 21). SECURITY.md names it and states that it is **not yet enabled**. Until it is, reporters are asked to open an issue that requests a private contact and contains no vulnerability details. No contact address was invented.

**Exact public quickstart, as verified:**

```sh
git clone https://github.com/Arnaudtav42/LLM-gateway.git zerocost-gateway
cd zerocost-gateway
uv sync --locked --all-groups
export ZEROCOST_EXECUTION_MODE=mock
export ZEROCOST_GATEWAY_API_KEY="$(uv run --locked python -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run --locked uvicorn zerocost_gateway.main:app --host 127.0.0.1 --port 8000
# second terminal, same ZEROCOST_GATEWAY_API_KEY exported:
curl -s http://127.0.0.1:8000/health
curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" http://127.0.0.1:8000/v1/models
curl -s -H "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model": "mock-text", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 32}' \
  http://127.0.0.1:8000/v1/chat/completions
uv run --locked python examples/mock_offline.py
uv run --locked python examples/mock_offline.py --client langchain
# Ctrl+C stops the gateway. Docker alternative: docker compose up --build --wait / docker compose down
```

**Verification:** every command was run literally in a fresh `python:3.12-slim` container (digest-pinned) with the pinned uv 0.9.26 binary, with no inherited `ZEROCOST_*` variable. The README's two Python blocks (SDK, then the agent example) were extracted and executed. Results:
- health 200; version `0.1.0`; models 401 without a key and 200 with 8 `mock-*` aliases;
- the completion returned "Synthetic response from the ZeroCost mock engine." with `x-zerocost-synthetic: mock` and `usage: null`;
- the agent example printed "Synthetic final answer after the tool result.";
- `mock_offline.py` printed PASS with both the OpenAI and LangChain clients.

The clone URL is the confirmed repository, https://github.com/Arnaudtav42/LLM-gateway (section 22). It was a placeholder when this quickstart was verified; nothing else changed.

## 9. CI workflow (§14)

`.github/workflows/ci.yml` has two jobs:
- **`checks`:** `uv lock --check`, `uv sync --locked --all-groups`, Ruff check and format, and `pytest -q`;
- **`docker`:** `docker compose config --quiet` and `sh scripts/validate_docker.sh`.

**Security properties:**
- top-level `permissions: contents: read`, with no job-level overrides;
- triggers `push` and `pull_request` only (no `pull_request_target` or `workflow_run`);
- no `secrets.*`, no provider keys, no publishing step;
- `persist-credentials: false` on checkout, and the setup-uv cache disabled;
- job timeouts of 20 and 30 minutes, and 10 minutes for the test step;
- concurrency cancellation;
- no `${{ }}` interpolation inside `run:` scripts.

**Pins:** each was resolved with the GitHub API on 2026-12-06, dereferencing annotated tags; the tag is kept in a comment.

| Action | Tag | Commit SHA | Runtime |
| --- | --- | --- | --- |
| `actions/checkout` | v7.0.1 | `3d3c42e5aac5ba805825da76410c181273ba90b1` | node24 |
| `astral-sh/setup-uv` | v10.4.2 | `36300bab3f61b84e19f32b6bd26b7897f3c7e951` | node24 |
| `actions/setup-python` | v7.1.0 | `6d4fd22b20465ccc0f7354476588e8df7c9ca0e0` | node24 |

**Verification scope:**
- **Syntax:** actionlint 1.7.12 (`rhysd/actionlint@sha256:b1934ee5…`, run offline) reported 0 errors. The inputs used (`version`, `enable-cache`, `python-version`, `persist-credentials`) exist in each pinned `action.yml`.
- **Locally verified commands:** every `run:` command passed in the clean checkout (section 11) or on the host.
- **Hosted GitHub CI execution:** **NOT VERIFIED.** There is no remote and no push. No CI badge was added.
- **Regression tests:** `test_ci_workflows_are_least_privilege_and_pinned` enforces SHA pins, read-only permissions, no `pull_request_target`, timeouts and `persist-credentials: false`.

## 10. Packaging regression tests

`tests/unit/test_packaging_m09.py` has 9 tests:
- digest-pinned `FROM` lines;
- pip removal, notices and `/app/data` 0700 in the runtime stage;
- the version label equals pyproject;
- the build-context allowlist;
- the CHANGELOG version;
- compose key passthrough and hardening;
- CI least privilege and pins;
- the notice generator copies licences, supplies the tokenizers and OpenSSL texts, and fails on an unreviewed missing licence.

`scripts/docker_probe.py` additionally checks, inside the built image, the notices, the absence of pip and the data directory mode (`notices=shipped pip=absent data=0700`).

## 11. Clean-checkout verification (§16)

**Snapshot method:**
- **Manifest:** the explicit, reviewed manifest `MANIFEST.txt` (187 paths, SHA-256 `a9a6a6c5db053f0c2e2e1789169b000e222458926c9bf6d868d91dff6b334a7c`). It contains `git ls-files` (178 tracked paths, in their working-tree state) plus the 9 new M09.2 files, listed by name.
- **Copy:** the snapshot was created with `tar -T MANIFEST.txt`, and a file listing confirmed it matches the manifest exactly.
- **Privacy check:** a pattern check found no `.env.local` or `.env.owner-local` file, no `config/*.local.yaml`, `data/`, `.venv*`, database, cache or `.runtime` path. The only hits were `.env.example` and `docs/decisions/003-sqlite.md`, both intended.
- **Isolation:** the snapshot was mounted read-only into `python:3.12-slim@sha256:5b5fe805…` and run as uid 1000 (non-root), with `HOME`, the uv cache and the working copy under `/tmp`, and dependencies downloaded from PyPI. No host virtual environment or file outside the snapshot was used.
- **Not committed:** M09.2 was not committed to create the checkout.

| # | Check | Result |
| --- | --- | --- |
| 1 | Locked install | PASS: `uv sync --locked --all-groups` (91 resolved) and `uv lock --check` |
| 2 | Package import | PASS: 23 modules discovered and imported with `pkgutil`; tests and examples import the rest |
| 3 | Offline mock startup | PASS |
| 4 | Health and version | PASS: 200 / `0.1.0` |
| 5 | Model discovery | PASS: 401 without a key; 200 with 8 mock aliases |
| 6 | Text completion | PASS: 200, synthetic header, `usage: null` |
| 7 | Synthetic tool workflow | PASS: README agent block; `mock_offline.py` (OpenAI and LangChain) |
| 8 | Documentation commands | PASS: the README quickstart and the CONTRIBUTING checks (Ruff check, format, lock check, pytest) |
| 9 | Full offline suite | PASS: 1159 passed and 7 skipped without `git` in the slim image. The 7 (`test_protected_storage.py`, `.gitignore` checks) then passed with git installed and a `git init` checkout: 76 passed, 0 skipped. That gives 1166 in total, matching the host run |
| 10 | CLI availability | PASS: `cli`, `doctor`, `quotas.admin`, `storage.admin`, `storage.keygen` and `audit.admin` `--help`. `local_server` exits 1 with "The local entry point requires owner-attested evidence", by design (the M01 owner-attested launcher) |
| 11 | Docker build | PASS: built from the snapshot directory |
| 12 | Network-disabled Docker verification | PASS: `sh scripts/validate_docker.sh` run from the snapshot, 15/15, resources removed |

All six in-process offline demonstrations passed in the clean checkout: `record_replay_offline`, `exact_cache_offline`, `metrics_offline`, `audit_offline`, `doctor_offline` and `reliability_offline`.

## 12. Wheel and sdist (§17)

**Superseded by section 21.3**, which rebuilt both artifacts with the sdist exclusions. The values below are the first build.

`uv build` ran in the clean checkout with hatchling, as a local build only; **nothing was uploaded**.

| Artifact | Size | Entries | Contents |
| --- | --- | --- | --- |
| `zerocost_gateway-0.1.0-py3-none-any.whl` | 167,900 bytes | 64 | `zerocost_gateway/` and `.dist-info` with `licenses/LICENSE` and `licenses/NOTICE`. Metadata: `License-Expression: Apache-2.0`, `Requires-Python: <3.13,>=3.12` |
| `zerocost_gateway-0.1.0.tar.gz` | 718,703 bytes | 188 | Exactly the manifest snapshot plus `PKG-INFO` |

- **Content check:** both artifacts were checked against patterns for env files, local configuration, SQLite and database files, keys, PEM files, logs, `__pycache__`, `.pyc`, virtual environments, `data/`, `.runtime` and backups. **None was found.** The sdist includes `AGENTS.md`, `CLAUDE.md`, `.github` and `docs/milestones/`, because hatchling's default sdist takes every non-ignored file. These are project documents with no secrets; whether to trim the sdist is an owner choice for M09.3 (section 14).
- **Isolated install:**
  - Dependencies were installed with `uv export --locked --no-dev --no-emit-project` and `uv pip install --require-hashes` into a new venv, then the wheel with `--no-deps`.
  - The package imports from `site-packages`.
  - A MOCK completion through `TestClient` returned 200 with `x-zerocost-synthetic: mock`; `/version` returned `0.1.0`.
  - `python -m zerocost_gateway.doctor --help` works.
  - pip is absent from that venv.
- **Publication:** local build validation only. Package-index publication is **NOT** performed and not authorized.

## 13. Git privacy and publication review (§18)

- **Refs and identities:** unchanged. No remote exists, nothing was pushed or tagged, and `--mirror` or `--all` pushes must never be used (M09.1-F09).
- **Credential scan:**
  - gitleaks v8.30.1 `dir` scan of the snapshot: 1 finding, the known synthetic `local-mock-key` in `docs/milestones/M07_1_VALIDATION_REPORT.md:183` (M09.1-F11, closed).
  - A pattern scan of all 20 changed or new files (Groq, Gemini, OpenRouter and OpenAI key shapes, private keys, `/Users/`, e-mail): 0 matches.
- **Personal filesystem paths:** replaced in the current documents during the final review (section 21.1), and removed from the public history by the privacy rewrite (section 24).
- **Author e-mail:** replaced by the GitHub no-reply address in all commits (section 24); F10 resolved.

## 14. Full verification results (§19)

| Check | Command | Result |
| --- | --- | --- |
| Full offline suite (host) | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: 1166 passed in 40.85 s (1156 + 1 extra F16 case + 9 packaging). After the final review: **1167 passed** in 40.96 s (section 21.7) |
| M09 security suite | `… pytest -q -p no:cacheprovider tests/integration/test_security_audit_m09.py` | **PASS**: 58 passed |
| Packaging tests | `… pytest -q -p no:cacheprovider tests/unit/test_packaging_m09.py` | **PASS**: 9 passed; 10 after the final review |
| F16 | `… pytest -q -p no:cacheprovider tests/integration/test_exact_cache_m07.py -k native_gemini` | **PASS**: 2 passed, 0 skipped |
| Ruff check and format | `env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .` / `ruff format --check .` | **PASS**: 169 files formatted (including this report). Ruff 0.17.6 also formats Python blocks in Markdown, so it was applied to README.md |
| `uv lock --check` | clean checkout, uv 0.9.26 | **PASS** |
| Compose | `docker compose config --quiet` | **PASS** |
| Docker offline validation | `sh scripts/validate_docker.sh` (working tree and snapshot) | **PASS**: 15/15 both times |
| Six offline demonstrations | clean checkout | **PASS** (6/6) |
| Fresh-environment install and quickstart | sections 8 and 11 | **PASS** |
| Built artifact inspection | section 12 | **PASS** |
| Final image scan | section 5 | **PASS**: no new findings, no fixable findings, no applicable HIGH or CRITICAL |
| Python dependency audit | pip-audit, PyPI and OSV | **PASS**: 0 known vulnerabilities |
| Licence and notice review | section 6 | **PASS** for source and Python packages; image GPL source obligation **open** (owner decision) |
| Credential and private-artifact scan | section 13 | **PASS** (1 known synthetic) |
| `git diff --check` | | **PASS** |
| Workflow syntax | actionlint 1.7.12 | **PASS** |
| Hosted GitHub CI | | **NOT VERIFIED** (no remote) |
| linux/amd64 image | | **NOT VERIFIED**; only linux/arm64 runtime validation has occurred |
| Owner-operated runtime validation | section 20 | **PASS** (owner-reported). Runtime validation only, not a vulnerability scan |

**Docker artifacts left in place:**
- `zerocost-gateway-rc:m09-2` (the RC);
- `zcgw-m092-qs-gateway:latest` (built by the compose quickstart check, removable by the owner);
- an earlier untagged build of the RC from before the README rewrite (ID `b4e5dd9a…`).

No audit image was deleted.

## 15. Changed files (uncommitted)

**Modified:**
- `.dockerignore`, `.github/workflows/ci.yml`, `CLAUDE.md`, `Dockerfile`, `README.md`, `compose.yaml`;
- `docs/ARCHITECTURE.md`, `docs/OPERATIONS.md`, `docs/ROADMAP.md`, `docs/SECURITY.md`, `docs/milestones/M09_1_VALIDATION_REPORT.md` (F10 only);
- `scripts/docker_probe.py`, `tests/integration/test_exact_cache_m07.py`.
- Repository identity (section 22): `.github/ISSUE_TEMPLATE/config.yml`, `CONTRIBUTING.md`, `Dockerfile` (source label only), `README.md`, `docs/SECURITY.md`, `packaging/SOURCES.txt`, `pyproject.toml` (`[project.urls]`), `tests/unit/test_packaging_m09.py`, `CLAUDE.md`, `docs/ROADMAP.md`.
- Final review (section 21): `pyproject.toml` (sdist exclusions), `CHANGELOG.md`, `README.md`, `docs/OPERATIONS.md`, `docs/SECURITY.md`, `tests/unit/test_packaging_m09.py`, `docs/milestones/M07_2_VALIDATION_REPORT.md` and `M07_3_VALIDATION_REPORT.md` (paths only), and this report.

**New:**
- `.github/ISSUE_TEMPLATE/bug_report.md`, `.github/ISSUE_TEMPLATE/config.yml`, `.github/pull_request_template.md`;
- `CHANGELOG.md`, `CONTRIBUTING.md`, `docs/CAPABILITIES.md`, `docs/milestones/M09_2_VALIDATION_REPORT.md`;
- `packaging/SOURCES.txt`, `scripts/third_party_notices.py`, `tests/unit/test_packaging_m09.py`.

No source code under `src/` changed, and `uv.lock` is unchanged; the functional scope is frozen.

## 16. Remaining risks

All M09.1 accepted limitations stand:
- the residual container findings;
- MEDIUM and LOW reachability NOT VERIFIED;
- kernel-dependent dispositions apply to the tested host only;
- SQLite extension risks under the trusted-host model;
- the local OpenSSL 3.5.9 in `.venv-local` must be remediated before live use (F13);
- CPython advisory applicability NOT VERIFIED;
- real-provider `Accept-Encoding: identity` behaviour NOT VERIFIED;
- the 1 MiB cap is independent of the output-token budget;
- the deferred ledger identity (F15);
- all M06–M08 residual risks.

M09.2 adds:
- only linux/arm64 has been built and run;
- hosted CI has never run;
- the image is not smaller, because pip's bytes stay in the base layer;
- the repository URL is confirmed, but its existence and links on GitHub were not checked remotely, because no remote is configured;
- 12 UNKNOWN-severity Debian findings have no rating yet. `lzma` is loaded in the gateway process (through `shutil`), so the liblzma encoder advisories keep residual uncertainty. The libseccomp advisories may apply to the host container runtime, which is outside the image (section 5);
- the scanned image (`9a6903be…`), the owner-validated image (`9cfa7266…`) and an image built from the final tree are separate builds (section 20).

## 17. Publication blockers and owner decisions

| # | Item | Blocks | Needed |
| --- | --- | --- | --- |
| 1 | Owner review of this release candidate and authorization to commit M09.2 | everything below | owner |
| 2 | Vulnerability reporting channel | source publication | **Prepared:** GitHub Private Vulnerability Reporting is the intended channel. The owner enables it on GitHub after the repository is public, then updates the status line in SECURITY.md |
| 3 | Hosted CI has never run | the tag and release | After the authorized push, both jobs must pass on GitHub before tagging |
| 4 | Debian GPL/LGPL source-offer obligation | any **future prebuilt image** distribution | Image publication is deferred for v0.1.0; the obligation remains unresolved for any later image |
| 5 | Repository URL | none | **Done:** `https://github.com/Arnaudtav42/LLM-gateway` in the README, CONTRIBUTING, `pyproject.toml`, the image source label, SOURCES.txt, SECURITY.md and the issue-template config (section 22) |
| 6 | Personal home paths in historical commits | none | **Done:** current documents (section 21.1) and public history (section 24) |
| 7 | Sdist contents | none | **Done:** the sdist excludes `AGENTS.md`, `CLAUDE.md` and `docs/milestones/` (section 21.2) |
| 8 | Owner privacy objective: no real first or last name in the public history | none | **Done:** Option B executed and verified (section 24) |

Not blockers:
- F10 (resolved by the privacy rewrite);
- the 11 residual HIGH base-image advisories (none applicable; no fix available).

**Recommendation: CONDITIONAL GO** for a **source-only** GitHub release (M09.3) once items 1, 2 (enabled) and 3 are done. **NO-GO** for prebuilt container images, registry packages, PyPI and release attachments: they are deferred, and item 4 blocks any future prebuilt image.

## 18. Owner-operated verification commands (macOS, offline, synthetic)

```sh
cd <repository root>
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/integration/test_security_audit_m09.py tests/unit/test_packaging_m09.py
env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider -rs tests/integration/test_exact_cache_m07.py -k native_gemini
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check .
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
docker compose config --quiet
sh scripts/validate_docker.sh
KEEP_IMAGE=1 sh scripts/validate_docker.sh   # optional: keeps the validated image so it can be scanned
docker build -t zerocost-gateway-rc:m09-2-owner .
docker run --rm --network none --entrypoint sh zerocost-gateway-rc:m09-2-owner -c 'ls -l /app/licenses; python -c "import ssl; print(ssl.OPENSSL_VERSION)"; ls /usr/local/bin | grep -c pip'
git diff --check
git status --short
```

Expected results:
- 1167 passed; 68 passed for the security and packaging suites together; 2 passed with 0 skipped for F16;
- Ruff clean; Docker validation `PASS`;
- the image check shows three non-empty notice files, `OpenSSL 3.5.10`, and a pip count of `0`.

None of these commands needs a credential, the owner's configuration or the owner's databases.

## 19. M09.3 publication checklist (not started)

1. The owner reviews this report and authorizes an M09.2 commit; all mandatory checks are chained with `set -e`.
2. The history privacy remediation is done (section 24). Before pushing, rerun its privacy scan on the branches to be pushed.
3. Optionally scan the image built from the final commit: `KEEP_IMAGE=1 sh scripts/validate_docker.sh`, then Trivy against that image ID.
4. Create the public repository `https://github.com/Arnaudtav42/LLM-gateway` (owner) and configure it as the remote. The URL is already in the documents.
5. Push only the explicitly authorized branch(es), with `git push <remote> <branch>`. Never `--mirror` or `--all`; never the `refs/codex/*` refs (M09.1-F09).
6. Enable GitHub Private Vulnerability Reporting, change the SECURITY.md status line to "enabled", and confirm that the Actions permissions default to read-only.
7. Confirm both CI jobs pass on GitHub-hosted runners (amd64). Record the run URLs.
8. Only then create the `v0.1.0` tag and release notes from `CHANGELOG.md` (set its date).
9. Publish the release as **source only**: attach no wheel, sdist or image. A later package-index or image publication needs a separate owner decision, and any prebuilt image also needs blocker 4 resolved.

## 20. Owner-operated runtime validation (owner-reported, 2026-12-06)

The owner ran the section 18 commands on their Mac. An initial Docker CLI availability problem was fixed, then the complete validation was run again and succeeded.

| Check | Owner-reported result |
| --- | --- |
| Full offline suite | **PASS**: 1166 passed in 41.28 s |
| Security audit suite (`test_security_audit_m09.py`) | **PASS**: 58 passed in 2.84 s |
| Docker validation (`sh scripts/validate_docker.sh`) | **PASS**: all 15 steps |
| Validated image ID | `sha256:9cfa7266602bdf9dcb31ad4acc5be4a3ca5ea09f7f658243111531f429ed0d5a` |

**Runtime properties confirmed by the owner:**
- UID 10001;
- network disabled;
- read-only root filesystem;
- no Linux capabilities;
- authentication enforced;
- licence and notice files shipped;
- no pip in the runtime;
- data directory mode 0700;
- all offline integration probes passed;
- quota persistence across container replacement.

**Scope of this evidence:**

- It is **runtime validation, not a vulnerability scan.** The vulnerability evidence is the Trivy scan of the RC image `sha256:9a6903be…` (section 5). The owner-validated image `sha256:9cfa7266…` was **not scanned**.
- That image no longer exists on this machine: `validate_docker.sh` removes the image it builds unless `KEEP_IMAGE=1` is set. Its contents could not be compared with the scanned RC image.
- The two IDs come from separate local builds. Docker builds here are not bit-for-bit reproducible, because layer timestamps differ, so different IDs do not by themselves mean different contents. Equivalence is **NOT VERIFIED**.
- Both builds use the same pinned base digests, Dockerfile and `uv.lock`, so the OS package set, which carries all 193 scanner findings, is expected to be identical.
- To scan exactly what is validated, use `KEEP_IMAGE=1` and scan that image ID (section 19, step 3).
- 1166 was the suite size at the time. The final review adds one packaging test, giving 1167 (section 21.7).
- Platform: the owner's Mac, linux/arm64. **linux/amd64 remains NOT VERIFIED.** **GitHub-hosted CI remains NOT VERIFIED.**

## 21. Final distribution review (owner request, 2026-12-06)

Owner direction: prepare v0.1.0 as a **source-only GitHub release**. Prebuilt Docker images, container-registry packages and PyPI packages are deferred, and no wheel or sdist is attached to the release. M09.3 was not started.

### 21.1 Public documentation privacy

**Current documents, changed with technical evidence preserved:**

| File | Before | After |
| --- | --- | --- |
| `docs/milestones/M07_2_VALIDATION_REPORT.md:151` | `cd` into the owner's absolute home path | `cd /path/to/zero-cost-llm-gateway   # repository root` |
| `docs/milestones/M07_3_VALIDATION_REPORT.md:194` | the same | the same replacement |
| `docs/milestones/M07_3_VALIDATION_REPORT.md:120` | absolute path of a temporary session script under `/private/tmp/claude-<uid>/s/<session>/…` | "a temporary local script, `checks.sh`, outside the repository" |

The commands, dates and results of those reports are unchanged.

**Scan of every file in the 188-path publication manifest:** patterns covered `/Users/`, `/home/`, the owner's name, the account name, e-mail domains, `Desktop/`, host names and session paths. After the change, the only remaining matches are deliberate:
- `NOTICE` and `docs/milestones/M06_VALIDATION_REPORT.md` (lines 59 and 301) name the copyright holder, the owner's public GitHub account name. This was the owner's Apache-2.0 decision in M06.

**Personal information in Git history before the section 24 rewrite (redacted):**

| Where | What | Status |
| --- | --- | --- |
| Commit metadata of all 11 commits | Author and committer: the GitHub account name and a personal webmail address (redacted) | **Removed** (section 24) |
| The M07.2 commit, `docs/milestones/M07_2_VALIDATION_REPORT.md` | `cd /Users/<macOS-account>/Desktop/zero-cost-llm-gateway`. A personal home-directory path | **Removed** from the public history (section 24) |
| The M07.3 commit, `docs/milestones/M07_3_VALIDATION_REPORT.md` | The same home path, plus `/private/tmp/claude-501/s/<session-id>/scratchpad/checks.sh`: a macOS uid (501, the default first-user uid) and a tool session identifier | **Removed** from the public history (section 24) |
| The initial commit, `NOTICE` and the M06 report | Copyright holder: the public GitHub account name | Intended |

- **No other personal data was found** in any added line of any commit on any ref: no phone number, postal address, other e-mail address or host name.
- **Commit messages** contain only the `Co-Authored-By` trailer with Anthropic's `noreply` address.
- **Refs:** 5 branches and 3 local `refs/codex/turn-diffs/checkpoints/*` refs from a coding tool. The scan covered all of them. The checkpoint refs are local tool state: push only named branches, never `--mirror` or `--all` (M09.1-F09).

### 21.2 Source distribution contents

`pyproject.toml` now has:

```toml
[tool.hatch.build.targets.sdist]
exclude = ["/AGENTS.md", "/CLAUDE.md", "/docs/milestones"]
```

- **The three paths stay in the repository.** None is needed to build, test or install the package. The only test reference is a comment in `tests/unit/test_registry.py:334`, and the full suite passes from the unpacked sdist (section 21.3).
- **User documentation in `docs/` links to milestone reports.** Inside the unpacked sdist those links do not resolve; they work in the repository.
- **Kept:**
  - source, tests, examples and scripts;
  - `pyproject.toml` and `uv.lock`;
  - `LICENSE` and `NOTICE`;
  - the README, CHANGELOG, CONTRIBUTING and `docs/` (user documentation and ADRs);
  - `config/*.example.yaml`, `.env.example`;
  - the Dockerfile, compose file and packaging inputs, so the image can be built from the sdist;
  - `.github/`.
- **Regression test:** `test_sdist_excludes_only_repository_process_documents` pins the exclusion list exactly. It fails if an include list appears, or if a rule would exclude `src`, `tests`, `LICENSE`, `NOTICE`, `README.md`, `pyproject.toml` or `uv.lock`.

### 21.3 Rebuilt artifacts and isolated installs

Method:
- a fresh snapshot of the 188-path manifest (SHA-256 `7f250c3c4cece0e0a3654ff15b92e95786386174d68ac440053f4d14dbe1fc09`), matched exactly;
- run in `python:3.12-slim@sha256:5b5fe805…` as uid 1000 with pinned uv 0.9.26 and no inherited `ZEROCOST_*` variable;
- dependencies from PyPI, hash-checked;
- local build only: **nothing was uploaded**, and the artifacts were discarded with the container.

| Artifact | Size | Files | SHA-256 (this local build) |
| --- | --- | --- | --- |
| `zerocost_gateway-0.1.0-py3-none-any.whl` | 168,214 bytes | 64 | `c12d1ef4a86fd5633a68203d3e0867a115e689cf1affc7ba68a9b1e32adac05d` |
| `zerocost_gateway-0.1.0.tar.gz` | 545,227 bytes (was 718,703) | 167 (was 188) | `42f21fc2425fa5254e44a2c7c10d6d8ba10785299d513ea162c7208cc28c7f18` |

| Check | Result |
| --- | --- |
| `uv lock --check` | **PASS** |
| Private-artifact patterns in either artifact (env files, local config, databases, keys, PEM, logs, caches, venvs, `data/`, `.runtime`, backups, `.DS_Store`) | **PASS**: none |
| Wheel contents | **PASS**: only `zerocost_gateway/` and its `.dist-info` (`licenses/LICENSE`, `licenses/NOTICE`). Metadata: `License-Expression: Apache-2.0`, `License-File: LICENSE`, `License-File: NOTICE`, `Requires-Python: <3.13,>=3.12` |
| Sdist equals the manifest minus the three exclusions, plus `PKG-INFO` | **PASS**: exact match; no excluded path present; required files present |
| Isolated install from the **wheel** (new venv; hash-checked dependencies from `uv export --locked --no-dev`; wheel `--no-deps`) | **PASS**: imports from `site-packages`; MOCK completion 200 with `x-zerocost-synthetic: mock`; `/v1/models` without a key 401; `/version` `0.1.0`; `doctor --help` OK |
| Isolated install from the **sdist** (separate venv; built from the sdist by hatchling with `--no-binary zerocost-gateway`) | **PASS**: the same checks |
| Wheel and sdist installs | **PASS**: identical package files (`diff -r`, excluding `__pycache__`) |
| Test suite from the unpacked sdist (`uv sync --locked --all-groups`, `pytest -q`) | **PASS**: 1160 passed and 7 skipped. The 7 need `git`, which the slim image lacks; they pass on the host and in the section 11 git-enabled run. Ruff check and format pass on the sdist tree |

The wheel grew by 314 bytes because the README, embedded in package metadata, changed; the package files did not change.

### 21.4 Publication scope (documentation)

- **README:** a "Distribution: source only" note under the status line; the Docker Compose path says the image is built locally; linux/arm64-only container testing added to known limitations; the licence section says redistributing a built image makes its licence obligations, including Debian GPL/LGPL source availability, the redistributor's, with a link to OPERATIONS §7.
- **CHANGELOG `[0.1.0]`:** a "Distribution" section covering source only, the future-image blocker and the sdist exclusions. The container image is described as built locally from source.
- **OPERATIONS §7:** the sentence "Publishing the source repository alone carries no such obligation" was **removed**, because it claimed too much. It is replaced by a v0.1.0 scope statement:
  - no prebuilt image, registry package or PyPI package, and no attachments;
  - the GPL/LGPL obligation is unresolved and **blocks any future prebuilt image distribution**;
  - deferral "does not settle every licensing question";
  - the repository's own licence and its dependencies' licences still apply.
- **`packaging/SOURCES.txt`:** unchanged; it was already accurate for anyone who builds and redistributes an image.

### 21.5 Vulnerability reporting

- **SECURITY.md "Reporting a vulnerability"** names GitHub **Private Vulnerability Reporting** (the **Report a vulnerability** button on the Security tab) as the intended channel, and says what to include and never include.
- It states **"Current status: not yet enabled"**: the maintainer enables it after the repository becomes public and will update that line.
- Until then, reporters are asked to open a public issue requesting a private contact, **with no vulnerability details**.
- No e-mail address or other contact was invented.
- **GitHub must actually have it enabled before the status line changes** (section 19, step 6).

### 21.6 Final scan evidence

- **Severity totals preserved:** 0 CRITICAL, 47 HIGH, 62 MEDIUM, 72 LOW, **12 UNKNOWN**: 193 OS findings, none with a fix, and no Python findings (section 5).
- **The 12 UNKNOWN findings are identified** with their applicability and remaining uncertainty in section 5:
  - dpkg 1, liblzma5 3, libseccomp2 7 and perl-base 1;
  - 2 not reachable;
  - 7 not reachable in the image, but possibly relevant to the host runtime;
  - 3 loaded through `shutil` with no project use: uncertainty remains.
- **M09.1 dispositions remain valid** for the scanned final image. No runtime or dependency code changed in this review (`src/`, `uv.lock`, Dockerfile and `.dockerignore` are unchanged), so no new vulnerability scan was required or run.
- The owner's successful runtime validation (section 20) is not a scan.
- Only linux/arm64 runtime validation has occurred. GitHub-hosted CI remains **NOT VERIFIED**.

### 21.7 Verification after the review changes

| Check | Command | Result |
| --- | --- | --- |
| Packaging tests | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider tests/unit/test_packaging_m09.py` | **PASS**: 10 passed |
| Full offline suite | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider` | **PASS**: **1167 passed** in 40.96 s |
| Ruff | `ruff check .` / `ruff format --check .` | **PASS**: 169 files formatted |
| Compose | `docker compose config --quiet` | **PASS** |
| Whitespace | `git diff --check` | **PASS** |
| Artifact build, inspection, both installs, sdist test suite | section 21.3 | **PASS** |
| Credential scan, working tree | gitleaks v8.30.1 (`ghcr.io/gitleaks/gitleaks@sha256:c00b6bd0…`, offline, redacted) `dir` on a fresh 188-path snapshot | **PASS**: 1 finding, the known synthetic `curl-auth-header` in `M07_1_VALIDATION_REPORT.md:183` (M09.1-F11, closed) |
| Credential scan, history | gitleaks `git --log-opts=--all` on a bare mirror (8 refs, 11 commits; the working tree was not mounted) | **PASS**: the same single synthetic finding, in the M07.1 commit |
| Key-shape and personal-path patterns in changed and new files | Groq, Gemini, OpenRouter and OpenAI key shapes, private keys, `/Users/`, webmail address, account name, session paths | **PASS**: the only match is this report's own description of the scan |
| Private-artifact check | the manifest against env, local config, data, venv, database, key, PEM, cache, `.runtime` and backup patterns; ignored paths against the manifest | **PASS**: only `.env.example`; 0 ignored paths in the manifest. Ignored files were listed by name only, never opened |
| Docker validation after the review | | Not rerun: no image input changed except README metadata text. The last runs were 15/15 (this session) and 15/15 (owner, section 20) |

**Changes in this review:**
- `pyproject.toml`;
- `tests/unit/test_packaging_m09.py`;
- `README.md`, `CHANGELOG.md`;
- `docs/OPERATIONS.md`, `docs/SECURITY.md`;
- `docs/milestones/M07_2_VALIDATION_REPORT.md` (1 line), `docs/milestones/M07_3_VALIDATION_REPORT.md` (2 lines);
- this report.

**Still not done:** no commit, tag, push, remote, history rewrite, ref or image deletion, upload or publication, and M09.3 was not started.

**Status: READY_FOR_REVIEW** until the owner accepts this review. Superseded in part by sections 22 and 23.

## 22. Final owner evidence and repository identity (2026-12-06)

### 22.1 Owner-operated results (owner-reported, macOS)

| Check | Result |
| --- | --- |
| Full offline suite, after the final distribution review | **PASS**: 1167 passed in 44.26 s |
| Security audit suite | **PASS**: 58/58 (section 20) |
| Docker validation | **PASS**: 15/15 (section 20) |

The owner accepts all local release-candidate technical checks **within their documented scope**:
- offline;
- synthetic data;
- linux/arm64 only;
- GitHub-hosted CI NOT VERIFIED;
- runtime validation is not a vulnerability scan.

### 22.2 Repository identity

Confirmed by the owner:

| Item | Value |
| --- | --- |
| GitHub owner | `Arnaudtav42` |
| Repository | `LLM-gateway` |
| URL | https://github.com/Arnaudtav42/LLM-gateway |

**Unchanged:**
- the project display name, ZeroCost LLM Gateway;
- the Python package `zerocost-gateway` and module `zerocost_gateway`;
- the `ZEROCOST_*` settings;
- the CLIs.

| File | Change |
| --- | --- |
| `README.md` | Quickstart: `git clone https://github.com/Arnaudtav42/LLM-gateway.git zerocost-gateway`. The target directory is unchanged, so every later quickstart step stays as verified |
| `CONTRIBUTING.md` | Repository link and the same clone commands before `uv sync` |
| `pyproject.toml` | `[project.urls]`: `Homepage` and `Repository` = the URL; `Issues` = `…/issues`. The wheel now carries three `Project-URL` lines. `uv.lock` is unchanged and `uv lock --check` passes |
| `Dockerfile` | Label `org.opencontainers.image.source` = the URL. A label only: no runtime or package change |
| `packaging/SOURCES.txt` | Names the repository URL as the project's source location |
| `docs/SECURITY.md` | The "Security tab" text links to `…/security`; the channel is still described as **not yet enabled** |
| `.github/ISSUE_TEMPLATE/config.yml` | A contact link "Security vulnerability" → `…/security/policy`. GitHub serves that page from `docs/SECURITY.md` |
| `tests/unit/test_packaging_m09.py` | `test_repository_url_is_consistent_and_no_placeholder_remains` checks:<br>• `[project.urls]` exactly;<br>• the image source label;<br>• the clone commands in the README and CONTRIBUTING;<br>• SOURCES.txt;<br>• that no `<repository-url>` remains in public documents;<br>• that every `github.com/Arnaudtav42/…` reference names `LLM-gateway` |

Not changed on purpose:
- **CHANGELOG link references to a release tag:** they would not resolve before the tag exists.
- **Historical milestone reports.**

**Link verification:**

| Check | Result |
| --- | --- |
| Relative links in all 51 Markdown files to be published, including GitHub-style `#anchor`s | **PASS**: 183 links checked, 0 broken |
| Repository-specific URLs | 11 occurrences, all of `https://github.com/Arnaudtav42/LLM-gateway` (`.git`, `/issues`, `/security`, `/security/policy`): consistent |
| Remote existence on GitHub | **NOT VERIFIED.** No request was sent and no remote is configured. `/security/policy` and the advisory form work only once the repository is public with `SECURITY.md`, and the form only after Private Vulnerability Reporting is enabled |

### 22.3 Verification after these changes

| Check | Result |
| --- | --- |
| Full offline suite (host) | **PASS**: **1168 passed** in 42.59 s. The owner's 1167 plus the repository-URL test |
| Security audit suite | **PASS**: 58 passed |
| Packaging tests | **PASS**: 11 passed |
| Ruff check and format, `git diff --check`, `docker compose config --quiet` | **PASS** |
| Docker validation | **PASS 15/15**: `KEEP_IMAGE=1 sh scripts/validate_docker.sh`. Image `sha256:4d01b47ba2ea12d59985f6dcd275120263d1ef95b08ab433f950fc63bc6b25a9`, linux/arm64, 501,122,386 bytes, source label present. Probe: `uid=10001 health=200 version=200 auth-deny=401 egress=blocked license=shipped notices=shipped pip=absent data=0700`. The image is kept for review |
| **Vulnerability scan of that same image** | **PASS**: Trivy 0.77.0 offline, same DB (UpdatedAt 2026-12-06 01:12:45 UTC), scanned 2026-12-06T17:49:32Z. **0 CRITICAL, 47 HIGH, 62 MEDIUM, 72 LOW, 12 UNKNOWN (193)**, none fixable, no Python findings. Compared entry by entry with the RC scan: **identical** (0 new, 0 removed). This closes the section 20 gap: this image was both runtime-validated and scanned. Section 5's dispositions, including the 12 UNKNOWN, apply unchanged |
| Wheel and sdist rebuilt and installed (section 21.3 method; manifest SHA-256 `7f250c3c…fc09`, 188 paths) | **PASS**. Wheel 168,275 bytes, `cca1ba9a0297ba55f37e7c2ae315f667ab21e92d4ffc5f04d66822002ae2ed57`. Sdist 546,118 bytes, 167 files, `cf9dd5fba1adf75e2969370097cdf6a1ca5d09f46489ba75ef338fb93c89b879`. Nothing flagged; the sdist equals the manifest minus the exclusions; both installs pass the smoke checks with identical package files; the unpacked sdist passes 1161 with 7 skipped (no git). Nothing uploaded |
| Credential scan, working tree | **PASS**: gitleaks on the new snapshot: only the known synthetic F11 finding |

**Docker artifacts added:**
- the kept validation image `zerocost-gateway-validation:zcgw-validate-20261206184806-64304`.

No image or ref was deleted.

## 23. History privacy remediation (owner request, 2026-12-06): pending

**Owner objective:**
- The owner's real first and last name must not appear in the public repository or its history.
- The public identity is `Arnaudtav42`.
- The earlier acceptance of the Git author e-mail (F10) stands.

**Done in this step:** the inventory, the backup strategy and the remediation and verification plans. **No history was rewritten** in this step, and no ref was deleted. **Superseded by section 24**, where Option B was executed.

**Summary of the inventory.** Personal values are not repeated here. The full inventory and the plan are in a private owner document outside the repository, which is not to be published.

- Author and committer display names on all 11 commits are already `Arnaudtav42`. Commit messages contain no personal data.
- **Branch history:** three historical versions of two milestone reports (M07_2 and M07_3) contain a personal home-directory path and a tool session path. Their current versions were corrected in section 21.1.
- **Local tool checkpoints:** three `refs/codex/*` refs point to directory snapshots (trees, not commits). They contain four further old document versions with the same home path. They are local only and must never be pushed.
- **The accepted e-mail address itself discloses part of the owner's real name.** Keeping it, as F10 allows, would leave that information in the metadata of every commit. The owner must therefore choose:
  - Option A: rewrite the paths only, and keep the e-mail; 8 commits change.
  - Option B: rewrite the paths and replace the e-mail with the GitHub no-reply address; all 11 commits change, including the M07.1 commit, which needs explicit authorization.

  Only Option B meets the objective.

**Backup strategy:**
- **Copies:**
  - a bare mirror with its remote removed, plus a bundle of all 8 refs;
  - the uncommitted M09.2 work as a binary patch, a tar of the untracked non-ignored files, and checksums.
- **Location:** a private directory outside the repository and outside synced folders.
- **Excluded:** no ignored, private, credential or database file.
- **Rehearsed in scratch: PASS.** All 8 refs and all 188 working-tree files were restored byte-identically from both copies.

**Effect on milestone references:**
- **Changing hashes:** under Option A, the 8 commits from M07.2 to the M09.1 consolidation get new hashes. Under Option B, the initial, M06 and M07.1 commits change too.
- **Historical reports:** their copies in history keep the old hashes.
- **Current documents:** CLAUDE.md, ROADMAP and this report get the new hashes. The old→new mapping stays private, as the owner decided at execution (section 24).

**After an authorized rewrite**, the plan verifies:
- no personal data in any commit reachable from the branches;
- the full-history gitleaks scan;
- production source equivalence for every old→new pair;
- topology, dates, messages and milestone branch targets;
- the working-tree checksums;
- `pytest` (**1168** expected), Ruff and `git diff --check`;
- that no private artifact is tracked;
- `git fsck`.

**Status (at the time of section 23):** M09.2 remained **READY_FOR_REVIEW** pending the privacy remediation. No commit, tag, push, remote, history rewrite, ref or image deletion, or publication was made. M09.3 was not started.

## 24. History privacy remediation executed (owner-authorized, 2026-12-06)

**Owner decision:**
- Option B. This supersedes the earlier acceptance of the personal author e-mail (F10).
- **Public identity:** `Arnaudtav42`, with the GitHub no-reply address.
- **Explicitly authorized:**
  - installing git-filter-repo;
  - the backups;
  - rewriting all 11 commits in an isolated copy;
  - rewriting the five branches;
  - an exceptional rewrite of the protected M07.1 commit, solely for this remediation;
  - replacing the author and committer e-mail;
  - sanitizing historical filesystem paths.

No other history change was made. Production behaviour is unchanged.

Personal values are not repeated in this section. The backup, the private remediation plan and the **old→new commit mapping** are kept privately outside the repository and are not published.

### 24.1 Backup (before any rewrite)

- **Location:** a durable private directory under the owner's home (`~/.local/share/…`), outside the repository, outside synced folders and not in `/private/tmp`. Directory mode `0700`, files `0600`.
- **Encryption:** at rest by the existing FileVault full-disk encryption (status On). No password was generated or handled.
- **Contents:**
  - a bare mirror with its remote removed, plus a bundle: all 8 refs (the five branches and the three checkpoint refs);
  - `HEAD` and a ref list;
  - the uncommitted M09.2 work: a binary patch of tracked changes and a tar of the 10 untracked non-ignored files;
  - SHA-256 checksums of all 188 working-tree files, and a checksum manifest of the backup itself;
  - the private remediation plan;
  - after the rewrite: the replacement rules and the private commit and ref maps.
- **Excluded:** no ignored file, private configuration, credential, storage key or owner database. The tar contains 0 ignored paths.

| Restore verification, before the rewrite | Result |
| --- | --- |
| Backup files against their checksum manifest | **PASS** |
| `git bundle verify`; no remote in the mirror | **PASS** |
| Restore from the mirror: all 8 refs identical (0 mismatches), HEAD restored, all 188 working-tree files byte-identical after applying the patch and tar, `git fsck` clean | **PASS** |
| The same restore from the bundle | **PASS** |
| Repository refs and working tree unchanged between backup and integration | **PASS** |

### 24.2 Isolated rewrite

**Tool:** git-filter-repo 2.47.0, installed into a throwaway virtual environment from PyPI with `--require-hashes` (wheel SHA-256 `2cd04929b9024e83e65db571cbe36aec65ead0cb5f9ec5abe42158654af5ad83`). Git is 2.39.3.

**Rewrite:** done in a fresh mirror clone outside the repository, never in the working repository. The tool's fresh-clone check was overridden with `--force`, because the copy's remote had been removed on purpose. Options:
- `--refs` naming the five branches only; the checkpoint refs were excluded;
- `--replace-text` with two rules: the home path in a `cd` line becomes `cd /path/to/zero-cost-llm-gateway   # repository root`, and the tool-session script path becomes generic text. The rules contain no personal data;
- the author and committer e-mail on every commit set to the GitHub no-reply address;
- the display name kept as `Arnaudtav42`;
- `--prune-empty never --prune-degenerate never`.

**Result:**
- **11 commits rewritten, 5 branches updated.**
- 3 historical file versions changed (2 milestone reports); every other file is unchanged.

**Verification before integration** (all on the isolated copy; any failure would have stopped the work):

| Check | Result |
| --- | --- |
| All 11 commits rewritten and reachable from the branches; exactly the five intended branches, each pointing to the mapped commit; no replace refs | **PASS** |
| Topology: linear, order preserved, every parent maps to the rewritten parent | **PASS** |
| Author and committer names (`Arnaudtav42`) and dates byte-identical; messages byte-identical; no signatures | **PASS** |
| Author and committer e-mail: the GitHub no-reply address on all 11 commits | **PASS** |
| Tree comparison of every old/new pair: same file set. Only the M07_2 and M07_3 reports differ, in 8 of 11 commits. `src`, `tests`, `scripts`, `examples`, `config`, `packaging`, `pyproject.toml`, `uv.lock`, `Dockerfile`, `compose.yaml`, `.github`, ignore files, `.env.example`, `LICENSE` and `NOTICE` are **byte-identical** in all 11 | **PASS** |
| Each changed file equals the original with only the two approved replacements applied, so the technical evidence is preserved | **PASS** |
| Personal-data scan of the public history: every blob, path, identity and message reachable from the five branches (514 objects, 354 blobs). Patterns: account name, real last name, real first name outside the handle, macOS and Linux home paths, `Desktop/`, session paths, webmail addresses | **PASS**: 0 hits |
| Reachability: no pre-rewrite commit, none of the 3 checkpoint trees, none of their 4 blobs with personal data and none of the 3 original personal-path blobs is reachable from the branches | **PASS** |
| Negative control: the same verifier run against the original history | Fails as expected (5 checks), so it detects these problems |
| gitleaks v8.30.1, `git --log-opts=--branches`, offline, redacted | **PASS**: 1 finding, the known synthetic key in `M07_1_VALIDATION_REPORT.md:183` (M09.1-F11), now in the M07.1 commit `2f9455d` |
| Rewritten `m09-release-audit` plus the backed-up M09.2 work: all 188 files byte-identical to the working tree | **PASS** |
| In that rebuilt tree, imports resolved from its own `src/`: full suite, Ruff check and format, `git diff --check` | **PASS**: 1168 passed; 169 files formatted |
| `git fsck` | **PASS** |

### 24.3 Integration

**Steps:**
1. `git fetch --update-head-ok <isolated copy>` with five explicit `+refs/heads/<branch>:refs/heads/<branch>` refspecs.
2. `git reset -q`: a mixed reset that refreshes the index only. **No `--hard`**; the working tree was not touched.
3. Repository-local identity set: `user.name Arnaudtav42` and `user.email` the GitHub no-reply address. Global configuration unchanged.

| Check after integration (working repository) | Result |
| --- | --- |
| The full section 24.2 verifier against the working repository | **PASS** (all checks) |
| The three checkpoint refs: identical to before (kept locally, not rewritten, not reachable from any branch) | **PASS** |
| Working tree: all 188 files byte-identical to the backup checksums | **PASS** |
| Ignored private files: size, timestamp and mode of every ignored path unchanged (metadata only; contents never read) | **PASS** |
| `git status`: identical to before, except the M07_2 and M07_3 reports, which now equal HEAD and no longer show as modified | **PASS** |
| No tracked file is ignored; no private artifact tracked (only `.env.example`); nothing staged; no remote; no replace refs; `git fsck` clean | **PASS** |

The working repository's object store still holds the pre-rewrite commits, through reflogs and `ORIG_HEAD`, and the checkpoint trees. **The complete local repository is therefore not free of personal information. This is intended:** the private refs and backups are retained, and only the five branches form the intended public history. Publication must push named branches only, never `--mirror` or `--all`, and never `refs/codex/*`.

### 24.4 Milestone commits after the rewrite

| Milestone | Commit | Branch tip |
| --- | --- | --- |
| Baseline through M06 | `413d943` | |
| M06 closure | `bab07d5` | `m06-consolidation` |
| M07.1 | `2f9455d` | |
| M07.2 | `b3cf949` | |
| M07.3 | `6b00852` | |
| M07.4 | `f9ff6df` | `m07-offline-execution` |
| M08.1 | `e42322e` | |
| M08.2 | `ca2e507` | |
| M08.3 | `0722f1f` | |
| M08.4 | `9bee912` | `main`, `m08-observability` |
| M09.1 consolidation | `731c0da778769b19fe1ba4d72b7f08514b3f4151` | `m09-release-audit` (HEAD) |

**Updated:** CLAUDE.md (status line, M08 identifiers, the protected M07.1 commit rule, and a rule for the local identity), ROADMAP (M08 identifiers, the F10 status and this table in short form) and this report. The M09.1 report records F10 as **RESOLVED**, with the earlier acceptance kept as superseded history.

**Historical reports (M06 to M09.1) keep the commit identifiers they were written with**, as unchanged evidence. Those identifiers belong to the pre-rewrite history and do not resolve; each names its milestone, so the commit can be found by its subject. All 10 identifiers cited in the reports belong to the 11 rewritten commits, so no citation is orphaned.

### 24.5 Final verification (working repository, after the documentation updates)

| Check | Result |
| --- | --- |
| Full offline suite | **PASS**: **1168 passed** in 40.73 s |
| Security audit and packaging suites | **PASS**: 69 passed (58 + 11) |
| Ruff check and format, `git diff --check`, `docker compose config --quiet` | **PASS** |
| Relative Markdown links and anchors (51 files) | **PASS**: 184 links, 0 broken |
| Uncommitted M09.2 work | Preserved byte-identically through the integration (section 24.3). It was then changed only by the documentation updates of section 24.4 |

**Not done:** no M09.2 commit, remote, push, tag, publication, ref deletion or image deletion, and M09.3 was not started.

**Status:** M09.2 remains **READY_FOR_REVIEW**.

**Remaining publication blockers:**
- the owner's review and authorization to commit M09.2;
- enabling GitHub Private Vulnerability Reporting after the repository is public;
- the hosted CI run before tagging;
- for any future prebuilt image only, the Debian GPL/LGPL source obligation.

## 25. Owner validation (2026-12-06): VALIDATED

The owner accepted the completed privacy remediation and the release-candidate verification, and marked **M09.2 VALIDATED**. **M09.3 Final Consolidation & GitHub Release** is **IN_PROGRESS**. M09 remains IN_PROGRESS.

**Final accepted evidence:**

- 1168 offline tests passing; security and packaging tests 69/69;
- Docker validation 15/15;
- the validated Docker image scanned with Trivy, with no new vulnerability findings (section 22.3);
- Python dependency audits completed (pip-audit: no known vulnerabilities);
- the wheel and sdist validated, and clean installation verified;
- public Git history privacy scan clean: all 11 commits sanitized, all five branches preserved, production source unchanged by the rewrite (section 24);
- the repository-local GitHub no-reply identity configured;
- backup restoration verified;
- the repository URL confirmed (`https://github.com/Arnaudtav42/LLM-gateway`).

**Scope of the validation:**
- offline, synthetic data, linux/arm64;
- GitHub-hosted CI is **NOT VERIFIED** until it runs;
- no independent security audit, penetration test or certification has been performed;
- every documented residual risk stands, as listed in sections 5, 6 and 16 and in [SECURITY.md](../SECURITY.md#supported-deployment-model-and-limitations-v010).

**Publication scope (M09.3):** ZeroCost LLM Gateway 0.1.0, Apache-2.0, a **source-only experimental release** at https://github.com/Arnaudtav42/LLM-gateway.
- No PyPI, prebuilt container or GHCR publication, and no wheel or sdist attachments.
- The Debian GPL/LGPL corresponding-source obligation remains outstanding for any future image distribution.
- The private backups, mappings, replacement rules, checkpoint refs and the unsanitized history are never published.
- Only explicitly authorized named refs are pushed; never `--mirror` or `--all`.

This report is committed as part of the M09.2 consolidation commit, which therefore cannot quote its own identifier. That identifier, and the verified state of `main`, are recorded with the M09.3 results.
