# H04 — Secure Container Rehearsal

| Item | Value |
| --- | --- |
| Status | **VALIDATED** (owner, 2026-12-08, within the documented offline container rehearsal scope; the limitations in sections 4, 9 and 12 remain: internet-connected namespace isolation is an H05 stage 0 check, no x86-64 build, no new provider capability validated live, residual image vulnerabilities documented) |
| Branch | `hackathon-readiness`, on top of `d029bff` (`docs(h03): add hackathon agent configuration and operator guide`) |
| Date | 2026-12-07 |
| Scope | A real container rehearsal on Docker Desktop with synthetic configurations, credentials, provider responses and ledgers only. **No production source change** |
| Live inference | None. In the production image the gateway ran with `--network none`. In the instrumented image, upstream traffic went to an in-process `httpx.MockTransport` inside a `--network none` container |
| Owner data | Not read, not modified, not migrated. No private configuration file was opened |
| Commit | `test(h04): validate hardened container agent execution` on `hackathon-readiness` (local commit authorized by the owner at H04 closure; not pushed) |

**Labels used in this report:**
- **OBSERVED (container):** measured in this rehearsal on the real image.
- **OFFLINE:** in-process tests against the real gateway with synthetic providers.
- **NOT VERIFIED:** not tested; the reason is stated.

**Files added or changed by H04 (uncommitted):**

| File | Purpose |
| --- | --- |
| [`tests/container_rehearsal/run_rehearsal.sh`](../../tests/container_rehearsal/run_rehearsal.sh) | The whole rehearsal: phases 1–3, labelled resources, cleanup trap. Usage: `sh tests/container_rehearsal/run_rehearsal.sh OUTPUT_DIR` |
| [`tests/container_rehearsal/client_checks.py`](../../tests/container_rehearsal/client_checks.py) | Checks run from the trusted client container (production, instrumented, hang and after-restart modes) |
| [`tests/container_rehearsal/synthetic_server.py`](../../tests/container_rehearsal/synthetic_server.py) | **Test-only.** Runs the real gateway app with a synthetic upstream transport. Used only in the instrumented image |
| [`tests/container_rehearsal/ledger_report.py`](../../tests/container_rehearsal/ledger_report.py) | Read-only (`mode=ro`) ledger inventory, plus a sidecar probe |
| [`tests/container_rehearsal/Dockerfile.synthetic`](../../tests/container_rehearsal/Dockerfile.synthetic) | Test-only image built on top of the production image; label `org.zerocost.h04.instrumented=test-only` |
| [`tests/container_rehearsal/Dockerfile.client`](../../tests/container_rehearsal/Dockerfile.client) | Trusted client image (locked `examples` group, uid 10002, no `uv` at runtime) |
| [`tests/integration/test_gemini_guard_h04.py`](../../tests/integration/test_gemini_guard_h04.py) | 10 synthetic-clock tests of the Gemini continuation guard (section 7) |
| [`config/agent.example.yaml`](../../config/agent.example.yaml) | Guard moved to a new `provider`-type scope, window 1860 s (section 7) |
| [`docs/hackathon/AGENT_GUIDE.md`](AGENT_GUIDE.md) | Section 5: corrected guard sizing and its documented limits |
| [`docs/hackathon/H04_REHEARSAL.md`](H04_REHEARSAL.md), [`H05_CANARY_PLAN.md`](H05_CANARY_PLAN.md), [`ROADMAP`](../ROADMAP.md), [`CLAUDE.md`](../../CLAUDE.md) | Status and H04 readiness notes |

None of these files is in the production image: [`.dockerignore`](../../.dockerignore) is an allowlist (`pyproject.toml`, `uv.lock`, `README.md`, `LICENSE`, `NOTICE`, `src/`, `scripts/third_party_notices.py`, `packaging/SOURCES.txt`). `tests/`, `config/` and `data/` are never in the build context.

## 1. H03 consolidation commit

H03 was marked VALIDATED, and H04 IN_PROGRESS, in the H03 report, the ROADMAP and `CLAUDE.md`. The owner authorized a local commit, created as:

- `d029bff` — `docs(h03): add hackathon agent configuration and operator guide`, on `hackathon-readiness`.

These checks ran on the staged content first, chained with `&&`; all PASS:
- the corrected blocking privacy gate;
- the credential scan (gitleaks on a copy of the staged tree; only the known, documented `curl-auth-header` example in `M07_1_VALIDATION_REPORT.md`);
- `git diff --cached --check`;
- Ruff check and format;
- the full suite with all locked groups (1472 passed).

Nothing was pushed or merged. `main` and the `v0.1.0` tag and release are untouched.

## 2. Runtime versions and image identity

`sh scripts/validate_docker.sh` ran first: **PASS**, all 15 steps. It built the image `zerocost-gateway-validation:zcgw-validate-20261207130214-54109`. The rehearsal image `zcgw-h04:rehearsal` is that same image, with the same ID.

**Image identity** (OBSERVED; this image, not inherited from M09):

| Item | Value |
| --- | --- |
| Image ID | `sha256:80c9e126897cd4d78c48f827416936ef274636bda06d0df6ae28ecfda617472b` |
| Registry digest | None: built locally, never pushed (`RepoDigests` empty) |
| Architecture | `linux/arm64` (Docker Desktop 20.10.22, linuxkit kernel 5.15.49) |
| Base | `python:3.12-slim`, pinned by digest in the [`Dockerfile`](../../Dockerfile); Debian 13.8 |
| Built | `Created` 2026-12-07T09:02:41Z. The later `validate_docker.sh` build of the current tree hit Docker's layer cache for every step and produced the same ID, so the image content matches this tree. The build context (the `.dockerignore` allowlist) is identical at `d029bff` and in this working tree: H03 and H04 changed nothing in `src/`, `pyproject.toml` or `uv.lock` |
| Runtime user | `gateway`, uid 10001, gid 999 |
| Python | 3.12.16 |
| Python `ssl` | `OpenSSL 3.5.10 1 Dec 2026` (Debian `libssl3t64`, `openssl` and `openssl-provider-legacy` 3.5.10-1~deb13u1) |
| `cryptography` | 51.0.1, with its own bundled `OpenSSL 4.1.1 1 Dec 2026` |
| SQLite | 3.46.1 (`libsqlite3-0` 3.46.1-7+deb13u2) |
| Python distributions | 69 (full list below). `zerocost_gateway.local_server.runtime_supported()` returns True |

**The OpenSSL fix is present.** The M09.1 blocking advisory needed OpenSSL ≥ 3.5.10 for the Python `ssl` module. The image links 3.5.10 from Debian's 3.5.10-1~deb13u1 packages. `cryptography` uses its own OpenSSL 4.1.1 build, which is not affected. The gateway's own runtime check (`runtime_supported`) passes in the image.

