#!/bin/sh
# Reproducible, offline Docker validation for the ZeroCost LLM Gateway.
#
# Builds the production image and checks, in containers started with
# --network none and only synthetic configuration and credentials:
#   non-root UID 10001, /health, /version, 401 authentication denial,
#   blocked egress, absence of optional example dependencies, the default
#   MOCK execution mode over HTTP (M07.1: deterministic synthetic responses,
#   no quota database), the M08.1 authenticated metrics endpoint of that
#   server, the M07.2 protected storage primitives on tmpfs with a synthetic
#   key, M07.3 RECORD then offline REPLAY, the M07.4 LIVE
#   exact cache (miss, hit, CLI list and delete) on tmpfs with a fake
#   provider, the M08.2 durable quota audit history (one audited
#   reservation, CLI drain and export) on tmpfs, the M08.3 read-only
#   doctor and UNKNOWN slot recovery CLI on tmpfs, the M08.4 reliability
#   probe (a SIGKILLed dispatch recovered conservatively, the slot released
#   by the CLI, a backward clock step refused) on tmpfs, one bound quota
#   reservation through the real
#   completion service (injected fake provider, explicit in-process LIVE
#   settings), and persistence after the container is replaced.
#
# It creates only uniquely named, labelled resources and removes only those,
# also on interruption. It never mounts private configuration or real keys.
# Usage: sh scripts/validate_docker.sh   (KEEP_IMAGE=1 keeps the built tag)
set -eu

cd "$(dirname "$0")/.."
PROBE=scripts/docker_probe.py
RUN_ID="zcgw-validate-$(date +%Y%m%d%H%M%S)-$$"
IMAGE="zerocost-gateway-validation:${RUN_ID}"
VOLUME="${RUN_ID}-data"
LABEL="org.zerocost.validation=${RUN_ID}"
CONTAINERS=""
IMAGE_BUILT=0
VOLUME_CREATED=0
# Synthetic gateway key generated for this run only; never a provider credential.
GATEWAY_KEY="synthetic-$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')"

log() { printf '%s\n' "[validate_docker] $*"; }
fail() {
    log "FAIL: $*"
    exit 1
}

cleanup() {
    status=$?
    trap - EXIT INT TERM HUP
    for name in $CONTAINERS; do
        docker rm -f "$name" >/dev/null 2>&1 || true
    done
    if [ "$VOLUME_CREATED" -eq 1 ]; then
        docker volume rm "$VOLUME" >/dev/null 2>&1 || log "warning: could not remove $VOLUME"
    fi
    if [ "$IMAGE_BUILT" -eq 1 ] && [ "${KEEP_IMAGE:-0}" != "1" ]; then
        docker image rm "$IMAGE" >/dev/null 2>&1 || true
    fi
    if [ "$status" -eq 0 ]; then
        log "PASS"
    else
        log "FAILED (exit $status); created resources were removed"
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

command -v docker >/dev/null 2>&1 || fail "docker CLI not found"
docker info >/dev/null 2>&1 || fail "Docker daemon unavailable"
[ -f "$PROBE" ] || fail "missing $PROBE"

log "1/15 docker compose config"
docker compose config --quiet || fail "compose configuration invalid"

log "2/15 build production image $IMAGE"
IMAGE_BUILT=1
docker build --label "$LABEL" -t "$IMAGE" . || fail "image build failed"
[ "$(docker image inspect -f '{{.Config.User}}' "$IMAGE")" = "gateway" ] \
    || fail "image does not declare the non-root gateway user"

log "3/15 create isolated volume $VOLUME"
docker volume create --label "$LABEL" "$VOLUME" >/dev/null
VOLUME_CREATED=1

start() {
    name="$1"
    CONTAINERS="$CONTAINERS $name"
    docker run -d --name "$name" --label "$LABEL" \
        --network none --read-only --tmpfs /tmp \
        --cap-drop ALL --security-opt no-new-privileges \
        -e ZEROCOST_GATEWAY_API_KEY="$GATEWAY_KEY" \
        -v "$VOLUME:/app/data" "$IMAGE" >/dev/null || fail "could not start $name"
    attempt=0
    until docker exec "$name" python -c \
        "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2)" \
        >/dev/null 2>&1; do
        attempt=$((attempt + 1))
        [ "$attempt" -lt 30 ] || fail "$name did not become healthy"
        sleep 1
    done
    [ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$name")" = "none" ] \
        || fail "$name is not network-isolated"
}

probe() {
    name="$1"
    shift
    docker exec -i "$name" python - "$@" <"$PROBE"
}

FIRST="${RUN_ID}-first"
log "4/15 start first container (no network, read-only root, no capabilities)"
start "$FIRST"

log "5/15 runtime, endpoint and authentication checks"
probe "$FIRST" runtime "$GATEWAY_KEY" || fail "runtime checks"

log "6/15 default MOCK mode over HTTP (offline, synthetic gateway key only)"
probe "$FIRST" mock "$GATEWAY_KEY" || fail "mock checks"

log "7/15 authenticated metrics of the MOCK server (M08.1; offline, synthetic key)"
probe "$FIRST" metrics "$GATEWAY_KEY" || fail "metrics checks"

log "8/15 protected storage primitives (M07.2; tmpfs, synthetic key)"
probe "$FIRST" storage || fail "protected storage checks"

log "9/15 RECORD then offline REPLAY (M07.3; tmpfs, fake provider, synthetic key)"
probe "$FIRST" record_replay || fail "record and replay checks"

log "10/15 LIVE exact cache and storage CLI (M07.4; tmpfs, fake provider, synthetic key)"
probe "$FIRST" exact_cache || fail "exact cache checks"

log "11/15 audited quota reservation and audit CLI (M08.2; tmpfs, fake provider)"
probe "$FIRST" audit || fail "audit checks"

log "12/15 read-only doctor and UNKNOWN slot recovery CLI (M08.3; tmpfs, synthetic ledger)"
probe "$FIRST" doctor || fail "doctor checks"

log "13/15 killed dispatch, conservative recovery and backward clock (M08.4; tmpfs, synthetic ledger)"
probe "$FIRST" reliability || fail "reliability checks"

log "14/15 bound reservation through the completion service (synthetic, fake provider)"
OUTPUT="$(probe "$FIRST" reserve)" || fail "reservation check"
printf '%s\n' "$OUTPUT" | grep -v '^RESERVATION_ID='
RESERVATION_ID="$(printf '%s\n' "$OUTPUT" | sed -n 's/^RESERVATION_ID=\([0-9a-f]\{32\}\)$/\1/p')"
[ -n "$RESERVATION_ID" ] || fail "no reservation identifier returned"

log "15/15 replace container and verify persistence"
docker rm -f "$FIRST" >/dev/null
SECOND="${RUN_ID}-second"
start "$SECOND"
probe "$SECOND" runtime "$GATEWAY_KEY" || fail "runtime checks after replacement"
probe "$SECOND" verify "$RESERVATION_ID" || fail "persistence checks"
