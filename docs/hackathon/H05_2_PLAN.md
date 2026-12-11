# H05.2 — Hackathon Quota Migration, Evidence Renewal and Reduced Live Plan

**Status:** PREPARED offline (2026-12-10). **COMPLETE** (owner, 2026-12-11): T0–T8, stage 0 and stages A–D PASS, all four stages live validated. Stage D first stopped before dispatch on a client-preparation error, then passed when resumed alone (section 4.1). Report: [H05_2_VALIDATION_REPORT.md](H05_2_VALIDATION_REPORT.md).

**Owner decisions recorded:**
- H05.1 Groq is VALIDATED (owner, 2026-12-10; [report](H05_1_VALIDATION_REPORT.md)).
- The future local limits are approved: **400 requests and 150,000 tokens per rolling 24 h**. The migration itself is **not executed** yet.
- No Groq inference until the migration has completed successfully.
- The H05.2 live stages (section 4, at most 8 requests) are prepared but **not yet authorized**.
- **H05.3 ran on 2026-12-10** ([report](H05_3_VALIDATION_REPORT.md)): 2 Gemini reservations, COMMITTED, next to the 2 Groq rows; Gemini local limits 240 requests and 500,000 tokens per 24 h. **The Gemini registry is now the registry last used:** T3 derives from it, and every derived registry must keep Gemini's definitions unchanged (checked in T3). Deriving from the Stage D registry makes the gateway refuse to start (H05.3 plan section 3).

Every command is owner-operated.

**Scope:** Groq (`agent-groq`) only. Gemini stays disabled in every H05.2 registry, with its definitions carried unchanged (section 6). OpenRouter and NVIDIA stay out of scope.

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
5. **Evidence fields are renewable at any time.** A later `verified_at` is accepted, and the same `verified_at` with a different record is refused (`limit_evidence_not_reverified`). R1, REG_BASE and REG_JSON are therefore built from the same current registry with the **same** verification time V. Their dated limits are identical, so switching between them is accepted. A registry built from R1 at the same V is refused by the derive command itself.
6. **Capabilities are not pinned.** The target pin covers identity fields and the scope set, not capabilities, so REG_BASE and REG_JSON can be swapped by a restart.
7. **Every start checks the pins of every enabled limit of every provider,** including those of disabled targets. Each registry must therefore keep the other providers' limits exactly as last used: derive it from the registry the gateway last used (H05.3 section 3).

**The facts for tomorrow:**
- the last H05.1 reservation ended at 2026-12-10T16:02:18.678722Z;
- with R = 86,400 s, the earliest prune is **2026-12-11T16:02:18.678722Z**;
- the current evidence expires earlier, at **2026-12-11T15:17:07Z**.

Neither time matters for safety: no Groq request is made before the migration, and the maintenance start uses renewed evidence (R1). **The wall-clock estimate is informational only. The T4 dry run is the decision.**

### 2.2 Commands (owner; one terminal; zsh or bash; stop at the first unexpected result)

**State on 2026-12-11 (owner-reported, about 16:58 UTC):**

| Item | Time (UTC) | Effect |
| --- | --- | --- |
| Groq rows (H05.1) prunable | since 16:02:18 | The next start prunes them; the Groq limits then accept 400 / 150,000 |
| Groq evidence | expired 15:17:07 | T3 renews it with the new V |
| Gemini evidence | expires 17:30:17 | `quota.limit_evidence` counts 2 before, 5 after; Gemini refused until renewed; no effect on Groq |
| Gemini rows (H05.3) prunable | about 17:34 and 17:35 | Natural retention removes them at the next start after that; never delete them by hand |

**Do not predict these counts by hand:** run `due` (defined in T0) right before T4 and right before T6. It reads the live ledger and prints how many rows a start would keep **now**. The `reservations after:` total of that step must equal it. If `due` prints `WAIT`, a row is less than 3 minutes from its boundary: wait until it has passed, then run `due` again.

**T0. Variables, current registry, functions**

