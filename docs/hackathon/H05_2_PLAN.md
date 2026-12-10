# H05.2 — Hackathon Quota Migration, Evidence Renewal and Reduced Live Plan

**Status:** PREPARED offline (2026-12-10). Nothing in this plan has been run against owner data.

**Owner decisions recorded:**
- H05.1 Groq is VALIDATED (owner, 2026-12-10; [report](H05_1_VALIDATION_REPORT.md)).
- The future local limits are approved: **400 requests and 150,000 tokens per rolling 24 h**. The migration itself is **not executed** yet.
- No Groq inference until the migration has completed successfully.
- The H05.2 live stages (section 4, at most 8 requests) are prepared but **not yet authorized**.

Every command is owner-operated.

**Scope:** Groq (`agent-groq`) only. Gemini readiness is a separate checklist (section 6): it is neither enabled nor used. OpenRouter and NVIDIA stay out of scope.

## 1. Quota readiness

| Limit (scope: the M06 Groq account) | Capacity now | After the migration | Binding for |
| --- | --- | --- | --- |
| Local, requests, rolling 24 h | 20 | **400** | Total requests per day |
| Local, tokens, rolling 24 h | 20,000 | **150,000** | Total tokens per day |
| Provider mirror: 30 requests / 60 s | 30 | 30 | Bursts |
| Provider mirror: 8,000 tokens / 60 s | 8,000 | 8,000 | Bursts **and the size of a single request** |
| Provider mirror: 1,000 requests / 24 h | 1,000 | 1,000 | — |
| Provider mirror: 200,000 tokens / 24 h | 200,000 | 200,000 | — |

**Costs observed in H05.1:** 252 and 331 tokens per request (small prompt). At 400 requests and 150,000 tokens a day, the token limit binds first for realistic agent requests: about 150 to 300 requests of 500 to 1,000 tokens each.

**Per-request size limit (applies whatever the daily caps are).**
- A request reserves `ceil(1.25 × request bytes) + max_tokens` against the 8,000 tokens/60 s limit. Request bytes means all messages plus tool definitions.
- With `max_tokens` 1024, a request body above about **5.5 KB** can never fit, and is refused locally (429 `local_quota_exhausted`, nothing sent).
- With `max_tokens` 512, the ceiling is about 6 KB. Below about 512, reasoning tokens make `finish_reason: length` likely.

## 2. Raising the local 24 h limits without breaking the pins

### 2.1 Why this is allowed, and when

**Verified in the code** (`quotas/repository.py`, `quotas/manager.py`) and **observed offline** (section 2.3):

1. **At every gateway start, the ledger runs retention cleanup** (observed: a start without any request pruned). Cleanup first checks every configured limit definition against its pin. Then it deletes finished reservations that ended before `now − R`.
2. **R is the longest window of all configured limits,** including the limits of disabled targets. A limit without a duration, such as a calendar window, counts as 3 × 86,400 s. **R is therefore 86,400 s only if every configured limit is rolling with at most 24 h.** The owner's registry has 15 limits, which the agent has not read. The T1 command prints R, and the T4 dry run decides with the real code.
3. **While a reservation references a limit, its enforcement fields are pinned** (`active_limit_modified`). Once cleanup has deleted every reservation that references the Groq limits, the ledger accepts new capacities under the **same ids**, and freezes them again at first use. No identity changes, and no reset or bypass is involved.
4. **The pin check runs before the prune.** A start with the raised capacities while old reservations still exist is refused. Hence the order:
   1. a maintenance start with **renewed evidence and unchanged limits** (registry R1), which prunes;
   2. then the raised registry.
5. **Evidence fields are renewable at any time.** A later `verified_at` is accepted, and the same `verified_at` with a different record is refused (`limit_evidence_not_reverified`). R1, REG_BASE and REG_JSON are therefore built from the same current registry with the **same** verification time V. Their dated limits are identical, so switching between them is accepted. A registry built from R1 at the same V is refused by the renew command itself.
6. **Capabilities are not pinned.** The target pin covers identity fields and the scope set, not capabilities, so REG_BASE and REG_JSON can be swapped by a restart.