**Installed runtime distributions (69,** listed with `importlib.metadata` inside the container; `pip` is absent from the image**):** Jinja2 3.1.6, MarkupSafe 3.0.4, PyYAML 6.0.4, aiohappyeyeballs 2.7.1, aiohttp 3.14.5, aiosignal 1.4.0, annotated-doc 0.0.7, annotated-types 0.8.0, anyio 4.16.0, attrs 26.1.0, boto3 1.44.15, botocore 1.44.15, certifi 2026.11.20, cffi 2.1.1, charset-normalizer 3.5.3, click 8.5.1, cryptography 51.0.1, fastapi 0.165.0, fastuuid 0.14.0, filelock 4.3.2, frozenlist 1.8.0, fsspec 2026.9.0, h11 0.16.0, h2 4.4.1, hf-xet 1.8.0, hpack 4.2.0, httpcore 1.0.9, httpcore2 2.17.0, httpx 0.29.0, httpx2 2.17.0, huggingface_hub 2.5.0, hyperframe 6.1.0, idna 3.20, importlib_metadata 8.9.0, jiter 0.19.0, jmespath 1.1.0, jsonschema 4.26.0, jsonschema-specifications 2025.9.1, litellm 1.111.1, multidict 7.2.1, openai 3.61.0, opentelemetry-api 1.45.2, packaging 26.4, propcache 0.5.4, pycparser 3.12, pydantic 2.14.4, pydantic-settings 2.16.3, pydantic_core 2.50.5, python-dateutil 2.9.0.post0, python-dotenv 1.2.4, referencing 0.37.0, regex 2026.11.30, requests 2.34.2, rpds-py 2026.9.1, s3transfer 0.19.3, six 1.17.0, sniffio 1.3.1, starlette 1.10.0, tiktoken 0.14.0, tokenizers 0.23.3, tqdm 4.70.1, truststore 0.10.5, typing-inspection 0.4.5, typing_extensions 4.16.0, urllib3 2.8.0, uvicorn 0.55.0, yarl 1.25.1, zerocost-gateway 0.1.0, zipp 4.1.2.

All 68 third-party versions match [`uv.lock`](../../uv.lock): a script compared each one, with no mismatch.

**Other images used** (test-only; never shipped):

| Image | ID | Purpose |
| --- | --- | --- |
| `zcgw-h04-client:rehearsal` | `sha256:6dd0b9b5d6fd3d6381d901b63690da2eedb0875ac064f0058c3248233c23d8e4` | Trusted client: OpenAI SDK, LangChain, LangGraph; uid 10002 |
| `zcgw-h04-synthetic:<run>` | `sha256:a808cb0e042d5ceb1130c2be0cbea2cb55c5ec61b7e3fba585e504a815e4c155` (final run; removed by the cleanup trap) | The production image plus `synthetic_server.py`, the agent harness and the candidate YAML in `/opt/rehearsal` |

## 3. Docker security evidence

Every gateway container in the rehearsal ran with: `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--memory 768m`, `--pids-limit 256`, `--cpus 2`, `--network none`, a ledger **volume** at `/app/data`, and the synthetic registry **directory** mounted read-only at `/app/config`. No setting was relaxed to make a check pass.

**From `docker inspect`** (OBSERVED; the evidence file records settings only, no environment values):

| Property | Value |
| --- | --- |
| User | `gateway` |
| Privileged | false |
| Read-only root filesystem | true |
| Capabilities | `CapDrop: [ALL]`, `CapAdd: null` |
| Security options | `no-new-privileges` |
| Network | `none` |
| Published ports | none (`PortBindings` empty; `docker port` empty) |
| Memory / PIDs / CPUs | 805306368 bytes / 256 / 2 × 10⁹ nano-CPUs |
| Tmpfs | `/tmp` only |
| Devices | none |
| Mounts | `/app/config` (bind, read-only, a synthetic temporary directory), `/app/data` (named volume, read-write). No Docker socket, no home directory, no repository mount |

**From inside the running gateway** (OBSERVED):

| Check | Result |
| --- | --- |
| `id` | `uid=10001(gateway) gid=999(gateway) groups=999(gateway)` |
| `/proc/1/status` | `CapInh`, `CapPrm`, `CapEff`, `CapBnd` and `CapAmb` all `0000000000000000`; `NoNewPrivs: 1`; `Seccomp: 2` (Docker default filter) |
| Root filesystem | write refused (read-only) |
| `/tmp` | writable (tmpfs) |
| `/app/data` | writable (the ledger volume, ext4 inside the Docker Desktop VM) |
| `/app/config` | read-only |
| `/var/run/docker.sock` | absent |
| Read-write mounts | `/app/data`, `/tmp` and Docker's standard `/dev`, `/dev/shm`, `/dev/mqueue`, `/dev/pts`, `/proc` masks; nothing else |

`scripts/validate_docker.sh` also checked, on the same image: health 200, version 200, authentication denial 401, egress blocked, licence and notices shipped, `pip` absent, data directory 0700.

## 4. Shared-namespace results

**Setup (production image, no instrumentation):**
- The gateway runs `python -m zerocost_gateway.local_server` with `--network none`.
- The trusted client runs with `--network container:<gateway>`. It shares only the gateway's network namespace: not its filesystem, mounts, process namespace or environment.

**Results** (OBSERVED, `client_production.txt`, all PASS):

| Check | Result |
| --- | --- |
| The gateway binds the intended loopback address | `/proc/net/tcp` lists one listener, `127.0.0.1:8000`; no IPv6 listener |
| The trusted client reaches it through loopback | `/health` 200 |
| Owner-attested loopback trust still applies | `/v1/models` with the key lists the owner-attested aliases (`agent-gemini`, `agent-groq`, `agent-openrouter`, `agent-task`, `text-task`) |
| A forwarded-for header removes loopback trust | `X-Forwarded-For: 127.0.0.1` → 200 with an **empty** model list |
| Missing key | 401 |
| Invalid key | 401 |
| Wrong scheme (`Basic <valid key>`) | 401 |
| Completion with an invalid key | 401, before any reservation |
| Output cap | `max_tokens` 4096 → 403 `zero_cost_policy` before dispatch; the ledger had 0 reservations after this phase |
| Client environment | no `ZC_*` or `ZEROCOST_*` variable |
| Client mounts | no `/app/data` and no `/app/config` |
| Gateway process environment | not readable from the client: the client sees only its own PID namespace (1 visible process) |

**Unauthorized containers** (OBSERVED, `unauthorized.txt`):
- A container on `--network none`, or on the default `bridge`, that connects to `127.0.0.1:8000` reaches its **own** loopback: connection refused.
- **Published-port copy.** A second gateway container was started with `-p 127.0.0.1:18000:8000` on the same ledger volume. It ran only after the first container stopped, so two ledgers were never active at once. From the host, `127.0.0.1:18000` gets no answer, because the gateway listens only on its own loopback. The container stayed healthy on its own loopback.
- Not exercised: a connection from another container to the gateway's **bridge** IP address. In this rehearsal the gateway had no bridge address (`--network none`). For H05, where the gateway needs egress, the listener table above (only `127.0.0.1`) implies that the connection is refused. H05 stage 0 checks it once, without inference (section 11).