```sh
cd "$(git rev-parse --show-toplevel)" && umask 077
IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
VOL=zcgw-owner-ledger
ls -d "$HOME"/zcgw-private/h05-registry-* | sed "s|$HOME|~|"     # candidates
REG_DIR="$HOME/zcgw-private/h05-registry-LAST-USED"               # the H05.3 Gemini registry (path in your private log)
test -f "$REG_DIR/registry.yaml" && case "$REG_DIR" in *-r1|*-base|*-json) echo "STOP: not a Groq-derived folder";; *) echo "OK: source registry";; esac
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
RUN_DIR="$HOME/zcgw-private/h05-2-$STAMP"; mkdir -m 700 "$RUN_DIR"
read -rs ZEROCOST_GATEWAY_API_KEY && export ZEROCOST_GATEWAY_API_KEY
docker ps -a --format '{{.Names}}' | grep -E '^zcgw-h05-' && echo "STOP: stop and remove these containers first" || echo "OK: no H05 container"
```

Set `REG_DIR` by hand to the registry the gateway **last used**: the H05.3 Gemini registry, whose path is in your private log. Not the Stage D registry of H05.1. Never pick "the latest" folder: after T3 the latest is a derived one. After a WAIT in T4, keep the same terminal. If it was closed, set `IMAGE`, `VOL`, `STAMP`, `RUN_DIR`, `REG_DIR`, `R1`, `REG_BASE`, `REG_JSON` and the key to the same values again and paste the functions; do not rerun T3.