**The facts for tomorrow:**
- the last H05.1 reservation ended at 2026-12-10T16:02:18.678722Z;
- with R = 86,400 s, the earliest prune is **2026-12-11T16:02:18.678722Z**;
- the current evidence expires earlier, at **2026-12-11T15:17:07Z**.

Neither time matters for safety: no Groq request is made before the migration, and the maintenance start uses renewed evidence (R1). **The wall-clock estimate is informational only. The T4 dry run is the decision.**

### 2.2 Commands for tomorrow (owner; one terminal; zsh or bash; stop at the first unexpected result)

**T0. Variables, current registry, functions**

```sh
cd "$(git rev-parse --show-toplevel)" && umask 077
IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
VOL=zcgw-owner-ledger
ls -d "$HOME"/zcgw-private/h05-registry-* | sed "s|$HOME|~|"     # candidates
REG_DIR="$HOME/zcgw-private/h05-registry-STAGE-D-STAMP"            # the folder the H05.1 gateway used
test -f "$REG_DIR/registry.yaml" && case "$REG_DIR" in *-r1|*-base|*-json) echo "STOP: not a derived folder";; *) echo "OK: source registry";; esac
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
RUN_DIR="$HOME/zcgw-private/h05-2-$STAMP"; mkdir -m 700 "$RUN_DIR"
read -rs ZEROCOST_GATEWAY_API_KEY && export ZEROCOST_GATEWAY_API_KEY
docker ps -a --format '{{.Names}}' | grep -E '^zcgw-h05-' && echo "STOP: stop and remove these containers first" || echo "OK: no H05 container"
```

Set `REG_DIR` by hand to the Stage D registry the H05.1 gateway used. Never pick "the latest" folder: after T3 the latest is a derived one. After a WAIT in T4, keep the same terminal. If it was closed, set `IMAGE`, `VOL`, `STAMP`, `RUN_DIR`, `REG_DIR`, `R1`, `REG_BASE`, `REG_JSON` and the key to the same values again and paste the functions; do not rerun T3.

Then paste both functions exactly as written:

```sh
# Read-only snapshot of the live ledger, then one inventory command on the snapshot.
ledger() {
  docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data:ro \
    --entrypoint sh "$IMAGE" -c 'cat > /tmp/inv.py && python /tmp/inv.py snapshot /app/data/quotas.sqlite3 /tmp/s.sqlite3 >/dev/null && python /tmp/inv.py "$@" /tmp/s.sqlite3' \
    sh "$@" < scripts/ledger_inventory.py
}
# One throw-away gateway pass: start the gateway with the registry in $1 (its startup runs
# the real pin check and retention cleanup), confirm /v1/models from loopback, stop it, and
# count the reservations before and after. With "copy" as $3 it works on a tmpfs COPY of
# the ledger, then runs the read-only doctor on that copy with the registry in $2. With
# "live" it works on the volume itself. No network and no provider key: nothing can be sent.
gateway_pass() {
  reg="$1"; doc="${2:-$1}"; mode="$3"
  if [ "$mode" = copy ]; then data_mount="$VOL:/app/data:ro"; db=/tmp/copy/quotas.sqlite3
  else data_mount="$VOL:/app/data"; db=/app/data/quotas.sqlite3; fi
  docker run --rm -i --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:999 -v "$data_mount" \
    -v "$reg":/r1:ro -v "$doc":/r2:ro \
    -e ZEROCOST_GATEWAY_API_KEY -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
    -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
    -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
    -e ZEROCOST_QUOTA_DATABASE="$db" -e MODE="$mode" \
    --entrypoint sh "$IMAGE" -c '
      cat > /tmp/inv.py; count() { python /tmp/inv.py snapshot "$ZEROCOST_QUOTA_DATABASE" /tmp/c$1.sqlite3 >/dev/null &&
        python /tmp/inv.py recent /tmp/c$1.sqlite3 --count 1000 | python -c "import json,sys; r=json.load(sys.stdin); print(len(r), sorted({x[\"state\"] for x in r}))"; }
      if [ "$MODE" = copy ]; then mkdir /tmp/copy && python /tmp/inv.py snapshot /app/data/quotas.sqlite3 "$ZEROCOST_QUOTA_DATABASE" >/dev/null || exit 1; fi
      echo "reservations before: $(count 1)"
      ZEROCOST_REGISTRY_FILE=/r1/registry.yaml python -m zerocost_gateway.local_server >/tmp/log 2>&1 & pid=$!
      python -c "
import json, os, time, urllib.request
for _ in range(60):
    try:
        urllib.request.urlopen(\"http://127.0.0.1:8000/health\", timeout=2); break
    except Exception: time.sleep(1)
else: raise SystemExit(\"STOP: gateway not healthy\")
req = urllib.request.Request(\"http://127.0.0.1:8000/v1/models\",
    headers={\"Authorization\": \"Bearer \" + os.environ[\"ZEROCOST_GATEWAY_API_KEY\"]})
print(\"models listed:\", [m[\"id\"] for m in json.load(urllib.request.urlopen(req, timeout=10))[\"data\"]])"
      kill $pid; wait $pid 2>/dev/null
      grep -iE "error|refus|denied" /tmp/log | head -5
      echo "reservations after:  $(count 2)"
      if [ "$MODE" = copy ]; then ZEROCOST_REGISTRY_FILE=/r2/registry.yaml python -m zerocost_gateway.doctor; echo "doctor exit: $?"; fi
    ' < scripts/ledger_inventory.py
}
```