**Network namespace membership is itself a trust decision.** A container that joins the gateway's namespace:
- connects **from** `127.0.0.1`, so the gateway treats it as local and owner-attested;
- still needs the gateway key (every refusal above was observed from inside the namespace);
- with that key, can spend every enabled quota, within the gateway's limits.

Therefore:
- Only containers the owner would trust with the gateway key may join the namespace.
- Never attach a generic HTTP proxy, port forwarder, tunnel, browser or untrusted agent sandbox to it: that would turn a remote caller into a "loopback" caller and bypass the loopback authorization boundary.
- In H04 nothing else joined the namespace, and the rehearsal exposed no proxy.

## 5. Agent client results

**Production-image checks vs instrumented checks:**

| | Production image (`zcgw-h04:rehearsal`) | Instrumented image (test-only) |
| --- | --- | --- |
| Gateway code | Unchanged, `python -m zerocost_gateway.local_server` | The same installed package, started by `synthetic_server.py` |
| Provider transport | Real; unreachable (`--network none`) | `httpx.MockTransport` serving scripted Groq, Gemini and OpenRouter responses |
| Used for | Section 4: binding, authentication, trust, policy, isolation | Agent loops, quota, continuation, pinning, restart |

**What `synthetic_server.py` changes, and nothing else:**
- **Transport:** the provider factory passes a `MockTransport` to the real `LiteLLMProvider` (Groq) and `HTTPProvider` (Gemini, OpenRouter).
- **Synthetic registry overlay:** it merges the H05 candidates, raises the per-minute and daily caps to 500 and 5,000,000, sets `agent-openrouter-requests-day` to 3 (for the exhaustion test), and sets the Groq external model ID to `groq/openai/gpt-oss-20b` (see F3).
- **Unchanged real paths:** authentication, loopback trust, the zero-cost policy, routing, reservation, the outbound guard, reconciliation, Gemini continuation, pinning and recovery all run unchanged.
- **Credential check:** every upstream request logs whether the presented credential matches the synthetic sentinel (a hash comparison; the value is never logged). External provider traffic is impossible: the container has no network.

**Results** (OBSERVED, `client_instrumented.txt`; all PASS; clients run as uid 10002 in the client container):

| Scenario | Client | Result |
| --- | --- | --- |
| Direct HTTP completion | `urllib` | 200 |
| Short tool-call loop | OpenAI SDK, `agent-groq` | 3 requests, final answer |
| Bounded 20-turn loop | OpenAI SDK, `agent-groq` | 20 requests, final answer |
| Multiple tool calls in one turn | OpenAI SDK, `parallel_tool_calls=True` | 2 tool calls returned and answered |
| Nested structured answer (local `$defs`, nullable `anyOf`, `strict: true`) | OpenAI SDK | Valid object (`site`, `records`, `note`) |
| Structured final answer after tool history | OpenAI SDK, `agent-groq` | Valid object |
| Gemini native continuation, 5 turns | OpenAI SDK, `agent-gemini` | Final answer; thought signatures restored by the gateway |
| Tampered Gemini history | OpenAI SDK | 400 `continuation_unavailable`, before dispatch |
| Physical target pinning | OpenAI SDK | `agent-task` resolved to `agent-groq`; a virtual alias with tool history → `unsupported_capability` |
| Explicit quota exhaustion | OpenAI SDK, `agent-openrouter` (3 requests per day) | 4th request → 429 `local_quota_exhausted`; the 3 earlier findings were kept by the client |
| LangChain loop, then `with_structured_output(..., strict=True)` | LangChain, `agent-groq` | Valid object (`sites`, `summary`) |
| LangGraph tool loop | LangGraph, `agent-gemini` | 6 messages, final answer |

**Upstream log:** 47 requests (Groq 35, Gemini 9, OpenRouter 3), each with `credential_ok: true`. No request reached an upstream it was not routed to.

## 6. Quota persistence

**Ledger location.** A dedicated, labelled synthetic named volume was mounted as the complete directory `/app/data` (`ZEROCOST_QUOTA_DATABASE=/app/data/quotas.sqlite3`, the image default). Never a single file. Only one gateway container used the volume at any time.

**Ownership and permissions** (OBSERVED, `ledger_report.py`, opened read-only):

| Path | Owner | Mode |
| --- | --- | --- |
| `/app/data` | 10001:0 | 0700 |
| `quotas.sqlite3` | 10001:999 | 0644 (inside a 0700 directory) |
| `quotas.sqlite3.init.lock` | 10001:999 | 0644 |
| `.quota-locks/` | 10001:999 | 0700, one zero-byte lock file per dispatched reservation |
| `quotas.sqlite3-wal`, `quotas.sqlite3-shm` | 10001:999 | 0644; present while a connection is open (sidecar probe), removed when the last connection closes |

**Results:**
- `journal_mode` is `wal` at every snapshot.
- `user_version` is 4: auditing is not enabled, so there is no v5 migration.
- `PRAGMA integrity_check` returned `ok` at every snapshot.

**Ledger snapshots** (OBSERVED):

| Snapshot | Reservations | States | Integrity |
| --- | --- | --- | --- |
| After the production phase | 0 | — (every refusal happened before reservation) | ok |
| After the agent clients | 47 | 47 COMMITTED | ok |
| After SIGKILL during an in-flight request | 48 | 47 COMMITTED, 1 DISPATCHED | ok |
| After the replacement container started and served one request | 49 | 48 COMMITTED, 1 UNKNOWN (concurrency slot still held) | ok |

**Interruption and recovery:**
1. A Groq request was sent to an upstream script that never answers.
2. While it was in flight, the gateway container was killed with SIGKILL. The client saw `RemoteDisconnected`.
3. A replacement container started on the same volume. At startup, recovery turned the orphaned DISPATCHED reservation into **UNKNOWN**: its full reservation stays charged and its concurrency slot stays held.
4. A new request through the replacement succeeded and was COMMITTED.

**Per-limit reconciliation** (entries, reserved units, consumed units):

| Limit | After agents | After kill | After restart |
| --- | --- | --- | --- |
| `agent-groq-tokens-day` | 35 / 162,728 / 28,077 | 36 / 162,876 / 28,077 | 37 / 163,035 / 28,130 |
| `agent-groq-requests-minute` | 35 / 35 / 35 | 36 / 36 / 35 | 37 / 37 / 36 |
| `agent-groq-concurrency` | 35 / 35 / 35 | 36 / 36 / 35 | 37 / 37 / 36 |
| `agent-gemini-continuation-guard` | 9 / 9 / 9 | unchanged | unchanged |
| `agent-gemini-tokens-day` | 9 / 27,297 / 4,263 | unchanged | unchanged |
| `agent-openrouter-requests-day` | 3 / 3 / 3 | unchanged | unchanged |
| `agent-openrouter-tokens-day` | 3 / 8,217 / 1,448 | unchanged | unchanged |

