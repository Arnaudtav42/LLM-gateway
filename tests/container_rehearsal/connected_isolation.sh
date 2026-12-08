#!/bin/sh
# H05.0: loopback isolation of the production gateway on an internet-connected network.
#
# Usage: sh tests/container_rehearsal/connected_isolation.sh OUTPUT_DIR
# Needs: the production image (IMAGE, a full image ID is recommended) and the trusted
# client image (CLIENT_IMAGE, default zcgw-h04-client:rehearsal), and python3 for the
# synthetic registry generator (PY, default python3).
#
# The gateway runs `python -m zerocost_gateway.local_server` with the H04 hardening on a
# user-defined, NON-internal bridge network (the H05 egress network), publishing no port.
# Everything is synthetic: registry, credentials (random sentinels passed with "-e NAME")
# and quota volume. No inference request is sent: the client's only completion attempts
# are refused before any reservation (401, and 403 for an over-cap max_tokens), and the
# ledger must end with zero reservations. Nothing contacts the internet: the network's
# egress capability is shown from its configuration and the gateway's default route.
set -eu

OUT="${1:?usage: connected_isolation.sh OUTPUT_DIR}"
IMAGE="${IMAGE:-zcgw-h041:rehearsal}"
CLIENT="${CLIENT_IMAGE:-zcgw-h04-client:rehearsal}"
PY="${PY:-python3}"
RUN="zcgw-h050-$(date +%s)-$$"
LABEL="org.zerocost.h050=$RUN"
NET="$RUN-net"
VOL="$RUN-ledger"
GW="$RUN-gw"
R="$(mktemp -d)"