`models listed: []` is expected: there is no provider key, so no alias is offered. The doctor function is defined in T7.

**T1. Current state and retention (read-only, informational)**

```sh
.venv-local/bin/python -c '
import sys, yaml
limits = yaml.safe_load(open(sys.argv[1]))["quota_limits"]
spans = [l["window"].get("duration_seconds") or 259200 for l in limits]
print("limits:", len(limits), "| retention R seconds:", max(spans),
      "| non-rolling windows:", sum(1 for l in limits if l["window"]["type"] != "rolling"))' "$REG_DIR/registry.yaml"
ledger recent --hash-ids --count 50 > "$RUN_DIR/t1-recent.json"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(len(r), "reservations | states:", sorted({x["state"] for x in r}), "| slots held:", sum(x["holding_concurrency_slot"] for x in r), "| latest end:", max((x["ended"] or x["created"] for x in r), default=None))' "$RUN_DIR/t1-recent.json"
```

**Expected:**
- `limits: 15 | retention R seconds: 86400 | non-rolling windows: 0`;
- 2 reservations, `['COMMITTED']`, 0 slots held, latest end `2026-12-10T16:02:18+00:00`.

**If R is 259200** (a calendar window exists), the earliest prune is 72 h after the last reservation, at **2026-12-13T16:02:18Z**. Stop here and report. Running the hackathon on the current 20 / 20,000 limits or waiting is an owner decision, and no replacement identity is created.

**Stop if:**
- any state other than COMMITTED appears;
- a slot is held.

**T2. Console re-verification (the verification time V)**

Same checks as Stage C, recording the exact UTC second V:
- `https://console.groq.com/settings/billing`: plan Free, no payment method, spend $0;
- `https://console.groq.com/settings/limits`: `openai/gpt-oss-20b` still at 30 RPM, 1000 RPD, 8000 TPM, 200000 TPD.

**For stage C:** the Groq structured-outputs documentation must still list `openai/gpt-oss-20b` with strict `json_schema` support. If it does not, answer `no` to JSON in T3; stage C is then skipped.

**Stop if:** any limit changed, or a payment method or spend appears. A lower provider limit needs a new review.

**T3. Build R1, REG_BASE and REG_JSON from the current registry, all at V**

| Registry | Evidence | Local 24 h limits | JSON output | Use |
| --- | --- | --- | --- | --- |
| R1 | renewed to V | **unchanged** (20 / 20,000) | unchanged | dry run and maintenance start only |
| REG_BASE | renewed to V | 400 / 150,000 | unchanged | hackathon default |
| REG_JSON | renewed to V | 400 / 150,000 | `json_output`, `json_schema_output` | H05.2 day (stage C) |