**Reading the table:**
- The killed request added exactly one entry with its full reservation (148 tokens). It consumed nothing and stayed charged (UNKNOWN).
- The request after the restart added one entry and 53 consumed tokens.
- Nothing was erased or counted twice: 47 + 1 + 1 = 49 reservations; 35 + 9 + 3 = 47 upstream requests before the kill.

**Notes:**
- The UNKNOWN slot remains held until the owner reviews it and releases it with `python -m zerocost_gateway.quotas.admin release-slot` (M08.3). That is the intended conservative behaviour. H04 did not release it.
- `.quota-locks/` holds one file per dispatched reservation (49 after 49 reservations) and is never pruned. The files are empty. Growth is one inode per request: negligible for H05, but worth knowing. Not a defect claim.

## 7. Gemini capacity protection

**Method.** The H03 guard was tested in-process with synthetic clocks. [`test_gemini_guard_h04.py`](../../tests/integration/test_gemini_guard_h04.py) drives the ledger's wall clock and the continuation store's monotonic clock from one source, so boundaries are exact. All 10 tests PASS.

**Corrections to the H03 guard.** The H03 example placed the guard on the Gemini **account** scope, with a window equal to the TTL (1800 s). Two corrections are now in [`config/agent.example.yaml`](../../config/agent.example.yaml) and [AGENT_GUIDE section 5](AGENT_GUIDE.md):
- **Scope:** a new `provider`-type scope, `agent-gemini-guard-scope`, covering `gemini`. Every Gemini target must list it.
- **Window:** 1860 s, the TTL plus the routing deadline. Capacity stays 240.

**Findings:**

| Question | Finding |
| --- | --- |
| Is the quota window rolling? | **Yes.** Usage counts at `max(created, ended)`. RESERVED and DISPATCHED count in every window; RELEASED and EXPIRED do not. Test: capacity 3, window = TTL = 600 s. Refused at t = 599 and at exactly t = 600 (the entries had already expired: conservative). Allowed at t = 601 |
| Maximum entries created by one request | **One**, even when the answer holds two tool calls (test) |
| Coverage of every Gemini target | Only if every Gemini target lists the guard's scope. An `account` scope covers that account's targets only |
| Coverage across credentials and aliases | **Not with per-account guards.** The store is one per gateway process, shared by every Gemini target, account, credential and alias. Test: two Gemini accounts, each with its own guard of 3 → 6 entries in the store. A shared `provider` scope bounds it to 3 |
| Concurrent reservations | Each request reserves a continuation slot **before** its quota reservation, and releases it in `finally`. Requests that have not yet reserved quota can hold slots. The 16-entry margin (256 − 240) absorbs at most 16 of them. More than 16 simultaneous Gemini requests can exhaust the store transiently. They are refused before dispatch, not charged |
| Failed and UNKNOWN requests | They count against the guard (timeout, malformed JSON, HTTP 500) and store nothing: conservative (test) |
| Interaction with expiry | The ledger finalizes a request (wall clock) just before its entry is written (monotonic clock). With window = TTL, an entry can outlive its guard count by up to the routing deadline. Hence window = TTL + deadline |
| Behaviour after configuration changes | Changing a used guard is refused at startup (`active_limit_modified`, test). **Nothing cross-checks the guard against `ZEROCOST_GEMINI_CONTINUATION_*`**: changing the TTL or the capacity silently invalidates the sizing |
| After a restart | The store is empty while the ledger still counts: conservative (test) |
| Wall-clock jumps | **Not covered.** A forward wall-clock jump, for example after a laptop sleep with the Docker Desktop VM clock resynchronized, releases the guard while entries are still alive. The store then fills and refuses turns with `continuation_unavailable` (test). A backward step makes the ledger refuse with 503 `quota_persistence` (M08.4) |

**Conclusion.** The guard keeps the store from saturating **only while all of these hold**:
- every Gemini target lists the provider-scope guard;
- window ≥ TTL + deadline and capacity ≤ `max_entries` − 16;
- at most 16 Gemini requests are in flight before reservation;
- the wall clock does not jump forward;
- the continuation settings are not changed without re-deriving the guard.

Outside those conditions it only reduces the probability of saturation. Saturation itself is safe: refusals happen before dispatch or are `continuation_unavailable`, with no cost and no fallback. However, an active task loses its continuation. No eviction mechanism was added. For H05: restart the gateway after any host sleep.

## 8. Credential isolation

**Method:**
- Synthetic sentinel credentials `h04sentinel-<random>` were generated for the gateway key and for each of the three providers.
- They were passed with `-e NAME` only, from the script's environment, never on a command line and never as build arguments.

**Results** (OBSERVED, `credential_isolation.txt`; every count is 0):

| Location | Result |
| --- | --- |
| Image layers (`docker save`, every layer of the production, instrumented and client images) | 0 matches |
| Build arguments and build history (`docker history --no-trunc`, all three images) | 0 matches |
| Application logs (all four gateway containers) | 0 matches |
| Client container environment | no `ZC_*` or `ZEROCOST_*` variable |
| Client-readable mounts | none: the client has no ledger or registry mount |
| Rehearsal outputs and test reports | 0 files |
| Git-tracked files (`git grep`) | 0 files |
| Upstream requests | the matching sentinel was presented for every request (`credential_ok: true`, 47/47) |

**Not covered.** `docker inspect` of the **gateway** shows its environment values to anyone who can use the Docker daemon. Docker access is root-equivalent on the host, so this is accepted, not hidden. The rehearsal's evidence file records settings only, never `Config.Env` values.

**Injecting real credentials in H05 (owner-operated):**
1. Type each value at a hidden prompt in the owner's own shell, never on a command line or in shell history:
   ```sh
   read -rs ZC_GROQ_KEY && export ZC_GROQ_KEY
   ```
   Do the same for the gateway key and each provider key.
2. Pass them by **name** only: `docker run -e ZC_GROQ_KEY -e ZC_GEMINI_KEY -e ZC_OPENROUTER_KEY -e ZEROCOST_GATEWAY_API_KEY ...`.
3. **Alternative:** `--env-file` pointing to a mode-0600 file outside the repository and outside every build context, deleted after the run.
4. **Never:**
   - `--build-arg`, `ENV` in a Dockerfile, `compose.yaml` values, or a mounted directory the client can read;
   - a value on the command line.
