#!/bin/sh
# H04 offline container rehearsal. TEST-ONLY; synthetic data only.
#
#   sh tests/container_rehearsal/run_rehearsal.sh OUTPUT_DIR
#
# Needs: the production image (IMAGE, default zcgw-h04:rehearsal, built from this tree and
# validated by scripts/validate_docker.sh), the trusted client image (CLIENT_IMAGE, default
# zcgw-h04-client:rehearsal, built from Dockerfile.client) and .venv-local for the registry
# generator. Every gateway container runs with --network none, a read-only root, no
# capabilities, no-new-privileges, resource limits and no published port, except the one
# deliberately published copy of phase 1d, which proves the host route is denied and
# sends no request upstream. Secrets are synthetic sentinels passed with "-e NAME" (never on
# the command line) and are never written to OUTPUT_DIR. Every container, volume and image
# it creates carries a run-specific label and is removed at the end, also on failure.
# It never reads or mounts owner configuration, credentials, ledgers or databases.
set -eu

cd "$(dirname "$0")/../.."
OUT="${1:?usage: run_rehearsal.sh OUTPUT_DIR}"
IMAGE="${IMAGE:-zcgw-h04:rehearsal}"
CLIENT="${CLIENT_IMAGE:-zcgw-h04-client:rehearsal}"
PY="${PY:-.venv-local/bin/python}"
RUN="zcgw-h04-$(date +%Y%m%d%H%M%S)-$$"
LABEL="org.zerocost.h04=$RUN"
GW="$RUN-gw"
VOL="$RUN-ledger"
SYN="zcgw-h04-synthetic:$RUN"
rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }

log() { printf '%s\n' "[h04] $*" | tee -a "$OUT/rehearsal.log"; }
fail() {
    log "FAIL: $*"
    exit 1
}

mkdir -p "$OUT"
[ -z "$(ls -A "$OUT")" ] || {
    echo "OUTPUT_DIR must be empty"
    exit 1
}
R=$(mktemp -d "${TMPDIR:-/tmp}/zcgw-h04.XXXXXX")
SYN_BUILT=0
VOL_CREATED=0