Then paste the functions exactly as written. The first three are the same as in the H05.3 plan; `gemini_defs` and `gemini_same` are new and only read registries:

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
# count the reservations per quota scope before and after. With "copy" as $3 it works on a
# tmpfs COPY of the ledger, then runs the read-only doctor on that copy with the registry in
# $2. With "live" it works on the volume itself. No network and no provider key: nothing can
# be sent.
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
    -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
    -e ZEROCOST_QUOTA_DATABASE="$db" -e MODE="$mode" \
    --entrypoint sh "$IMAGE" -c '
      cat > /tmp/inv.py; count() { python /tmp/inv.py snapshot "$ZEROCOST_QUOTA_DATABASE" /tmp/c$1.sqlite3 >/dev/null &&
        python /tmp/inv.py recent /tmp/c$1.sqlite3 --count 1000 | python -c "import collections, json, sys; r = json.load(sys.stdin); print(len(r), sorted({x[\"state\"] for x in r}), dict(collections.Counter(next(iter(x[\"entries\"]), \"? @ none\").split(\" @ \")[1] for x in r)))"; }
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
# Read-only doctor on the live volume with the registry folder in $1 (read-write mount only
# so SQLite can open a ledger last used in WAL mode; the doctor opens it read-only).
doctor() {
  docker run --rm --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,size=16m --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data -v "$1":/app/config:ro \
    -e ZEROCOST_GATEWAY_API_KEY -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
    -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
    -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
    -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
    -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
    --entrypoint python "$IMAGE" -m zerocost_gateway.doctor
}
# The Gemini target and its five limits as `show` prints them, without the enabled flag of
# the target. gemini_same compares two registry folders: Gemini must be carried unchanged.
gemini_defs() {
  .venv-local/bin/python scripts/h05_registry.py show "$1/registry.yaml" |
    grep -E '^  limit [0-9a-f]+ gemini |provider=gemini ' | sed -E 's/ enabled=(True|False) alias=/ alias=/'
}
gemini_same() { [ "$(gemini_defs "$1")" = "$(gemini_defs "$2")" ] && echo "GEMINI UNCHANGED: $(gemini_defs "$2" | grep -c limit) limits" || echo "STOP: Gemini definitions differ"; }
# What a gateway start would prune now (ended more than 86,400 s ago) and keep, per target.
due() {
  ledger recent --count 50 | python3 -c '
import collections, datetime as d, json, sys
now = d.datetime.now(d.timezone.utc); kept = collections.Counter(); edge = False
for x in json.load(sys.stdin):
    free = d.datetime.fromisoformat(x["ended"] or x["created"]) + d.timedelta(seconds=86400)
    s = (free - now).total_seconds(); edge |= -5 < s < 180
    kept[x["target"]] += s > 0
    print(x["target"], x["state"], "prunable at", free.isoformat(timespec="seconds"), "now" if s <= 0 else f"in {int(s)} s")
print("a start now keeps:", sum(kept.values()), "rows", dict(+kept))
print("WAIT: a row reaches its boundary within 3 min; rerun due afterwards" if edge else "OK: no boundary within 3 min")'
}
```

`models listed: []` is expected: there is no provider key, so no alias is offered. Reservations are counted per quota scope.

**T1. Current state and retention (read-only, informational)**

```sh
.venv-local/bin/python scripts/h05_registry.py show "$REG_DIR/registry.yaml" | tee "$RUN_DIR/t1-show.txt"
ledger recent --hash-ids --count 50 > "$RUN_DIR/t1-recent.json"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(len(r), "reservations | states:", sorted({x["state"] for x in r}), "| slots held:", sum(x["holding_concurrency_slot"] for x in r), "| latest end:", max((x["ended"] or x["created"] for x in r), default=None))' "$RUN_DIR/t1-recent.json"
```

**Expected:**
- `limits: 15 | retention R seconds: 86400 | non-rolling windows: 0` and `providers sharing a quota scope: none`;
- the `show` output lists the Gemini target with `alias=agent-gemini`, `enabled=True`, and the Gemini limits `REQUESTS 240` and `TOKENS 500000`; if it does not, `REG_DIR` is not the Gemini registry: stop;
- 4 reservations, `['COMMITTED']`, 0 slots held: 2 Groq (H05.1) and 2 Gemini (H05.3). The latest end is the Gemini canary's; T4 decides per scope.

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
GROQ_VERIFIED_AT="2026-12-11THH:MM:SS+00:00"          # V, from T2
R1="$HOME/zcgw-private/h05-registry-$STAMP-r1"; REG_BASE="$HOME/zcgw-private/h05-registry-$STAMP-base"
REG_JSON="$HOME/zcgw-private/h05-registry-$STAMP-json"
mkdir -m 700 "$R1" "$REG_BASE" "$REG_JSON"
derive() {  # $1 = output folder, then optional --requests/--tokens/--json
  out="$1"; shift
  env -i PATH=/usr/bin:/bin PAYMENT_METHOD=none VERIFIED_AT="$GROQ_VERIFIED_AT" \
    LIMITS_REFERENCE="private-groq-console-limits-$(date -u +%Y%m%d)" \
    .venv-local/bin/python scripts/h05_registry.py derive "$REG_DIR/registry.yaml" "$out/registry.yaml" --provider groq "$@"
}
derive "$R1"
derive "$REG_BASE" --requests 400 --tokens 150000
derive "$REG_JSON" --requests 400 --tokens 150000 --json
for r in "$R1" "$REG_BASE" "$REG_JSON"; do gemini_same "$REG_DIR" "$r"; done
```

**Expected, three times:**
- `alias: agent-groq`;
- evidence `V -> V + 24 h`;
- `dated_limits_renewed: 4`;
- `other providers, scopes, target and credential identities: UNCHANGED`.

**The capacity line:** `local_capacities_changed: none` for R1; `[('REQUESTS', 20, 400), ('TOKENS', 20000, 150000)]` for the other two. The JSON capabilities appear only for REG_JSON.

**Gemini check:** `GEMINI UNCHANGED: 5 limits`, three times. The Gemini target is disabled in the new registries, with the same model, evidence, 240 / 500,000 and the three provider mirrors as in the H05.3 registry.

**Stop on:** any `STOP:` line. For `derive`, nothing is written then. For `gemini_same`, do not use the registries: `REG_DIR` was not the H05.3 registry.

[`scripts/h05_registry.py`](../../scripts/h05_registry.py) is tracked and tested (H05.3); it replaces the embedded script of the first version of this plan. It refuses:
- a V that is not later than the current Groq evidence;
- a capacity above the provider's daily quota;
- any change to another provider's definitions, a scope, a target identity or a credential identity;
- an output the gateway schema rejects.

It disables every target but Groq's and keeps every other provider's limits exactly as in the source. The registries are written to your private folder, never to the repository, and the source is not modified.