5. **The client container receives only the gateway key**, never provider keys. Provider keys stay in the gateway container.
6. After the canary, run `unset` on the variables and stop the gateway. Rotate any key whose value may have been displayed.

## 9. Vulnerability assessment

**Scope.** The exact rehearsal image, `sha256:80c9e126…617472b`, on 2026-12-07.

**Tools:**
- Trivy 0.77.0 (pinned by digest), offline, on a `docker save` archive. Database `UpdatedAt` 2026-12-07T07:04:39Z, downloaded 12:04:28Z.
- pip-audit 2.10.1 on the 68 locked runtime packages (the project itself excluded), against OSV and against PyPI.

**Totals:**

| Source | Result |
| --- | --- |
| Debian 13.8 packages (Trivy) | 0 CRITICAL, 47 HIGH, 64 MEDIUM, 72 LOW, 12 UNKNOWN |
| Python packages (Trivy, 69 scanned) | 0 findings |
| pip-audit, OSV | No known vulnerabilities found |
| pip-audit, PyPI | No known vulnerabilities found |

**HIGH (47 rows, 11 distinct advisories, unchanged from M09.1):**
- CVE-2025-69720 (ncurses);
- CVE-2026-119373, CVE-2026-119374, CVE-2026-119379 (sqlite);
- CVE-2026-16742 (systemd libraries);
- CVE-2026-54369 (libacl);
- CVE-2026-76642, CVE-2026-78408, CVE-2026-78409, CVE-2026-78410 (util-linux);
- CVE-2026-9538 (perl).

**HIGH assessment.** None has a fixed Debian version. M09.1 assessed each one as not reachable through the gateway, and that assessment still applies:
- The gateway runs no shell, terminal UI, `perl`, `util-linux` tool or systemd component.
- It uses SQLite only on its own trusted ledger files, never on attacker-supplied databases.
- The container has no capabilities, no new privileges and a read-only root filesystem, which bounds the SUID binaries Debian ships.

**New since M09.1** (both OpenSSL; Debian status `fix_deferred`; neither is blocking):
- **CVE-2026-95690** (MEDIUM). Memory exhaustion from DTLS handshake fragments. **Not applicable:** the gateway uses TLS over TCP through httpx and never uses DTLS.
- **CVE-2026-121481** (LOW). Integer overflow in `EVP_EncodeBlock` at INT_MAX input sizes. OpenSSL states there is no attacker-reachable path. The gateway's request bodies are capped at 64 KiB.

MEDIUM moved from 62 to 64 because of these two.

**No newly identified blocking advisory.** Track the HIGH list for Debian fixes and rebuild when one appears. Re-run this scan on the exact H05 image on the day of H05 (section 11, step A2).

## 10. Proposed owner ledger migration procedure (NOT EXECUTED; for separate approval)

### 10.1 Evidence for the choice (OBSERVED with synthetic data only)

A probe compared a host-directory bind mount with a named volume on this Docker Desktop: 20.10.22, linuxkit 5.15.49, VirtioFS file sharing. It used a fresh synthetic directory and a WAL database.

| Property | Bind mount of a host directory (mode 0700) | Named volume |
| --- | --- | --- |
| Directory owner seen in the container | uid 0, mode 0700, yet uid 10001 **could** write: Docker Desktop maps ownership | uid 10001 |
| WAL, `-wal` and `-shm` creation; `integrity_check` | ok | ok |
| `lockf` exclusion between two containers | yes: the second container gets `EAGAIN` | yes |
| Owner of the files as seen from macOS | the host user (uid 501), not 10001 | not visible from macOS (inside the VM disk) |
| Locking between a macOS process and a container; `-shm` memory mapping across VirtioFS | **NOT VERIFIED** | not applicable: the host cannot open it |

**Recommendation: a dedicated named volume.**
- The volume has real uid 10001 ownership, local ext4 locking and memory-mapping semantics, and no path through which a macOS process can open the live ledger.
- A bind mount worked between containers. However, its ownership is a Docker Desktop mapping, and SQLite's WAL safety across VirtioFS between the host and the VM is unverified. A host tool (Finder, Spotlight, Time Machine, a host Python) touching a live WAL database across that boundary is the main risk.
- **A bind mount is acceptable only if no host process ever opens the ledger while a container uses it.** The owner must decide; this report does not verify that.

**Docker Desktop and macOS specifics:**
- **Volume location.** A named volume lives inside Docker Desktop's VM disk:
  - **"Reset to factory defaults"**, uninstalling Docker Desktop, `docker volume prune`, `docker volume rm` and `docker compose down -v` destroy it;
  - keep the backups (step 3) until a newer verified backup exists;
  - back up later only through a helper container (section 10.3).
- **UID/GID.** macOS uid 501 does not exist in the image. The helper container runs as `--user 10001:999`, so every file it writes into the volume is owned by the gateway user. Nothing ever runs `chown` as root inside the volume.
- **Clock.** The ledger refuses to operate while the wall clock is behind its last committed time (M08.4). The Docker Desktop VM clock follows the host. After a host sleep, restart the gateway (section 7).

### 10.2 Variables (set by the owner; placeholders here)

```sh
OWNER_LEDGER="/absolute/path/to/quotas.sqlite3"   # the current authoritative ledger file
BACKUP_DIR="/absolute/owner-only/backup/dir"      # mode 0700, outside the repository
IMAGE="sha256:<exact H05 image ID from step A2>"   # the validated image, by ID
VOL="zcgw-owner-ledger"                           # the one authoritative volume
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
```

**Step 0 — identify the authoritative ledger.** It is in exactly one place:
- **A host file:** `ZEROCOST_QUOTA_DATABASE` in the owner's trusted environment points to it.
- **A Compose volume:** the [`compose.yaml`](../../compose.yaml) volume `<project>_quota-data`, if the gateway was run with Compose.

**If the authoritative ledger is already a Compose volume, do not copy it.**
- Use that volume as `$VOL`.
- Run steps 1–5 and 7–10 with the helper commands below, skipping the transfer of step 6.

**Never create a fresh ledger** to replace an existing one: that resets every open window.

### 10.3 Procedure

**1. Stop every process using the source ledger.**
```sh
docker ps --format '{{.ID}} {{.Image}} {{.Names}}'          # stop every gateway container
docker compose stop                                        # if Compose was used; never "down -v"
pgrep -fl zerocost_gateway || echo "no host gateway process"  # stop any host gateway, doctor or CLI
```

**2. Verify exclusive operational ownership.** Each command must print nothing:
```sh
lsof -- "$OWNER_LEDGER" "$OWNER_LEDGER-wal" "$OWNER_LEDGER-shm" 2>/dev/null
docker ps -q
```
Also confirm that no other machine, user account or synced folder (iCloud Drive, Dropbox) uses this path. If unsure, stop.