cleanup() {
    status=$?
    trap - EXIT INT TERM HUP
    for id in $(docker ps -aq --filter "label=$LABEL"); do
        docker rm -f "$id" >/dev/null 2>&1 || true
    done
    [ "$VOL_CREATED" -eq 0 ] || docker volume rm "$VOL" >/dev/null 2>&1 || log "warning: $VOL kept"
    if [ "$SYN_BUILT" -eq 1 ] && [ "${KEEP_IMAGES:-0}" != "1" ]; then
        docker image rm "$SYN" >/dev/null 2>&1 || true
    fi
    rm -rf "$R"
    if [ "$status" -eq 0 ]; then log "PASS"; else log "FAILED (exit $status); resources removed"; fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

command -v docker >/dev/null 2>&1 || fail "docker CLI not found"
docker info >/dev/null 2>&1 || fail "Docker daemon unavailable"
docker image inspect "$IMAGE" >/dev/null || fail "missing image $IMAGE"
docker image inspect "$CLIENT" >/dev/null || fail "missing image $CLIENT"

# -- synthetic inputs (no owner file) ---------------------------------------------------------
mkdir -p "$R/config" "$R/client" "$R/synthetic" "$R/report"
"$PY" examples/agents/h04_rehearsal_registry.py "$R/config/registry.yaml" >/dev/null
cp -R tests/agent_harness "$R/client/agent_harness"
cp -R tests/agent_harness "$R/synthetic/agent_harness"
rm -rf "$R/client/agent_harness/__pycache__" "$R/synthetic/agent_harness/__pycache__"
cp tests/container_rehearsal/client_checks.py "$R/client/"
cp tests/container_rehearsal/ledger_report.py "$R/report/"
cp tests/container_rehearsal/synthetic_server.py tests/container_rehearsal/Dockerfile.synthetic \
    config/agent.h05-candidates.example.yaml "$R/synthetic/"
chmod -R a+rX "$R"
chmod 0755 "$R/config"

# Synthetic secrets, exported for "docker run -e NAME" only; never printed or stored.
ZEROCOST_GATEWAY_API_KEY="h04sentinel-gateway-$(rand)"
ZC_H04_GROQ="h04sentinel-groq-$(rand)"
ZC_H04_GEMINI="h04sentinel-gemini-$(rand)"
ZC_H04_OPENROUTER="h04sentinel-openrouter-$(rand)"
H04_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY"
export ZEROCOST_GATEWAY_API_KEY ZC_H04_GROQ ZC_H04_GEMINI ZC_H04_OPENROUTER H04_GATEWAY_KEY

docker volume create --label "$LABEL" "$VOL" >/dev/null
VOL_CREATED=1

gateway() { # gateway NAME IMAGE NETWORK_ARGS... -- COMMAND...
    name="$1"
    image="$2"
    shift 2
    net=""
    while [ "$1" != "--" ]; do
        net="$net $1"
        shift
    done
    shift
    # shellcheck disable=SC2086
    docker run -d --name "$name" --label "$LABEL" $net \
        --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
        --cap-drop ALL --security-opt no-new-privileges \
        --memory 768m --memory-swap 768m --pids-limit 256 --cpus 2 \
        -v "$VOL:/app/data" -v "$R/config:/app/config:ro" \
        -e ZEROCOST_GATEWAY_API_KEY -e ZC_H04_GROQ -e ZC_H04_GEMINI -e ZC_H04_OPENROUTER \
        -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
        -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
        -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml \
        -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
        -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 \
        -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
        "$image" "$@" >/dev/null
}

wait_healthy() {
    i=0
    until docker exec "$1" python -c \
        "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" \
        >/dev/null 2>&1; do
        i=$((i + 1))
        [ "$i" -lt 60 ] || {
            docker logs "$1" >"$OUT/startup_failure_$1.log" 2>&1 || true
            fail "$1 did not become healthy"
        }
        sleep 1
    done
}

client() { # client MODE [extra docker args]
    mode="$1"
    shift
    docker run --rm --label "$LABEL" "$@" --network "container:$GW" \
        --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
        --cap-drop ALL --security-opt no-new-privileges --memory 1g --pids-limit 256 \
        -v "$R/client:/opt/rehearsal:ro" -e H04_GATEWAY_KEY \
        "$CLIENT" python /opt/rehearsal/client_checks.py "$mode"
}

ledger() { # ledger LABEL (no gateway running)
    docker run --rm --label "$LABEL" --network none --read-only \
        --cap-drop ALL --security-opt no-new-privileges \
        -v "$VOL:/app/data" -v "$R/report:/opt/report:ro" \
        "$IMAGE" python /opt/report/ledger_report.py "$1" >"$OUT/ledger_$1.json"
}

evidence() { # evidence CONTAINER FILE: security configuration, without environment values
    docker inspect "$1" | python3 -c '
import json, sys
c = json.load(sys.stdin)[0]
h = c["HostConfig"]
print(json.dumps({
    "image": c["Image"], "user": c["Config"]["User"],
    "env_names": sorted(e.split("=", 1)[0] for e in c["Config"]["Env"]),
    "privileged": h["Privileged"], "read_only_rootfs": h["ReadonlyRootfs"],
    "cap_add": h["CapAdd"], "cap_drop": h["CapDrop"], "security_opt": h["SecurityOpt"],
    "network_mode": h["NetworkMode"], "port_bindings": h["PortBindings"],
    "publish_all_ports": h["PublishAllPorts"], "pid_mode": h["PidMode"],
    "ipc_mode": h["IpcMode"], "memory": h["Memory"], "pids_limit": h["PidsLimit"],
    "nano_cpus": h["NanoCpus"], "tmpfs": h["Tmpfs"], "devices": h["Devices"],
    "mounts": [{k: m.get(k) for k in ("Type", "Source", "Destination", "RW")}
               for m in c["Mounts"]],
    "networks": sorted(c["NetworkSettings"]["Networks"]),
}, indent=1, sort_keys=True))' | sed "s#$R#<synthetic-temp-dir>#g" >"$2"
}

inside() { # runtime evidence from inside a running gateway
    docker exec "$1" sh -c '
id
grep -E "^(CapInh|CapPrm|CapEff|CapBnd|CapAmb|NoNewPrivs|Seccomp):" /proc/1/status
touch /app/rootfs-write-test 2>/dev/null && echo "rootfs: WRITABLE" || echo "rootfs: read-only"
touch /tmp/w && rm /tmp/w && echo "/tmp: writable (tmpfs)"
touch /app/data/w && rm /app/data/w && echo "/app/data: writable (ledger volume)"
touch /app/config/w 2>/dev/null && echo "/app/config: WRITABLE" || echo "/app/config: read-only"
test -S /var/run/docker.sock && echo "docker.sock: PRESENT" || echo "docker.sock: absent"
awk "\$4 ~ /^rw/ {print \"rw mount:\", \$2, \$3}" /proc/mounts | sort -u
ls -lan /app/data'
}

# == Phase 1: production image, loopback-only local_server ====================================
log "1a start production gateway (local_server, --network none)"
gateway "$GW" "$IMAGE" --network none -- python -m zerocost_gateway.local_server
wait_healthy "$GW"
evidence "$GW" "$OUT/security_production.json"
inside "$GW" >"$OUT/inside_production.txt"
[ -z "$(docker port "$GW")" ] || fail "a port is published"
grep -q "rootfs: read-only" "$OUT/inside_production.txt" || fail "root filesystem writable"
grep -q "CapEff:	0000000000000000" "$OUT/inside_production.txt" || fail "effective capabilities"
grep -q "NoNewPrivs:	1" "$OUT/inside_production.txt" || fail "no-new-privileges"
grep -q "docker.sock: absent" "$OUT/inside_production.txt" || fail "docker socket"

log "1b trusted client in the shared namespace (production image)"
client production >"$OUT/client_production.txt" 2>&1 || {
    docker logs "$GW" >"$OUT/logs_production_failure.txt" 2>&1 || true
    fail "production client checks"
}

log "1c containers outside the namespace cannot reach the gateway"
for net in none bridge; do
    if docker run --rm --label "$LABEL" --network "$net" --read-only --cap-drop ALL \
        --security-opt no-new-privileges "$IMAGE" python -c "
import socket
socket.create_connection(('127.0.0.1', 8000), timeout=3)" >/dev/null 2>&1; then
        fail "a container on network $net reached 127.0.0.1:8000"
    fi
    echo "network=$net: connection to 127.0.0.1:8000 refused (own loopback)" >>"$OUT/unauthorized.txt"
done
docker logs "$GW" >"$OUT/logs_production.txt" 2>&1
docker stop -t 10 "$GW" >/dev/null && docker rm "$GW" >/dev/null
ledger after_production

log "1d published-port copy (same ledger, sequential): host route denied"
gateway "$RUN-bridge" "$IMAGE" -p 127.0.0.1:18000:8000 -- python -m zerocost_gateway.local_server
wait_healthy "$RUN-bridge"
if curl -sS --max-time 5 http://127.0.0.1:18000/health >/dev/null 2>&1; then
    fail "the published port answered the host"
fi
echo "host -> 127.0.0.1:18000 (published): no answer; gateway healthy on its own loopback" \
    >>"$OUT/unauthorized.txt"
docker rm -f "$RUN-bridge" >/dev/null

# == Phase 2: instrumented test-only image (real gateway, synthetic upstreams) ================
log "2a build test-only instrumented image on top of the production image"
SYN_BUILT=1
docker build -q --label "$LABEL" --build-arg BASE="$IMAGE" -t "$SYN" \
    -f "$R/synthetic/Dockerfile.synthetic" "$R/synthetic" >/dev/null
docker image inspect -f '{{.Id}}' "$SYN" >"$OUT/instrumented_image_id.txt"

log "2b agent clients (OpenAI SDK, LangChain, LangGraph, direct HTTP)"
gateway "$GW" "$SYN" --network none --
wait_healthy "$GW"
evidence "$GW" "$OUT/security_instrumented.json"
inside "$GW" >"$OUT/inside_instrumented.txt"
client instrumented >"$OUT/client_instrumented.txt" 2>&1 || {
    docker logs "$GW" >"$OUT/logs_instrumented_failure.txt" 2>&1 || true
    fail "instrumented client checks"
}
docker logs "$GW" >"$OUT/logs_instrumented.txt" 2>&1
! grep -q '"credential_ok": false' "$OUT/logs_instrumented.txt" || fail "credential mismatch"
docker stop -t 10 "$GW" >/dev/null && docker rm "$GW" >/dev/null
ledger after_agents

log "2c interrupted in-flight request (SIGKILL), replacement and recovery"
gateway "$GW" "$SYN" --network none --
wait_healthy "$GW"
docker run -d --name "$RUN-hang" --label "$LABEL" --network "container:$GW" \
    --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
    --security-opt no-new-privileges -v "$R/client:/opt/rehearsal:ro" -e H04_GATEWAY_KEY \
    "$CLIENT" python /opt/rehearsal/client_checks.py hang >/dev/null
i=0
until docker logs "$GW" 2>/dev/null | grep -q '"scenario": "hang"'; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || fail "hang request never reached the synthetic upstream"
    sleep 1
done
docker exec "$GW" sh -c 'ls -lan /app/data /app/data/.quota-locks' >"$OUT/files_during_inflight.txt"
docker kill -s KILL "$GW" >/dev/null
docker wait "$RUN-hang" >/dev/null || true
docker logs "$RUN-hang" >"$OUT/client_hang.txt" 2>&1 || true
docker logs "$GW" >"$OUT/logs_killed.txt" 2>&1 || true
docker rm -f "$GW" "$RUN-hang" >/dev/null
ledger after_kill
gateway "$GW" "$SYN" --network none --
wait_healthy "$GW"
client after_restart >"$OUT/client_after_restart.txt" 2>&1 || fail "request after restart"
docker logs "$GW" >"$OUT/logs_replacement.txt" 2>&1
docker stop -t 10 "$GW" >/dev/null && docker rm "$GW" >/dev/null
ledger after_restart
ledger sidecar_probe

# == Phase 3: credential isolation ===========================================================
log "3 credential isolation scans"
{
    for image in "$IMAGE" "$SYN" "$CLIENT"; do
        n=$(docker history --no-trunc --format '{{.CreatedBy}}' "$image" | grep -c h04sentinel || true)
        echo "history $image: $n"
        n=$(docker save "$image" | grep -ac h04sentinel || true)
        echo "layers $image: $n"
    done
    echo "outputs: $(grep -rl h04sentinel "$OUT" | wc -l | tr -d ' ') file(s)"
    # Tracked files name the sentinel *prefix* (this script, the H04 report): search for
    # this run's exact random values instead (H04.1 fix; the prefix check gave a false match).
    echo "tracked files: $(git grep -lF -e "$ZEROCOST_GATEWAY_API_KEY" -e "$ZC_H04_GROQ" \
        -e "$ZC_H04_GEMINI" -e "$ZC_H04_OPENROUTER" -- . | wc -l | tr -d ' ') file(s)"
} >"$OUT/credential_isolation.txt"
! grep -qE '^(history|layers) .*: [1-9]' "$OUT/credential_isolation.txt" || fail "sentinel in an image"
grep -q "outputs: 0 file(s)" "$OUT/credential_isolation.txt" || fail "sentinel in outputs"
grep -q "tracked files: 0 file(s)" "$OUT/credential_isolation.txt" || fail "sentinel tracked"
log "all phases completed"