```sh
GROQ_PAYMENT_METHOD=none
GROQ_VERIFIED_AT="2026-12-11THH:MM:SS+00:00"          # V, from T2
GROQ_LIMITS_REFERENCE="private-groq-console-limits-$(date -u +%Y%m%d)"
R1="$HOME/zcgw-private/h05-registry-$STAMP-r1"; REG_BASE="$HOME/zcgw-private/h05-registry-$STAMP-base"
REG_JSON="$HOME/zcgw-private/h05-registry-$STAMP-json"
mkdir -m 700 "$R1" "$REG_BASE" "$REG_JSON"
cat > "$HOME/zcgw-private/renew-$STAMP.py" <<'PY'
import copy, os, sys
from datetime import datetime, timedelta, timezone
import yaml

src, out = sys.argv[1], sys.argv[2]
if os.environ.get("GROQ_PAYMENT_METHOD") != "none":
    sys.exit("STOP: set GROQ_PAYMENT_METHOD=none only after confirming it in the Groq console")
verified = datetime.fromisoformat(os.environ["GROQ_VERIFIED_AT"])
if verified.utcoffset() != timedelta(0) or verified > datetime.now(timezone.utc):
    sys.exit("STOP: GROQ_VERIFIED_AT must be a past UTC time with +00:00")
expires = verified + timedelta(hours=24)
limit_ref = os.environ["GROQ_LIMITS_REFERENCE"]
new_requests = os.environ.get("MIGRATE_LOCAL_REQUESTS")
new_tokens = os.environ.get("MIGRATE_LOCAL_TOKENS")
declare_json = os.environ.get("DECLARE_GROQ_JSON_SCHEMA") == "yes"
ts = lambda v: v if isinstance(v, datetime) else datetime.fromisoformat(str(v).replace("Z", "+00:00"))

old = yaml.safe_load(open(src))
new = copy.deepcopy(old)
targets = [t for t in new["targets"] if t.get("enabled")]
if [(t["provider_id"], t["public_model_alias"]) for t in targets] != [("groq", "agent-groq")]:
    sys.exit("STOP: the source registry must enable exactly one target: groq agent-groq")
target = targets[0]
evidence = next(e for e in new["verification_evidence"] if e["id"] == target["verification_evidence_id"])
if verified <= ts(evidence["verified_at"]):
    sys.exit("STOP: GROQ_VERIFIED_AT must be later than the current evidence")
model = next(m for m in new["models"] if m["id"] == target["model_id"])
scopes = set(target["quota_scope_ids"])

evidence.update(verified_at=verified.isoformat(), expires_at=expires.isoformat())
model["pricing_verified_at"] = verified.isoformat()
if declare_json:  # H05.2 only: JSON output WITHOUT tool history; json_after_tool_history stays off
    for caps in ("upstream_capabilities", "gateway_capabilities"):
        model[caps] = {**model[caps], "json_output": True, "json_schema_output": True}
renewed, migrated = 0, []
for limit in new["quota_limits"]:
    if limit["scope_id"] not in scopes:
        continue
    if limit.get("verified_at") is not None:
        limit.update(verified_at=verified.isoformat(), expires_at=expires.isoformat(), source_reference=limit_ref)
        renewed += 1
    elif limit.get("source") == "local" and limit["window"] == {"type": "rolling", "duration_seconds": 86400}:
        value = {"REQUESTS": new_requests, "TOKENS": new_tokens}.get(limit["metric"])
        if value is not None:
            value, ceiling = int(value), {"REQUESTS": 1000, "TOKENS": 200000}[limit["metric"]]
            if not 0 < value <= ceiling:
                sys.exit(f"STOP: {limit['metric']} capacity must be between 1 and the provider's {ceiling}")
            migrated.append((limit["metric"], limit["capacity"], value))
            limit["capacity"] = value

# Guard: nothing else changed. Mask only the fields this command may change, then compare.
def masked(config):
    c = copy.deepcopy(config)
    for e in c["verification_evidence"]:
        if e["id"] == evidence["id"]:
            e.pop("verified_at"); e.pop("expires_at")
    for m in c["models"]:
        if m["id"] == model["id"]:
            m.pop("pricing_verified_at", None)
            for caps in ("upstream_capabilities", "gateway_capabilities"):
                for k in ("json_output", "json_schema_output"):
                    m[caps].pop(k, None)
    for l in c["quota_limits"]:
        if l["scope_id"] in scopes:
            dated = l.get("verified_at") is not None
            for k in ("verified_at", "expires_at", "source_reference"):
                l.pop(k, None)
            if (not dated and l.get("source") == "local" and l.get("metric") in ("REQUESTS", "TOKENS")
                    and l.get("window") == {"type": "rolling", "duration_seconds": 86400}):
                l.pop("capacity", None)
    return c
assert masked(old) == masked(new), "a field outside evidence and the migrated capacities changed"

fd = os.open(out, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
with os.fdopen(fd, "w") as f:
    yaml.safe_dump(new, f, sort_keys=False, default_flow_style=None, width=200)
print("written; enabled:", target["public_model_alias"], "| evidence", verified.isoformat(), "->", expires.isoformat())
print("groq dated limits renewed:", renewed)
print("local 24h capacities changed (metric, old, new):", migrated or "none")
print("groq JSON schema output declared:", declare_json)
print("everything else: UNCHANGED")
PY
renew() {  # $1 = output folder, then optional VAR=value settings
  out="$1"; shift
  env -i PATH=/usr/bin:/bin GROQ_PAYMENT_METHOD="$GROQ_PAYMENT_METHOD" GROQ_VERIFIED_AT="$GROQ_VERIFIED_AT" \
    GROQ_LIMITS_REFERENCE="$GROQ_LIMITS_REFERENCE" "$@" \
    .venv-local/bin/python "$HOME/zcgw-private/renew-$STAMP.py" "$REG_DIR/registry.yaml" "$out/registry.yaml" || echo "STOP"
}
renew "$R1"
renew "$REG_BASE" MIGRATE_LOCAL_REQUESTS=400 MIGRATE_LOCAL_TOKENS=150000
renew "$REG_JSON" MIGRATE_LOCAL_REQUESTS=400 MIGRATE_LOCAL_TOKENS=150000 DECLARE_GROQ_JSON_SCHEMA=yes
```