**3. Create a consistent SQLite backup.** Use the procedure in [OPERATIONS section 3](../OPERATIONS.md#3-consistent-backups):
- run its Python block with `"$OWNER_LEDGER" "$BACKUP_DIR/quotas-$STAMP.backup"`;
- it uses the SQLite backup API, includes committed WAL content, writes a new 0600 file and refuses to overwrite.

If the ledger is in a volume, run the same block in a helper container:
- add `-v "$VOL":/app/data -v "$BACKUP_DIR":/backup --user 10001:999 --network none --read-only --cap-drop ALL --security-opt no-new-privileges`;
- mount the volume read-write even for reading: SQLite must be able to create the `-shm` file to open a WAL database. The `?mode=ro` connection still prevents writes to the database;
- give it the paths `/app/data/quotas.sqlite3 /backup/quotas-$STAMP.backup`.

Never copy only the main file of a WAL database.

**4. Verify the backup's integrity, and fingerprint it.**
```sh
python3 - "$BACKUP_DIR/quotas-$STAMP.backup" <<'PY'
import sqlite3, sys
from pathlib import Path
c = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
print("integrity_check:", c.execute("PRAGMA integrity_check").fetchone()[0])
PY
shasum -a 256 "$BACKUP_DIR/quotas-$STAMP.backup" > "$BACKUP_DIR/quotas-$STAMP.backup.sha256"
```
Expect `integrity_check: ok`. Otherwise stop: keep the source untouched and do not migrate.

**5. Inventory the schema version and the accounting.** The script is read-only and prints counts and sums only: no ids, prompts or keys. Save it as `$BACKUP_DIR/inventory.py`:
```python
import json, sqlite3, sys
from pathlib import Path

c = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True)
tables = [
    r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
]
out = {
    "user_version": c.execute("PRAGMA user_version").fetchone()[0],
    "integrity": c.execute("PRAGMA integrity_check").fetchone()[0],
    "rows": {t: c.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in tables},
}
if "reservations" in tables:
    out["states"] = dict(c.execute("SELECT state, COUNT(*) FROM reservations GROUP BY state"))
    out["inflight_unknown"] = c.execute(
        "SELECT COUNT(*) FROM reservations WHERE state='UNKNOWN' AND inflight=1"
    ).fetchone()[0]
if "entries" in tables:
    out["limits"] = {
        r[0]: {"entries": r[1], "reserved": r[2], "consumed": r[3]}
        for r in c.execute(
            "SELECT limit_id, COUNT(*), SUM(reserved), SUM(consumed) FROM entries GROUP BY limit_id"
        )
    }
print(json.dumps(out, sort_keys=True, indent=1))
```
Run it on the backup:
```sh
python3 "$BACKUP_DIR/inventory.py" "$BACKUP_DIR/quotas-$STAMP.backup" > "$BACKUP_DIR/inventory-backup.json"
```
Record:
- `user_version`: 4, or 5 if auditing was ever enabled;
- the count per state, in particular UNKNOWN (and those still holding a slot) and DISPATCHED. Do **not** release or discard them;
- per limit: entries, reserved and consumed sums;
- every table's row count.

This is the same query set as the H04 `ledger_report.py`, which ran on the synthetic ledgers. The doctor (`python -m zerocost_gateway.doctor`, read-only, owner-operated) can add a second view.

**6. Transfer with a SQLite-safe procedure into the volume.** Run this as the gateway user, with no network:
```sh
docker volume create --label org.zerocost.ledger=authoritative "$VOL"
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 10001:999 -v "$VOL":/app/data -v "$BACKUP_DIR":/backup:ro \
  --entrypoint python "$IMAGE" - "/backup/quotas-$STAMP.backup" /app/data/quotas.sqlite3 <<'PY'
import os, sqlite3, sys
src, dst = sys.argv[1], sys.argv[2]
os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))  # never overwrite
with sqlite3.connect(f"file:{src}?mode=ro", uri=True) as s, sqlite3.connect(dst) as d:
    s.backup(d)
    assert d.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
print("copied")
PY
```

Notes:
- The new volume's mount point is created by the image as `/app/data`, owned by 10001, mode 0700 (OBSERVED in H04).
- The gateway switches the copy to WAL at its first start; `repository.py` does this when it opens the ledger.
- Lock files are not copied (OPERATIONS section 3): the gateway recreates them.

If the ledger is at **v5**, transfer the audit database the same way, into the same volume, under its configured file name. Then set `ZEROCOST_AUDIT_DATABASE` accordingly.

**7. Verify reservation states and totals.** Run the inventory inside the volume. The connection is `mode=ro`; the mount is read-write for the WAL `-shm` file, as in step 3:
```sh
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 10001:999 -v "$VOL":/app/data --entrypoint python "$IMAGE" - /app/data/quotas.sqlite3 \
  < "$BACKUP_DIR/inventory.py" > "$BACKUP_DIR/inventory-volume.json"
diff "$BACKUP_DIR/inventory-backup.json" "$BACKUP_DIR/inventory-volume.json" && echo "identical"
```
Proceed only if the output is `identical`.

**8. Verify the audit state, where applicable.**
- **v4:** auditing was never enabled. Do not enable it now; enabling it migrates the ledger to v5.
- **v5:** after the first gateway start on the volume, run `python -m zerocost_gateway.audit.admin status` in a helper container with the same mounts. Coverage must continue, with no pending-event loss.

**9. Establish exactly one authoritative ledger.**
- From now on, only `$VOL` is authoritative. Every gateway uses `-v "$VOL":/app/data` and no other ledger path.
- Record in the owner's private log:
  - the volume name;
  - the backup's file name and sha256;
  - the time;
  - the inventory.
- The first gateway start on the volume runs recovery. A DISPATCHED reservation becomes UNKNOWN, and stays so.

**10. Prevent accidental use of the old copy.** Rename the files individually; do not rename the directory, which may be the repository's `data/` directory:
```sh
for f in "$OWNER_LEDGER" "$OWNER_LEDGER-wal" "$OWNER_LEDGER-shm"; do
  [ -e "$f" ] && mv -n -- "$f" "$f.migrated-$STAMP-DO-NOT-USE" && chmod a-w "$f.migrated-$STAMP-DO-NOT-USE"
done
ls -la "$(dirname "$OWNER_LEDGER")"
```
- The `-wal` and `-shm` files normally no longer exist after a clean stop. Leave the lock files (`*.init.lock`, `.quota-locks/`) in place: they are not data.
- Remove or comment out any `ZEROCOST_QUOTA_DATABASE` line that points to the old path in the owner's trusted environment.
- A gateway started on the host would now create a **new, empty** ledger at that path. Never start the gateway, doctor or quota CLIs on the host against that path again while the volume is authoritative.
- If the source was a Compose volume, use it directly as `$VOL` (step 0) rather than keeping two.

### 10.4 Synthetic rehearsal of the transfer (OBSERVED; no owner file)

Steps 5–7 ran exactly as written above, on synthetic data:
- **Input:** a synthetic ledger (the repository's schema, WAL, `user_version` 4) in a temporary scratch directory, and a temporary labelled volume. `IMAGE` was the rehearsal image.
- **Step 6:** printed `copied`. The volume then held `quotas.sqlite3`, owned by `gateway`, mode 0600, in a 0700 directory.
- **Step 7:** printed `identical`.
- **Re-running step 6** on the same volume was refused with `FileExistsError`, so the step never overwrites an existing ledger.
- **Sidecars:** after the read-only inventory, empty `-wal` and `-shm` files can remain. They are normal, and the gateway opens the ledger as usual.
- **Permissions:** with `BACKUP_DIR` at 0700 and the backup at 0600, both owned by the macOS user, the helper running as uid 10001 could still **read** the backup. Docker Desktop maps bind-mount ownership, so host mode bits do not separate container users. Therefore never mount `BACKUP_DIR`, or any directory holding a ledger copy, into a client or any other container.

The volume and the directory were removed afterwards.

**Rules:**
- **Never restore an older backup after new provider consumption.** That forgets every reservation made since the backup. If a restore is ever unavoidable, wait until every window holding post-backup usage has passed, or reconcile against the providers' own usage pages first (OPERATIONS section 3).
- Do not reset quotas, delete the ledger, sidecars or lock directory, or release UNKNOWN slots as part of the migration. Release a slot only after reviewing it with `quotas.admin preview`.
- Back up the volume later only with the step 3 helper, while the gateway is stopped.

## 11. Exact H05 preparation commands

Each lettered step needs its **own** owner authorization. A step starts only after the previous one passed. H04 ran none of them.

**A0 — Review H04** (owner). Approve or reject this report. An H04 commit, if wanted, is a separate authorization, with the same staged checks as H03.

**A1 — Renew evidence** (owner, on the day of each live stage; no request is sent):
- Official provider documentation:
  - the exact model IDs are available;
  - the free tier, rate limits and capabilities (tools, parallel tools, structured outputs and `strict`, Gemini thought signatures);
  - pricing and billing.
- In each provider console:
  - remaining quota;
  - no payment method or credits that would turn usage paid (`account_plan`, `payment_method`, OpenRouter `byok_disabled`);
  - the OpenRouter upstream endpoint.
- Update `verified_at`, `expires_at` (≤ 24 h later) and `pricing_verified_at` in the private registry.
- **Offline LiteLLM check (new, F3).** Run it in the exact image:
  ```sh
  docker run --rm --network none -e LITELLM_LOCAL_MODEL_COST_MAP=True --entrypoint python "$IMAGE" -c \
    'import litellm; print(litellm.supports_response_schema(model="groq/<exact model id>"))'
  ```
  `LITELLM_LOCAL_MODEL_COST_MAP=True` selects the model map bundled with the installed LiteLLM. The gateway sets the same variable before importing LiteLLM ([`litellm_adapter.py`](../../src/zerocost_gateway/providers/litellm_adapter.py)), so it never fetches the remote map. Without the variable, a bare `import litellm` tries to download the remote map: it failed with DNS errors under `--network none`, then fell back to the bundled map.
  It must print `True` before stages 3–4. With `False`, LiteLLM rewrites `json_schema`; the outbound guard denies the rewritten request, which then becomes UNKNOWN (F1). In H04, in the exact image, it printed `True` for `groq/openai/gpt-oss-20b` and `False` for the rehearsal's placeholder `groq/synthetic-h04-model`.

**A2 — Build and verify the exact image:**
```sh
git status --short                        # expected clean, on the authorized commit
sh scripts/validate_docker.sh             # PASS
docker build -t zcgw-h05:canary .
docker image inspect zcgw-h05:canary --format '{{.Id}} {{.Architecture}}'   # becomes $IMAGE
docker run --rm --network none --entrypoint python zcgw-h05:canary -c \
  'import ssl, sqlite3; from zerocost_gateway import local_server as l; print(ssl.OPENSSL_VERSION, sqlite3.sqlite_version, l.runtime_supported())'
# expect: OpenSSL 3.5.10 (or later) ... 3.46.1 True
```
Re-run the Trivy and pip-audit scan of section 9 on that ID. Also re-run the rehearsal: `sh tests/container_rehearsal/run_rehearsal.sh "$(mktemp -d)"` must print `[h04] PASS`.

**A3 — Migrate the ledger** (section 10). One authoritative volume, `$VOL`.

**A4 — Prepare the private registry** (owner; outside the repository):
- Start from [`config/agent.example.yaml`](../../config/agent.example.yaml):
  - enable only the stage-1 target;
  - keep only LIVE capabilities;
  - copy in the provider-scope Gemini guard (section 7) with every Gemini target listing it.
- Put it alone in an owner-only directory `$REG_DIR`.
- Decide every limit before the first request: limits freeze on first use.

**A5 — Start the gateway, without inference, and run stage 0:**
```sh
docker network create zcgw-h05-net    # user-defined bridge for egress; no port is ever published
docker run -d --name zcgw-h05-gw --network zcgw-h05-net \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --memory 768m --pids-limit 256 --cpus 2 \
  -v "$VOL":/app/data -v "$REG_DIR":/app/config:ro \
  -e ZEROCOST_GATEWAY_API_KEY -e ZC_GROQ_KEY -e ZC_GEMINI_KEY -e ZC_OPENROUTER_KEY \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
  "$IMAGE" python -m zerocost_gateway.local_server
```
Stage 0 makes no inference request:
- From the client container (`--network container:zcgw-h05-gw`, gateway key only), run the authentication, trust and isolation checks of `client_checks.py production`. Its alias check expects the rehearsal's three aliases: adapt it to the targets enabled for the stage. Its `max_tokens` 4096 check is refused before dispatch and sends nothing upstream.
- `docker port zcgw-h05-gw` must be empty.
- From a separate container on `zcgw-h05-net`, connecting to the gateway's address on port 8000 must be **refused** (closes the gap in section 4).
- Run the read-only doctor in a helper container: evidence fresh, limits as decided, recovery state reviewed.

**A6 — Stage 1** of [H05_CANARY_PLAN](H05_CANARY_PLAN.md), the smallest stage. Then stop and review:
- reserved vs reported tokens per request;
- the ledger inventory;
- the provider console.

**A7 onwards — one authorization per further stage**, in plan order: short loops before the longer stage 6 loops, and only after reviewing the short-loop results.

**Stop immediately, and report, on any of:**
- unexpected UNKNOWN accounting;
- an invalid upstream response;
- an authorization failure (401/403 from a provider);
- billing uncertainty or a console showing charges;
- an unexpected provider endpoint or model change;
- a continuation error (`continuation_unavailable`);
- an unexplained quota discrepancy between the ledger, the reported usage and the console;
- `Provider request denied` in the logs (F1);
- any of the [H05_CANARY_PLAN](H05_CANARY_PLAN.md) section 4 conditions.

## 12. Remaining blockers and risks

**No blocker for an H05 decision.** The following findings concern production code. None was changed in H04; each needs separate owner authorization.

| Id | Finding | Severity for H05 | Suggested handling |
| --- | --- | --- | --- |
| **F1** | A request refused by the **outbound guard** after reservation (for example a LiteLLM-rewritten body) is accounted **UNKNOWN**. It holds its concurrency slot indefinitely. In a first rehearsal attempt, two such requests saturated a Groq concurrency limit of 2, and further requests got 429. Conservative (no cost, no fallback), but it blocks capacity until the owner releases the slot | Medium: an operational stop, not a cost risk | Before H05: step A1's LiteLLM check. Later: a fix that releases the reservation when the guard denies before any byte is sent, needing its own authorization and security review |
| **F2** | `zerocost_gateway/main.py` builds `app = create_app()` at import time. `local_server` imports it, so the service is built twice at startup: recovery and cleanup run twice, and a registry from the environment is loaded once more. Harmless in the rehearsal (idempotent), but it caused a spurious `active_limit_modified` in the test-only server until the overlay was loaded first | Low | Leave for H05; consider lazy app creation in a later authorized change |
| **F3** | LiteLLM chooses its transformation from its own model map. For a Groq model ID unknown to the map (`supports_response_schema` False), `json_schema` requests are rewritten, then denied (F1) | Medium for stages 3–4 | Step A1 check; skip stages 3–4 when it prints False |
| **G1** | The Gemini guard is probabilistic outside the conditions of section 7: wall-clock jumps, configuration drift, more than 16 simultaneous requests | Low with H05's concurrency of 1 | Restart after host sleep; re-derive on settings change |
| **R1** | Bind-mount ledger semantics between the host and VirtioFS are not verified | Avoided by the volume route | Section 10 |
| **R2** | 11 unfixed Debian HIGH advisories, plus 2 new non-applicable OpenSSL findings | Low (M09.1 assessment) | Re-scan at step A2 |
| **R3** | `docker inspect` exposes the gateway's environment to Docker users | Accepted | Section 8 |
| **R4** | Bridge-IP refusal with the gateway on an egress network is inferred, not exercised | Low | Stage 0 check in step A5 |
| **R5** | `.quota-locks/` grows by one empty file per request | Negligible | Observe only |

**NOT VERIFIED in H04:**
- any live provider behaviour;
- registry pull or push (no registry is used);
- an x86-64 image (only arm64 was built);
- Compose-based startup (the rehearsal uses `docker run`);
- the owner's actual ledger, which was not inspected.

## 13. Full verification results

All checks ran on 2026-12-07 on this working tree, offline, with synthetic data.

| Check | Command | Result |
| --- | --- | --- |
| Docker validation script | `sh scripts/validate_docker.sh` | **PASS**, 15/15 steps |
| Container rehearsal (production and instrumented images) | `sh tests/container_rehearsal/run_rehearsal.sh <scratch dir>` | **PASS**. Exit 0, `[h04] PASS`; every `CHECK` PASS; no labelled resource left behind |
| Runtime security checks | inside the rehearsal (section 3) | PASS |
| Quota persistence, SIGKILL and replacement | inside the rehearsal (section 6) | PASS: integrity ok, nothing erased or duplicated, UNKNOWN conservative |
| Image vulnerability assessment | Trivy 0.77.0 (offline, database of 2026-12-07) and pip-audit 2.10.1 | 0 CRITICAL; 11 known HIGH advisories, unfixed; 2 new non-blocking OpenSSL findings; 0 Python findings (section 9) |
| Migration transfer, steps 5–7, synthetic | section 10.4 | PASS: `copied`, `identical`; a second run refused |
| Full suite, complete locked groups (isolated environment equivalent to `.venv-agents`) | `env -i PATH=/usr/bin:/bin <venv>/bin/pytest -q -p no:cacheprovider` | **1,482 passed** (= 1,472 at H03 + 10 guard tests) |
| Full suite, unmodified `.venv-local` | same with `.venv-local` | 1,473 passed, **9 skipped** (LangGraph not installed, as in H03). These are skips, not passes |
| Linux, locked, non-root (uid 1000; `python:3.12-slim@sha256:5b5f…`, uv 0.9.26, offline cache, `--network none`) | `uv lock --check`, `uv sync --locked --all-groups`, `uv run --locked --all-groups pytest -q` | Lock **PASS** ("Resolved 96 packages"); **1,475 passed, 7 skipped** (`test_protected_storage.py:898`, git unavailable in the image) |
| Agent compatibility tests (H01–H04) | `pytest -q tests/integration/*_h01.py *_h02.py *_h03.py *_h04.py` | **308 passed** (298 + 10) |
| Example smoke tests | `pytest -q tests/integration/test_agent_examples_h03.py` | 26 passed (all-groups environment); 25 passed and 1 skipped in `.venv-local` |
| The six agent examples, run directly | `python examples/agents/<name>.py` for each of the six | exit 0 for all six |
| `tests/container_rehearsal/` is not collected by pytest | `pytest --collect-only tests/container_rehearsal` | no tests collected (they are Docker scripts, run by `run_rehearsal.sh`) |
| Ruff | `ruff check .` and `ruff format --check .` | PASS (205 files, including the Python block of this report) |
| `docker compose config --quiet` | — | PASS |
| `git diff --check` | — | PASS |
| Documentation links (relative links and anchors in the changed and hackathon Markdown files) | link checker | PASS: 10 files, 90 links, 0 broken |
| Privacy scan (added lines and new files: personal name, home paths, e-mail, key patterns) | scratch script, exits 1 on a match | PASS: 0 matches |
| Credential scan, gitleaks (pinned image, redacted, scratch copy of tracked and new files) | — | 1 finding: the known `curl-auth-header` in `docs/milestones/M07_1_VALIDATION_REPORT.md:183`. Nothing new |
| Synthetic sentinel scan | inside the rehearsal (section 8) | PASS: 0 matches in layers, history, logs, outputs and tracked files |

**Skipped or not run:**
- Live inference (forbidden).
- Any command on owner data, including the migration itself (section 10 is a proposal).
- An x86-64 build.
- Hosted CI (nothing was pushed).
- The bridge-IP refusal with an egress network, planned as H05 stage 0 (section 11, step A5).

**Status: VALIDATED** (owner, 2026-12-08, within the documented scope; H04 ended READY_FOR_REVIEW).
- H04 was committed locally at closure, as authorized by the owner. Nothing was pushed, merged, tagged or released.
- `main` and `v0.1.0` are unchanged.
- The owner's ledger, private configuration and credentials were not accessed.