**T4. Dry run on a copy (decides READY or WAIT; the volume is not written)**

```sh
due                                   # must end "OK: no boundary within 3 min"; note "keeps: N"
gateway_pass "$R1" "$REG_BASE" copy 2>&1 | tee "$RUN_DIR/t4-dry-run.txt"
ledger recent --hash-ids --count 50 | python3 -c 'import json,sys; print("volume still holds:", len(json.load(sys.stdin)))'
```

**READY only if all of these hold:**
- `reservations after:` lists **no Groq scope**, and its total equals `due`'s `keeps: N`: 2 Gemini rows before about 17:34 UTC, 1 between the two boundaries, `0 [] {}` after about 17:35 UTC (aged out by design; they stay in the backups);
- no error line;
- doctor: `evidence.agent-groq` OK until `V + 24 h`, `quota.agent-groq` OK, `quota.reservations` OK;
- `quota.limit_evidence` ERROR with only disabled-target limits not current: 2 (OpenRouter) while the H05.3 Gemini evidence is valid, 5 once it has expired;
- `volume still holds:` the same count as before the dry run.

**WAIT if:**
- `reservations after` still lists the Groq scope;
- or the doctor shows `quota.agent-groq ... active_limit_modified`.

**Stop (not WAIT) if:** the gateway does not start (`STOP: gateway not healthy`, `active_limit_modified: <a Gemini limit>`). `REG_DIR` was not the registry last used; see H05.3 section 3.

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

**Expected:** `"source_unchanged": true` and `"snapshot_integrity": "ok"`. The backup holds 4 reservations: 2 Groq (H05.1) and 2 Gemini (H05.3). Keep it with every earlier backup; none is deleted.

**T6. Maintenance pass on the volume (the only step that changes the ledger)**

```sh
due                                   # again: "OK", and note "keeps: N"
gateway_pass "$R1" "" live 2>&1 | tee "$RUN_DIR/t6-maintenance.txt"
ledger recent --hash-ids --count 50 | python3 -c 'import json,sys; print("reservations now:", len(json.load(sys.stdin)))'
```

**Expected:**
- `reservations after:` with no Groq scope, as in T4;
- no error line;
- `reservations after:` and `reservations now:` equal `due`'s `keeps: N`, which may be lower than in T4 if a Gemini boundary passed in between.

The pass also records R1's renewed evidence. **Stop if:** anything else appears. The backup of T5 is the record of what was pruned.

**T7. Read-only doctor with REG_BASE and REG_JSON**

`doctor()` is defined in T0. It opens SQLite read-only. The volume is mounted read-write only because a ledger last used in WAL mode cannot be opened from a read-only mount. Observed offline: `quota_persistence` with `:ro`.

```sh
doctor "$REG_BASE" | tee "$RUN_DIR/t7-doctor-base.txt"
doctor "$REG_JSON" | grep -E 'Overall|quota.agent-groq|evidence.agent-groq'
```

**Expected, for both:**
- `evidence.agent-groq` OK until `V + 24 h`;
- `quota.agent-groq` OK;
- `quota.reservations` OK;
- `quota.limit_evidence` ERROR with only disabled-target limits not current, as in T4.

**Stop if:** `quota.agent-groq` is refused.

**T8. Start for the day with REG_JSON**

Groq only: the Gemini key is never read or passed, and stage 0 expects only `agent-groq`.

```sh
read -rs ZC_GROQ_KEY && export ZC_GROQ_KEY
docker network create --label org.zerocost.h05=groq zcgw-h05-net   # egress; no port is ever published
docker run -d --name zcgw-h05-gw --network zcgw-h05-net \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --memory 768m --pids-limit 256 --cpus 2 \
  -v "$VOL":/app/data -v "$REG_JSON":/app/config:ro \
  -e ZEROCOST_GATEWAY_API_KEY -e ZC_GROQ_KEY \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  "$IMAGE" python -m zerocost_gateway.local_server
sleep 5; docker logs zcgw-h05-gw 2>&1 | tail -20   # startup only; must show no error
docker port zcgw-h05-gw                           # must print nothing
```