**Expected, three times:**
- evidence `V → V + 24 h`;
- `groq dated limits renewed: 4`;
- `everything else: UNCHANGED`.

**The capacity line:** `none` for R1; `[('REQUESTS', 20, 400), ('TOKENS', 20000, 150000)]` for the other two. JSON is declared only for REG_JSON.

**Stop on:** `STOP` or an `AssertionError`.

The command file and the registries are written to your private folder, never to the repository. The current registry is the source of all three and is not modified.

**T4. Dry run on a copy (decides READY or WAIT; the volume is not written)**

```sh
gateway_pass "$R1" "$REG_BASE" copy 2>&1 | tee "$RUN_DIR/t4-dry-run.txt"
ledger recent --hash-ids --count 50 | python3 -c 'import json,sys; print("volume still holds:", len(json.load(sys.stdin)))'
```

**READY only if all of these hold:**
- `reservations before: 2 ['COMMITTED']` and `reservations after:  0 []`;
- no error line;
- doctor: `evidence.agent-groq` OK until `V + 24 h`, `quota.agent-groq` OK, `quota.reservations` OK;
- `quota.limit_evidence` ERROR with exactly 5 not current (the disabled Gemini and OpenRouter limits, as at Stage E);
- `volume still holds: 2`.

**WAIT if:**
- `reservations after` is not 0;
- or the doctor shows `quota.agent-groq ... active_limit_modified`.

**On WAIT,** do nothing else and rerun T4 later. R1 stays usable until `V + 24 h`. Observed offline with usage 1 h old: nothing was pruned and the doctor refused the raised registry with `active_limit_modified`.

**T5. Backup of the authoritative ledger (before the volume is written)**