log() { echo "[h050] $*"; }
fail() {
    log "FAIL: $*"
    exit 1
}
rand() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
cleanup() {
    status=$?
    docker ps -aq --filter "label=$LABEL" | xargs -r docker rm -f >/dev/null 2>&1 || true
    docker volume rm "$VOL" >/dev/null 2>&1 || true
    docker network rm "$NET" >/dev/null 2>&1 || true
    rm -rf "$R"
    if [ "$status" -eq 0 ]; then log "PASS"; else log "FAILED (exit $status); resources removed"; fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir -p "$OUT"
docker image inspect "$IMAGE" >/dev/null || fail "missing image $IMAGE"
docker image inspect "$CLIENT" >/dev/null || fail "missing image $CLIENT"
# The test-only instrumented image must never be the gateway image.
[ -z "$(docker image inspect -f '{{index .Config.Labels "org.zerocost.h04.instrumented"}}' "$IMAGE")" ] ||
    fail "$IMAGE is the instrumented test-only image"

mkdir -p "$R/config" "$R/client" "$R/report"
"$PY" examples/agents/h04_rehearsal_registry.py "$R/config/registry.yaml" >/dev/null
cp -R tests/agent_harness "$R/client/agent_harness"
rm -rf "$R/client/agent_harness/__pycache__"
cp tests/container_rehearsal/client_checks.py "$R/client/"
cp tests/container_rehearsal/ledger_report.py "$R/report/"
chmod -R a+rX "$R"

ZEROCOST_GATEWAY_API_KEY="h050sentinel-gateway-$(rand)"
ZC_H04_GROQ="h050sentinel-groq-$(rand)"
ZC_H04_GEMINI="h050sentinel-gemini-$(rand)"
ZC_H04_OPENROUTER="h050sentinel-openrouter-$(rand)"
H04_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY"
export ZEROCOST_GATEWAY_API_KEY ZC_H04_GROQ ZC_H04_GEMINI ZC_H04_OPENROUTER H04_GATEWAY_KEY

docker network create --label "$LABEL" "$NET" >/dev/null
docker volume create --label "$LABEL" "$VOL" >/dev/null

log "1 network is a non-internal (egress-capable) bridge"
internal="$(docker network inspect -f '{{.Internal}}' "$NET")"
driver="$(docker network inspect -f '{{.Driver}}' "$NET")"
echo "network driver=$driver internal=$internal" >"$OUT/network.txt"
[ "$internal" = "false" ] && [ "$driver" = "bridge" ] || fail "network is not an egress bridge"

log "2 start the gateway (local_server, hardened, no published port)"
docker run -d --name "$GW" --label "$LABEL" --network "$NET" \
    --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
    --cap-drop ALL --security-opt no-new-privileges \
    --memory 768m --memory-swap 768m --pids-limit 256 --cpus 2 \
    -v "$VOL:/app/data" -v "$R/config:/app/config:ro" \
    -e ZEROCOST_GATEWAY_API_KEY -e ZC_H04_GROQ -e ZC_H04_GEMINI -e ZC_H04_OPENROUTER \
    -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
    -e ZEROCOST_PAID_FALLBACK_ENABLED=false \
    -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
    -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml \
    -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
    "$IMAGE" python -m zerocost_gateway.local_server >/dev/null
i=0
until docker exec "$GW" python -c \
    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" \
    >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || fail "gateway did not become healthy"
    sleep 1
done
GW_IP="$(docker inspect -f "{{(index .NetworkSettings.Networks \"$NET\").IPAddress}}" "$GW")"
[ -n "$GW_IP" ] || fail "gateway has no address on $NET"
{
    echo "gateway network address: present on $NET"
    echo "published ports: [$(docker port "$GW")]"
    docker inspect -f 'user={{.Config.User}} readonly={{.HostConfig.ReadonlyRootfs}} cap_drop={{.HostConfig.CapDrop}} privileged={{.HostConfig.Privileged}} security_opt={{.HostConfig.SecurityOpt}} port_bindings={{json .HostConfig.PortBindings}}' "$GW"
    docker exec "$GW" python -c "
lines = open('/proc/net/route').read().splitlines()[1:]
print('default route present:', any(l.split()[1] == '00000000' for l in lines))
"
} >"$OUT/gateway.txt"
[ -z "$(docker port "$GW")" ] || fail "a port is published"
grep -q "default route present: True" "$OUT/gateway.txt" || fail "gateway has no egress route"

log "3 trusted client in the gateway's namespace (no inference)"
docker run --rm --label "$LABEL" --network "container:$GW" \
    --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
    --cap-drop ALL --security-opt no-new-privileges --memory 1g --pids-limit 256 \
    -v "$R/client:/opt/rehearsal:ro" -e H04_GATEWAY_KEY \
    "$CLIENT" python /opt/rehearsal/client_checks.py production >"$OUT/client_production.txt" 2>&1 ||
    fail "client checks (see client_production.txt)"

log "4 unrelated containers cannot reach the gateway"
probe() { # probe NETWORK HOST: exit 0 only if a TCP connection to HOST:8000 succeeds
    docker run --rm --label "$LABEL" --network "$1" --read-only --cap-drop ALL \
        --security-opt no-new-privileges "$IMAGE" python -c "
import socket, sys
try:
    socket.create_connection((sys.argv[1], 8000), timeout=3).close()
except OSError as exc:
    print(type(exc).__name__); sys.exit(1)
" "$2"
}
: >"$OUT/unrelated.txt"
for target in "same-network:$NET:$GW_IP" "same-network-own-loopback:$NET:127.0.0.1" \
    "default-bridge:bridge:$GW_IP"; do
    name="${target%%:*}"
    rest="${target#*:}"
    net="${rest%%:*}"
    host="${rest#*:}"
    if result="$(probe "$net" "$host" 2>&1)"; then
        fail "$name reached the gateway"
    fi
    echo "$name: connection refused or unreachable ($result)" >>"$OUT/unrelated.txt"
done
# The same probe from inside the namespace succeeds: the refusal above is the boundary.
docker run --rm --label "$LABEL" --network "container:$GW" --read-only --cap-drop ALL \
    --security-opt no-new-privileges "$IMAGE" python -c "
import socket; socket.create_connection(('127.0.0.1', 8000), timeout=3).close()" ||
    fail "control probe inside the namespace failed"
echo "control (inside the namespace) -> 127.0.0.1:8000: connected" >>"$OUT/unrelated.txt"

log "5 no inference and no secrets in logs"
docker logs "$GW" >"$OUT/logs_gateway.txt" 2>&1
docker stop -t 10 "$GW" >/dev/null
docker run --rm --label "$LABEL" --network none --read-only \
    --cap-drop ALL --security-opt no-new-privileges \
    -v "$VOL:/app/data" -v "$R/report:/opt/report:ro" \
    "$IMAGE" python /opt/report/ledger_report.py after_connected >"$OUT/ledger.json"
grep -q '"reservations": 0' "$OUT/ledger.json" || fail "a reservation exists: inference path reached"
n=$(grep -rlF -e "$ZEROCOST_GATEWAY_API_KEY" -e "$ZC_H04_GROQ" -e "$ZC_H04_GEMINI" \
    -e "$ZC_H04_OPENROUTER" "$OUT" | wc -l | tr -d ' ')
echo "sentinel values in outputs: $n file(s)" >"$OUT/secrets.txt"
[ "$n" -eq 0 ] || fail "a sentinel value is in the outputs"
log "all checks completed"
