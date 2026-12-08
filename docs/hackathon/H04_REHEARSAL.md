# H04 offline container rehearsal: plan and exact commands

Prepared in H03. **Not executed.** H04 runs it only after the owner authorizes it.

**What it rehearses:** the runtime from H00 section 6.2, with synthetic data only:
- a gateway container that serves on loopback only;
- a trusted client container that shares the gateway's network namespace;
- no published port and no network access.

**What it never touches:** owner credentials, configuration, ledgers or databases. It sends no completion request, so no inference happens, real or simulated.

## 1. Properties to preserve and how each is checked

| Property | How the rehearsal shows it |
| --- | --- |
| Patched OpenSSL runtime | The image prints Python 3.12.16 and OpenSSL 3.5.10. `local_server` refuses to start on an unpatched runtime. |
| Non-root | `id` shows uid 10001 (`gateway`). |
| Read-only root filesystem | `--read-only`, with `/tmp` on tmpfs. A write to `/app` fails. |
| No capabilities, no new privileges | `--cap-drop ALL` and `--security-opt no-new-privileges`. `/proc/1/status` shows `CapEff: 0000000000000000` and `NoNewPrivs: 1`. |
| Loopback only, owner-attested | `python -m zerocost_gateway.local_server` binds to 127.0.0.1. A client in the shared namespace sees the aliases. The same request with `X-Forwarded-For` sees none. A bridge client is denied (tested in-process: `test_h04_rehearsal_registry_lists_aliases_only_for_genuine_loopback`). |
| Explicitly trusted client | The only client runs in its own hardened container with `--network container:zcgw-h04-gw`. |
| Protected credentials | The rehearsal sets `ZC_H04_*` to dummy strings. For live use, pass `-e NAME` **without a value** from the owner's shell, never on the command line. |
| No exposed port | `--network none` on the gateway, and `docker port` is empty. A bridge copy with a published port does not answer the host. |
| Ledger directory | A named volume is mounted as a **directory** at `/app/data`: owned by 10001, mode 0700. It holds `quotas.sqlite3`, the WAL sidecars `-wal`/`-shm` while connections are open, `quotas.sqlite3.init.lock` and `.quota-locks/`. Mounting a single file would put the sidecars on the read-only root and fail. |

## 2. Commands

Run in a POSIX shell from the repository root, on the reviewed `hackathon-readiness` tree. Every resource is labelled `org.zerocost.h04=rehearsal` and removed in step 2.9.

### 2.1 Validate and build the image

```sh
set -eu
sh scripts/validate_docker.sh                      # expect 15/15 and PASS
docker build --label org.zerocost.h04=rehearsal -t zcgw-h04:rehearsal .
docker run --rm --network none zcgw-h04:rehearsal python -c \
  "import ssl,sys; print(sys.version.split()[0], ssl.OPENSSL_VERSION)"
# expect: 3.12.16 OpenSSL 3.5.10 ...
```

### 2.2 Prepare synthetic inputs (no owner file involved)

```sh
R=$(mktemp -d "${TMPDIR:-/tmp}/zcgw-h04.XXXXXX")
chmod 0755 "$R"
env -i PATH=/usr/bin:/bin .venv-local/bin/python examples/agents/h04_rehearsal_registry.py "$R/registry.yaml"
K="synthetic-h04-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"   # synthetic gateway key
docker volume create --label org.zerocost.h04=rehearsal zcgw-h04-ledger
```

The registry is generated from `config/agent.example.yaml`. It uses fake model IDs and fake evidence that expires after **2 hours**, so run the rest of the rehearsal within that time.

### 2.3 Start the gateway