```sh
docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data:ro -v "$RUN_DIR":/backup \
  --entrypoint python "$IMAGE" - snapshot /app/data/quotas.sqlite3 "/backup/quotas-pre-maintenance-$STAMP.backup" \
  < scripts/ledger_inventory.py
( cd "$RUN_DIR" && shasum -a 256 "quotas-pre-maintenance-$STAMP.backup" > "quotas-pre-maintenance-$STAMP.backup.sha256" )
python3 scripts/ledger_inventory.py inventory --stable "$RUN_DIR/quotas-pre-maintenance-$STAMP.backup" > "$RUN_DIR/inventory-pre-maintenance.json"
```

**Expected:** `"source_unchanged": true` and `"snapshot_integrity": "ok"`. The backup holds the 2 H05.1 reservations. Keep it with every earlier backup; none is deleted.

**T6. Maintenance pass on the volume (the only step that changes the ledger)**

```sh
gateway_pass "$R1" "" live 2>&1 | tee "$RUN_DIR/t6-maintenance.txt"
ledger recent --hash-ids --count 50 | python3 -c 'import json,sys; print("reservations now:", len(json.load(sys.stdin)))'
```

**Expected:**
- `reservations before: 2 ['COMMITTED']`, then `reservations after:  0 []`;
- no error line;
- `reservations now: 0`.

The pass also records R1's renewed evidence. **Stop if:** anything else appears. The backup of T5 is the record of what was pruned.

**T7. Read-only doctor with REG_BASE and REG_JSON**

The doctor opens SQLite read-only. The volume is mounted read-write only because a ledger last used in WAL mode cannot be opened from a read-only mount. Observed offline: `quota_persistence` with `:ro`.

```sh
doctor() {
  docker run --rm --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data -v "$1":/app/config:ro \
    -e ZEROCOST_GATEWAY_API_KEY -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
    -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
    -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
    -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
    --entrypoint python "$IMAGE" -m zerocost_gateway.doctor
}
doctor "$REG_BASE" | tee "$RUN_DIR/t7-doctor-base.txt"
doctor "$REG_JSON" | grep -E 'Overall|quota.agent-groq|evidence.agent-groq'
```

**Expected, for both:**
- `evidence.agent-groq` OK until `V + 24 h`;
- `quota.agent-groq` OK;
- `quota.reservations` OK;
- `quota.limit_evidence` ERROR with exactly 5 not current.

**Stop if:** `quota.agent-groq` is refused.

**T8. Start for the day with REG_JSON**

Use H05.0 report sections 9.3 and 9.4 (gateway start, then stage 0) with `REG_DIR="$REG_JSON"`. After 9.4 has staged `$CLIENT_DIR` (with `agent_harness`), add the two H05.2 files:

```sh
cp tests/container_rehearsal/h05_2_client.py examples/agents/triage_worker.py "$CLIENT_DIR/"
docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status | python3 -c '
import json,sys; d=json.load(sys.stdin)
for m in d["models"]: print(m["target_id"], [(l["metric"], l["capacity"], l["remaining"]) for l in m["limits"]])'
```

**Expected:** `agent-groq` with `('REQUESTS', 400, 400)` and `('TOKENS', 150000, 150000)` plus the four unchanged provider mirrors. The first request then freezes these values. They stay frozen until usage again leaves every window.

Keep `$REG_DIR` and every earlier registry. Never edit a registry in place.

## 3. Evidence renewal (every time; at most 24 h of validity)

**After the migration,** evidence lasts until `V + 24 h`. Once it expires, every Groq request is refused (`billing_evidence_expired`) and nothing is sent.

**Procedure** (5–10 minutes, owner only):
1. Re-verify the console (T2) and note the new V.
2. Build one registry with `renew <new folder>`, **using the registry currently in use as the source**:
   - set `REG_DIR` to the registry in use, and pass the same `MIGRATE_LOCAL_*` values it already has (400 / 150,000) and the same JSON choice;
   - the command refuses a V that is not strictly later than the current evidence.