Then stage 0 exactly as in H05.0 report section 9.4 (`CLIENT_IMAGE`, `CLIENT_DIR`, `client()`, the isolation probe), **with `H05_EXPECTED_ALIASES=agent-groq`**. It must end `SUMMARY: PASS` and leave the reservation count unchanged. Then add the two H05.2 files:

```sh
cp tests/container_rehearsal/h05_2_client.py examples/agents/triage_worker.py "$CLIENT_DIR/"
docker run --rm --network none --read-only --cap-drop ALL -v "$CLIENT_DIR":/opt/rehearsal:ro "$CLIENT_IMAGE" \
  python -c "import sys; sys.path.insert(0, '/opt/rehearsal'); import h05_2_client, triage_worker; print('client imports OK')"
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
2. Build one registry with `derive <new folder>` (T3), **using the registry currently in use as the source**:
   - set `REG_DIR` to the registry in use;
   - pass the same `--requests 400 --tokens 150000` it already has, and the same `--json` choice;
   - the command refuses a V that is not strictly later than the current evidence.
3. Run the doctor (T7) on the new folder: `evidence.agent-groq` must be OK until the new expiry.
4. Restart the gateway at a quiet moment (`docker stop zcgw-h05-gw && docker rm zcgw-h05-gw`, then H05.0 section 9.3 with the new `REG_DIR`). In-flight requests finish or fail closed; a failure during a request is UNKNOWN and stays charged.

**Note on step 2:** passing the values the source already has changes nothing and prints them as `(metric, 400, 400)`. Leaving them out also changes nothing.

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

**`triage_worker.py` lives in `examples/agents/`, not in `tests/container_rehearsal/`.** A copy of `tests/container_rehearsal/*.py` alone misses it, and stage D then stops with `ModuleNotFoundError` before any request. The import check above must print `client imports OK` before any stage runs.

### 4.1 Stage D resumption (2026-12-11; needs owner authorization)

**What happened:** the client folder was prepared with `cp tests/container_rehearsal/*.py`, which does not include `examples/agents/triage_worker.py`. Stage D imports it as `triage_worker` before its first request. The run stopped with `ModuleNotFoundError`, `requests_dispatched: 0` and no reservation (owner-reported).

**Reproduced offline** (client image, `--network none`, synthetic key):
- with the owner's preparation: the same `ModuleNotFoundError`, `requests_dispatched: 0`;
- with `triage_worker.py` added (the only difference): the import passes and the worker reaches its first request. Without a network that request cannot connect, as expected;
- the offline stage D tests against the real gateway with a synthetic provider pass (`tests/integration/test_h05_2_client.py`, 18 selected).

**Budget:** stages A–C used 6 of 8 requests. Stage D keeps its own budget of 2, enforced by the client before dispatch, so the total stays at most 8. Stages A–C are not repeated.

**Commands** (same terminal as T8 and the stages; the gateway keeps running and is **not** restarted):

```sh
# 1. Fix the client folder and check the imports (no network, nothing sent)
cp examples/agents/triage_worker.py "$CLIENT_DIR/"
docker run --rm --network none --read-only --cap-drop ALL -v "$CLIENT_DIR":/opt/rehearsal:ro "$CLIENT_IMAGE" \
  python -c "import sys; sys.path.insert(0, '/opt/rehearsal'); import h05_2_client, triage_worker; print('client imports OK')"
# 2. Keep the record of the stopped attempt; stage() would overwrite these files
for f in D.jsonl D-before.json D-after.json; do [ -f "$RUN_DIR/$f" ] && mv "$RUN_DIR/$f" "$RUN_DIR/attempt1-$f"; done
# 3. Preconditions: evidence still valid, budget left, no UNKNOWN or held slot
docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status | python3 -c '
import json,sys; d=json.load(sys.stdin)
for m in d["models"]: print(m["target_id"], [(l["metric"], l["capacity"], l["remaining"]) for l in m["limits"]])'
ledger recent --count 50 | python3 -c 'import json,sys; r=json.load(sys.stdin); print(len(r), sorted({x["state"] for x in r}), "slots held:", sum(x["holding_concurrency_slot"] for x in r))'
# 4. Only after owner authorization: stage D (at most 2 requests), then its checkpoint
stage D
```

**Before step 4:**
- `client imports OK`;
- `agent-groq` listed, with REQUESTS 400 and TOKENS 150000 capacities;
- only COMMITTED rows and 0 slots held;
- the Groq evidence (T3's V + 24 h) has not expired. Otherwise renew it first (section 3); this needs a restart, and therefore a separate decision.

**If the terminal was closed:** set `IMAGE`, `VOL`, `RUN_DIR`, `CLIENT_IMAGE`, `CLIENT_DIR` and `H05_GATEWAY_KEY` to the same values, then paste `ledger()` (T0), `client()` (H05.0 report section 9.4) and `stage()` (section 4).

**Pass:**
- `stage_result` PASS with 2 requests, 1 tool call, final answer, pinned to `agent-groq`;
- `CHECKPOINT: PASS (2 new reservation(s))`.

**Stop conditions:** as in section 4. No retry of stage D after a dispatched failure.

## 5. Timeline (UTC)

| When | Action |
| --- | --- |
| Now until the migration | **No Groq request.** Every request moves the earliest prune 24 h later |
| 2026-12-11T15:17:07Z | Current evidence expires. Harmless: no Groq request is planned before T8, and T3 renews it |
| 24 h after the H05.3 G3 verification time (private log) | Gemini evidence expires: Gemini refused until renewed; `quota.limit_evidence` counts 5. No effect on Groq |
| 24 h after the last H05.3 reservation ended (private log) | The Gemini rows age out. Run T6 before this time to keep them in the live ledger; after it they stay in the backups only |
| From about 2026-12-11T16:03Z (if T1 shows R = 86,400) | T0–T4. On READY: T5–T8, then the H05.2 stages if authorized |
| Every ~20 h afterwards | Evidence renewal (section 3) |

T0–T3 may be done earlier. T4 then simply reports WAIT, and nothing is written.

## 6. Gemini during H05.2

The readiness checklist of the first version of this plan is superseded by the [H05.3 plan](H05_3_GEMINI_PLAN.md) and its [report](H05_3_VALIDATION_REPORT.md).

- **Every H05.2 registry keeps Gemini disabled,** with its definitions exactly as in the H05.3 registry. `derive` refuses other changes, and `gemini_same` (T3) checks the result.
- **Gemini is not used during H05.2.** Using it later needs a Gemini registry derived from the registry then in use, with renewed evidence, and a restart. One gateway runs one provider: both together is not prepared.
- **Use rule:** Gemini free tier only for the owner's private development with synthetic data, never reachable by other users.

## 7. Execution record (owner-reported, 2026-12-11)

| Step | Result |
| --- | --- |
| T0–T8 | PASS. Local Groq limits migrated to 400 requests and 150,000 tokens per rolling 24 h, under the same identities; Gemini definitions unchanged |
| Stage 0 | 12/12 PASS |
| Stage A: LangGraph multi-turn native tool calling | PASS: 3 requests, 1,109 tokens, checkpoint PASS |
| Stage B: LangChain explicit tool loop | PASS: 2 requests, 583 tokens, checkpoint PASS |
| Stage C: strict structured output | PASS: 1 request, 466 tokens, strict JSON schema validated, checkpoint PASS |
| Stage D: reference worker | First attempt: STOP before dispatch, `ModuleNotFoundError` (`triage_worker` missing from the client folder), 0 requests, 0 reservations. Resumed alone: PASS, 2 requests, 613 tokens, worker status `final`, checkpoint PASS, no diagnostics |
| Total | 8 successful requests, 2,771 tokens; expected local Groq budget left: 392 requests, 147,229 tokens |

**LIVE VALIDATED (owner, 2026-12-11):** LangGraph (`StateGraph`, `ToolNode`, `bind_tools`) multi-turn native tool calling, a LangChain explicit tool loop, strict `json_schema` output without tool history, and the reference worker, all on Groq `openai/gpt-oss-20b`.