```sh
docker run -d --name zcgw-h04-gw --label org.zerocost.h04=rehearsal \
  --network none --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  -v zcgw-h04-ledger:/app/data \
  -v "$R:/app/config:ro" \
  -e ZEROCOST_GATEWAY_API_KEY="$K" \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml \
  -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 \
  -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
  -e ZC_H04_GROQ=synthetic-not-a-key -e ZC_H04_GEMINI=synthetic-not-a-key \
  -e ZC_H04_OPENROUTER=synthetic-not-a-key \
  zcgw-h04:rehearsal python -m zerocost_gateway.local_server
wait_gw() {  # bounded: at most 30 attempts
  for i in $(seq 30); do
    docker exec zcgw-h04-gw python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}
wait_gw
docker inspect -f '{{.HostConfig.NetworkMode}} {{.Config.User}}' zcgw-h04-gw   # none gateway
test -z "$(docker port zcgw-h04-gw)"                                                    # no port
docker exec zcgw-h04-gw sh -c 'id; grep -E "CapEff|NoNewPrivs" /proc/1/status; ls -la /app/data'
docker exec zcgw-h04-gw sh -c 'touch /app/x' && exit 1 || echo "read-only root: OK"
```

**Expected:**
- `uid=10001(gateway)`;
- `CapEff: 0000000000000000` and `NoNewPrivs: 1`;
- `/app/data` owned by `gateway`, mode `drwx------`, holding `quotas.sqlite3` and `quotas.sqlite3.init.lock`.

### 2.4 Trusted client in the shared namespace (standard library only)

```sh
docker run --rm --label org.zerocost.h04=rehearsal \
  --network container:zcgw-h04-gw --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges -e K="$K" \
  zcgw-h04:rehearsal python - <<'PY'
import json, os, socket, urllib.error, urllib.request
BASE = "http://127.0.0.1:8000"
def get(path, headers=None):
    req = urllib.request.Request(BASE + path, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
auth = {"Authorization": "Bearer " + os.environ["K"]}
assert get("/health")[0] == 200
status, body = get("/v1/models", auth)
ids = sorted(m["id"] for m in body["data"])
assert status == 200 and {"agent-groq", "agent-gemini", "agent-openrouter"} <= set(ids), ids
assert get("/v1/models", {**auth, "X-Forwarded-For": "127.0.0.1"})[1]["data"] == []
assert get("/v1/models")[0] == 401
try:
    socket.create_connection(("192.0.2.1", 443), timeout=3)
    raise SystemExit("egress was possible")
except OSError:
    pass
print("client checks: PASS", ids)
PY
```

### 2.5 The published-port route is denied

```sh
docker run -d --name zcgw-h04-bridge --label org.zerocost.h04=rehearsal \
  -p 127.0.0.1:18000:8000 --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  -v "$R:/app/config:ro" --tmpfs /app/data:uid=10001,mode=0700 \
  -e ZEROCOST_GATEWAY_API_KEY="$K" -e ZEROCOST_EXECUTION_MODE=live \
  -e ZEROCOST_LIVE_INFERENCE_ENABLED=true -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  -e ZC_H04_GROQ=synthetic-not-a-key -e ZC_H04_GEMINI=synthetic-not-a-key \
  -e ZC_H04_OPENROUTER=synthetic-not-a-key \
  zcgw-h04:rehearsal python -m zerocost_gateway.local_server
sleep 5
curl -sS --max-time 5 http://127.0.0.1:18000/health && exit 1 || echo "host route: denied (OK)"
docker rm -f zcgw-h04-bridge
```

`local_server` listens on the container's own loopback, so the published port never reaches it. This copy uses a tmpfs ledger and never touches the rehearsal volume.

### 2.6 Persistence and restart

```sh
docker restart zcgw-h04-gw && wait_gw
docker exec zcgw-h04-gw ls -la /app/data       # same ledger files, still owned by gateway
```

Then rerun the client of step 2.4 and expect PASS again. The in-memory Gemini continuation store is empty after the restart; that is the documented behaviour.

### 2.7 Trusted SDK client image (for H05 clients; built here, used offline)

The production image deliberately has no client libraries. Build a separate client image from the lockfile; this build needs network access:

```sh
docker build --label org.zerocost.h04=rehearsal -t zcgw-h04-client:rehearsal -f - . <<'DOCKERFILE'
FROM ghcr.io/astral-sh/uv:0.9.26@sha256:9a23023be68b2ed09750ae636228e903a54a05ea56ed03a934d00fe9fbeded4b AS uv
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /client
ENV UV_PYTHON_DOWNLOADS=0
COPY pyproject.toml uv.lock README.md LICENSE NOTICE ./
COPY src/ ./src/
RUN uv sync --locked --no-dev --group examples --no-editable && rm /usr/local/bin/uv
RUN useradd --system --uid 10002 --no-create-home client
USER client
ENV PATH="/client/.venv/bin:$PATH"
DOCKERFILE
```

Run it offline against the rehearsal gateway:

```sh
docker run --rm --label org.zerocost.h04=rehearsal \
  --network container:zcgw-h04-gw --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges -e K="$K" \
  zcgw-h04-client:rehearsal python -c "
import os, openai, langchain_openai, langgraph
c = openai.OpenAI(api_key=os.environ['K'], base_url='http://127.0.0.1:8000/v1', max_retries=0)
print('sdk client: PASS', sorted(m.id for m in c.models.list()))"
```

### 2.8 Record

Record each step as PASS, FAIL or NOT VERIFIED, with:
- the image IDs;
- `docker version`;
- the outputs of the checks.

Never record the synthetic key.

### 2.9 Clean up (only the labelled rehearsal resources)

```sh
docker rm -f zcgw-h04-gw zcgw-h04-bridge 2>/dev/null || true
docker volume rm zcgw-h04-ledger
rm -r "$R"
docker image rm zcgw-h04:rehearsal zcgw-h04-client:rehearsal
```

## 3. Live use afterwards (H05, owner-operated; not part of H04)

**What changes for live use:**
- **Registry:** the private registry replaces the synthetic one. Mount its directory read-only.
- **Credentials:** pass them as `-e ZC_GROQ_KEY` and so on, without values.
- **Network:** the gateway needs egress. Replace `--network none` with a user-defined network that publishes **no** port. The client keeps `--network container:<gateway>`.

**Quota ledger.** The owner's existing quota ledger must keep being used: there is no new database to gain headroom. It needs:
- a **directory** mount;
- uid 10001 write access;
- mode 0700.

**How the existing ledger gets there.** The owner decides this in H04 review, after a backup taken while every gateway is stopped. Either:
- copy a consistent single-file SQLite backup (no `-wal`/`-shm` left behind) into the named volume as uid 10001; or
- bind-mount a host directory owned by uid 10001.

How Docker Desktop on macOS maps bind-mount ownership is **NOT VERIFIED**. H04 should test the named-volume route only.

## 4. Status

| Item | Status |
| --- | --- |
| Commands in section 2 | **OBSERVED (container), H04**: executed in automated form by [`tests/container_rehearsal/run_rehearsal.sh`](../../tests/container_rehearsal/run_rehearsal.sh), with added resource bounds and an instrumented test-only image; see the [H04 report](H04_VALIDATION_REPORT.md) |
| Loopback, `X-Forwarded-For` and bridge-address denial with the rehearsal registry | OFFLINE (in-process test) |
| Ledger files and WAL mode at startup with the rehearsal registry | OFFLINE (in-process test) |
| Mount-point creation under `--read-only` for `/app/config` | OBSERVED (container), H04: works; `/app/config` is read-only inside the container |
| Client image build (needs network) | OBSERVED, H04: built with [`Dockerfile.client`](../../tests/container_rehearsal/Dockerfile.client) |
| Bind mount vs named volume on Docker Desktop | OBSERVED, H04: both work between containers; the named volume is recommended ([H04 report, section 10](H04_VALIDATION_REPORT.md#10-proposed-owner-ledger-migration-procedure-not-executed-for-separate-approval)) |