3. Run the doctor (T7) on the new folder: `evidence.agent-groq` must be OK until the new expiry.
4. Restart the gateway at a quiet moment (`docker stop zcgw-h05-gw && docker rm zcgw-h05-gw`, then H05.0 section 9.3 with the new `REG_DIR`). In-flight requests finish or fail closed; a failure during a request is UNKNOWN and stays charged.

**Note on step 2:** the masked-diff guard compares the capacities against the source. Passing the values the source already has changes nothing and prints them as `(metric, 400, 400)`. Leaving them out also changes nothing.

**Schedule for a 48 h event:** renew about every 20 h, at a fixed quiet time, never at the last minute.

## 4. Reduced H05.2 live plan (at most 8 requests, Groq only; not yet authorized)

**When:** right after T8 with REG_JSON, as the first traffic on the raised limits. Each stage runs only if the previous checkpoint printed PASS. Each request stays below 5,000 reserved tokens.

| Stage | Proves | Requests | How (synthetic data only) |
| --- | --- | --- | --- |
| A | Real LangGraph multi-turn native tool calling | 3 | `StateGraph` + `ToolNode` + `ChatOpenAI.bind_tools`: `lookup_record` rec-007, then rec-012, then a final answer naming both sites |
| B | Real LangChain explicit loop | 2 | `bind_tools`, one `compare_records` call, `ToolMessage`, final answer with the difference (37) |
| C | Strict structured output | 1 | `with_structured_output(schema, method="json_schema", strict=True)`, **no tools and no tool history**; the answer must match the expected records exactly |
| D | Application integration | 2 | [`examples/agents/triage_worker.py`](../../examples/agents/triage_worker.py) `run_task`: one `lookup_artifact` round, then a final answer, pinned to the alias |
| | **Cap** | **8** | |

**Runner:** [`tests/container_rehearsal/h05_2_client.py`](../../tests/container_rehearsal/h05_2_client.py), one stage per invocation. Every client is built with `max_retries=0`. Its own HTTP transport enforces, **before anything is sent**:
- the stage budget: one more request is refused locally;
- the alias;
- exactly one output bound of at most 1024;
- no streaming, `parallel_tool_calls`, `tool_choice` or `n`;
- a strict `json_schema` and no tools or tool history in stage C, and no JSON mode elsewhere.

It prints one sanitized line per dispatched request, then one `stage_result` line. A transport failure is still counted and recorded: a failed send may have reached the gateway.

**Checkpoint:** [`tests/container_rehearsal/h05_2_checkpoint.py`](../../tests/container_rehearsal/h05_2_checkpoint.py), run after every stage. It passes only if:
- the client reported PASS;
- the ledger holds exactly as many new reservations as the client counted;
- each is COMMITTED and holds no slot;
- each consumed exactly the reported usage (1 on request limits, `total_tokens` on token limits);
- no entry reserved more than 5,000.

The ledger, not the client, proves what was dispatched.

```sh
export H05_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY"
stage() {  # $1 = A, B, C or D: one stage, then the ledger checkpoint
  ledger recent --count 50 > "$RUN_DIR/$1-before.json" || { echo "STOP: no ledger snapshot"; return 1; }
  client -e H05_GATEWAY_KEY "$CLIENT_IMAGE" python /opt/rehearsal/h05_2_client.py "$1" | tee "$RUN_DIR/$1.jsonl"
  ledger recent --count 50 > "$RUN_DIR/$1-after.json"
  python3 tests/container_rehearsal/h05_2_checkpoint.py "$RUN_DIR/$1.jsonl" "$RUN_DIR/$1-before.json" "$RUN_DIR/$1-after.json"
  docker logs --since 5m zcgw-h05-gw 2>&1 | grep -iE 'error|denied|unknown|warning' || echo "no diagnostics"
}
stage A     # review the output; continue only on "CHECKPOINT: PASS"
stage B
stage C     # skip if T2 found no strict json_schema support (then restart with REG_BASE)
stage D
```

A ledger snapshot taken while the gateway writes may be refused (`source changed during the copy`). Rerun that `ledger` line: it never blocks or alters the gateway.

**Stop conditions** (any one ends H05.2; no retry, no fallback):
- `CHECKPOINT: STOP` or `stage_result` STOP;
- any HTTP status other than 200;
- `finish_reason: length`;
- an UNKNOWN reservation;
- a schema-invalid or wrong JSON answer in stage C;
- a local refusal by the runner (a framework tried to send a parameter that is not allowed);
- any console change.

**Capabilities that stay off:** `json_after_tool_history`, `multiple_tool_calls`, `parallel_tool_calls` and streaming. `config/agent.h05-candidates.example.yaml` still lists `multiple_tool_calls` for Groq; do not merge that line. **If stage C fails,** restart with REG_BASE (capabilities are not pinned). JSON then stays undeclared for the hackathon, and the application parses plain text itself.

**Offline verification (2026-12-10, synthetic only):**
- each stage passes against the real gateway with exactly its budget and the ledger COMMITTED;
- a fourth model step is refused before dispatch;
- wrong answers, an upstream 500, an alias mismatch and every forbidden parameter stop the stage;
- the checkpoint passes on the real ledger across consecutive stages, and stops on a count, usage, state or client mismatch;
- the files import and run in the client image (`--network none`): langgraph 1.2.25, langchain-openai 1.8.5, openai 3.61.0.

## 5. Timeline (UTC)

| When | Action |
| --- | --- |
| Now until the migration | **No Groq request.** Every request moves the earliest prune 24 h later |
| 2026-12-11T15:17:07Z | Current evidence expires. Harmless: no Groq request is planned before T8, and T3 renews it |
| From about 2026-12-11T16:03Z (if T1 shows R = 86,400) | T0–T4. On READY: T5–T8, then the H05.2 stages if authorized |
| Every ~20 h afterwards | Evidence renewal (section 3) |

T0–T3 may be done earlier. T4 then simply reports WAIT, and nothing is written.

## 6. Gemini readiness checklist (not enabled; no request)

**Status:** not ready. Nothing in this plan enables Gemini.

Every item needs owner evidence before a separate authorization. **Gemini Free use is synthetic private development only,** unless the provider terms explicitly permit broader use. Never expose it to third-party users.

| # | Item | How (owner) | Passes when |
| --- | --- | --- | --- |
| 1 | **Console evidence** | Google AI Studio for the M06 project: API key project, plan tier, rate-limit page | The exact UTC second is recorded; the project and key match the registry's account and project |
| 2 | **Free tier and billing protection** | Cloud billing page of the project | **No billing account linked**, tier "Free". A linked billing account makes the project paid: stop |
| 3 | **Current model availability** | Model list in AI Studio and the models documentation, for the registry's `external_model_id` | The model is listed for the free tier and is not deprecated. A different model needs a new review; changing the model id breaks the permanent target pin |
| 4 | **Existing enforcement pins** | T7 doctor with Gemini enabled on a copy registry, read-only | `quota.<gemini alias>` OK with **unchanged** limits. The target's scope set is permanent: no scope can be added |
| 5 | **Quota mirror** | Console rate limits vs the 3 dated Gemini limits | Every console value ≥ the registry value. The 3 dated limits need renewed evidence (they expired; `quota.limit_evidence` lists them) |
| 6 | **Continuation store bound** | Registry | The Gemini 24 h request capacity stays ≤ 240, which keeps the continuation store (256 entries, 1,800 s) from being exceeded |
| 7 | **Native continuation compatibility** | Registry and agent guide section 7 | `gemini_signature_policy: required`. Multi-turn tool calls need the continuation (thought signatures) and must stay on one gateway instance and one alias; a restart or 1,800 s of inactivity ends a task |
| 8 | **Terms and permitted use** | Gemini API terms and the free-tier data-use terms, read by the owner | The owner records that the use is synthetic private development, accepts that free-tier prompts may be used to improve the provider's products, and that **no real, personal or third-party data** is sent |

**After all eight pass:** a Gemini canary of at most 2 requests, like H05.1, with its own authorization. Gemini quotas are not migrated: its limits stay as they are.
