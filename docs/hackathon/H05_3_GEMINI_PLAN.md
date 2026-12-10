# H05.3 — Gemini Operational Readiness

**Status:** PREPARED offline (2026-12-10), then **run by the owner on 2026-12-10**: G0–G8 passed and the 2-request canary succeeded. Results: [H05_3_VALIDATION_REPORT.md](H05_3_VALIDATION_REPORT.md). The text below is the plan as prepared, kept for reference. Every command is owner-operated.

**Owner evidence recorded** (console screenshots reviewed by the owner at about 16:50 UTC on 2026-12-10; the screenshots are private and not in the repository):

| Item | Owner-reported |
| --- | --- |
| Project | Default Gemini Project, created December 1, 2026; one API key |
| Plan | Free Tier; billing not configured; no payment method |
| `gemini-3.5-flash-lite` limits | 15 RPM, 250,000 input TPM, 500 RPD; equal to the registry's three dated Gemini limits |

**Objective:** a second, independently validated provider for private development with synthetic data only. **Scope:**
- the existing M06 Gemini target (`gemini-3.5-flash-lite`), unchanged in identity;
- no new provider or model integration;
- Groq requests, OpenRouter and NVIDIA are out of scope.

## 1. Findings

### 1.1 Model availability and native tool continuation (documentation, checked 2026-12-10)

Google's `ai.google.dev/gemini-api/docs/*` pages redirect to `aistudio.google.com/docs/*`.

| Question | Documented | Consequence |
| --- | --- | --- |
| Is the model available? | [Models](https://aistudio.google.com/docs/models): "Gemini 3.5 Flash-Lite", **Stable**, code `gemini-3.5-flash-lite`; latest update July 2026; no deprecation or shutdown date shown | Use it unchanged. The model id is part of the permanent target pin |
| Tools and thinking | The model page lists function calling and thinking as supported; thinking is on by default (minimal) | Native tool calling applies; the reply carries thought signatures |
| Thought signatures | [Thinking](https://aistudio.google.com/docs/thinking): signatures "are required to maintain reasoning continuity across multi-turn interactions"; with `generateContent` they can sit on `functionCall` parts. **What happens when one is missing is not documented** | The gateway keeps `gemini_signature_policy: required`. Observed offline: a reply whose function call has no signature is refused with 502 `provider_response`. The reservation stays UNKNOWN (charged) and request 2 is never sent |
| Free-tier limits | [Rate limits](https://aistudio.google.com/docs/rate-limits) publishes no free-tier figures for this model and points to AI Studio | The owner's console reading (above) is the evidence |

**Gateway behaviour (code, unchanged):**
- The continuation store is process-local: 1,800 s and 256 entries with the H05 settings.
- A restart, or a task longer than 1,800 s, ends a multi-turn task with 400 `continuation_unavailable`, before dispatch.
- A full store refuses new turns before dispatch; such a refusal is not charged ([agent guide](AGENT_GUIDE.md) section 5).

### 1.2 Terms ([Gemini API terms](https://aistudio.google.com/docs/terms), effective March 23, 2026)

| Term (quoted) | Applies here as | Owner decision |
| --- | --- | --- |
| "You may use only Paid Services when making API Clients available to users in the European Economic Area, Switzerland, or the United Kingdom." | Unpaid (free-tier) Gemini may serve only the owner's own private development and testing. An application through which **any other person**, such as judges, participants or the public, triggers Gemini requests is an API client made available to users. If those users or the owner are in the EEA, Switzerland or the UK, that requires Paid Services, which are out of scope | **Recorded rule: Gemini is never reachable by anyone but the owner.** A hackathon demo that others use runs on Groq, subject to Groq's own terms (not reviewed here), or shows recorded results |
| Unpaid content is used "to provide, improve, and develop Google products"; "human reviewers may read, annotate, and process your API input and output"; "Do not submit sensitive, confidential, or personal information" | Every prompt and tool result is fictional | Synthetic data only, as in every H05 test |
| "for professional or business purposes, not for consumer use"; "You must be 18 years of age or older" | Developer use by the owner | Owner confirms |

These are documentation readings, not legal advice. If the hackathon rules require something else, that is a new review.

### 1.3 Quota pins and Groq independence (code, observed offline)

| Fact | Source | Consequence |
| --- | --- | --- |
| A limit's enforcement fields are pinned only while a reservation references that limit | `quotas/repository.py` | The Gemini limits are referenced by **no** reservation (the H05.1 startup pruned all 24 historical rows). Their capacities can change **now**, while the two Groq rows are active |
| The Groq and Gemini targets share no scope and no limit | fixture; owner check G1 (`providers sharing a quota scope: none`) | A Gemini reservation never references a Groq limit, so it can never hold a Groq pin or delay a Groq prune |
| Retention R = the longest window of all configured limits | `cleanup()` | Gemini's windows (60 s, 86,400 s) leave R at 86,400 s |
| **Every start checks the pins of every enabled limit, of all providers, before pruning** | `cleanup()` → `_definitions()` | **The coupling:** once Gemini rows exist, every later registry must carry Gemini's limits exactly as last used (capacities and evidence). A Groq registry derived from the old Stage D registry would put Gemini back at 20 / 20,000. **The gateway then refuses to start** (`active_limit_modified: <gemini limit>`) and nothing is pruned. Hence the rule in section 3 |
| Expired evidence on a used limit is not a pin change | observed | Tomorrow's Groq maintenance works even after the Gemini evidence has expired |

**Rehearsed offline** in the exact H05 image (synthetic ledgers on Docker volumes; registries built with the tool):

| Scenario | Result |
| --- | --- |
| Today: Gemini registry (240 / 500,000) with 2 active Groq rows, dry run and live pass | Accepted; Groq rows untouched; doctor `quota.agent-gemini` OK |
| Tomorrow: Groq rows 25.5 h old, Gemini canary rows 23.5 h old, Gemini evidence expired; Groq registries derived **from the Stage D registry** | Gateway start refused (`active_limit_modified: owner-gemini-requests`), doctor refuses `agent-groq`; nothing pruned |
| The same, Groq registries derived **from the Gemini registry** | Groq rows pruned, Gemini rows kept; doctor OK with 400 / 150,000 and with JSON |

The same timeline also runs as a test on the real quota repository with a controlled clock (`tests/integration/test_h05_3_gemini.py`).

### 1.4 Local limits: one deviation from the proposal

| Limit (Gemini project scope) | Now | Proposed | **Prepared** |
| --- | --- | --- | --- |
| Local requests, rolling 24 h | 20 | 300 | **240** |
| Local tokens, rolling 24 h | 20,000 | 500,000 | 500,000 (an operator safety budget; Gemini has no daily token quota) |
| Provider mirrors: 15 / 60 s, 250,000 input tokens / 60 s, 500 / 24 h | unchanged | unchanged | unchanged, evidence renewed |

**Why 240 and not 300:**
- The continuation store holds 256 entries for 1,800 s. Agent guide section 5 requires at most 240 Gemini requests per continuation lifetime (256 − 16).
- The M06 target's scope set is pinned permanently, so the guard scope of the H03 example cannot be added.
- The 24 h request limit is therefore the guard, and the tool refuses more than 240.
- With 300, a burst at 15 RPM could fill the store within about 17 minutes. Active tasks would then be refused mid-task (before dispatch, not charged).

**Alternative, needing a separate decision:** a new guard limit (240 per 1,860 s) in the existing Gemini scope. That is possible only while the scope is unused, so before G7.

## 2. Owner commands (one terminal; zsh or bash; stop at the first unexpected result)

**Tools (all tracked, offline-tested):**
- [`scripts/h05_registry.py`](../../scripts/h05_registry.py): `show`, `derive` and `binding`;
- [`canary_first.py`](../../tests/container_rehearsal/canary_first.py) with its pause;
- [`h05_2_checkpoint.py`](../../tests/container_rehearsal/h05_2_checkpoint.py), which also reads canary output.

**G0. Variables, source registry, functions**

```sh
cd "$(git rev-parse --show-toplevel)" && umask 077
IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
VOL=zcgw-owner-ledger
ls -d "$HOME"/zcgw-private/h05-registry-* | sed "s|$HOME|~|"     # candidates
REG_DIR="$HOME/zcgw-private/h05-registry-STAGE-D-STAMP"            # the registry in use (H05.1)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
RUN_DIR="$HOME/zcgw-private/h05-3-$STAMP"; mkdir -m 700 "$RUN_DIR"
read -rs ZEROCOST_GATEWAY_API_KEY && export ZEROCOST_GATEWAY_API_KEY
docker ps -a --format '{{.Names}}' | grep -E '^zcgw-h05-' && echo "STOP: stop and remove these containers first" || echo "OK: no H05 container"
```

Then paste the three functions exactly as written (the same as in the [H05.2 plan](H05_2_PLAN.md)):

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
```

**G1. Read-only inspection**

```sh
.venv-local/bin/python scripts/h05_registry.py show "$REG_DIR/registry.yaml" | tee "$RUN_DIR/g1-show.txt"
ledger recent --hash-ids --count 50 > "$RUN_DIR/g1-recent.json"
python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); print(len(r), "reservations | states:", sorted({x["state"] for x in r}), "| slots held:", sum(x["holding_concurrency_slot"] for x in r))' "$RUN_DIR/g1-recent.json"
```

**Expected:**
- `limits: 15 | retention R seconds: 86400 | non-rolling windows: 0`;
- `providers sharing a quota scope: none`;
- `paid fallback enabled: False`;
- the Gemini target with `model=gemini-3.5-flash-lite` and `enabled=False`;
- its three dated limits at 15 / 60 s, 250000 / 60 s and 500 / 86400 s;
- its two undated local limits at 20 and 20000 / 86400 s;
- `2 reservations | states: ['COMMITTED'] | slots held: 0` (the H05.1 Groq rows).

**Stop if:**
- two providers share a scope;
- R is not 86400;
- the Gemini model or limits differ.

**G2. Credential binding (local; nothing is printed or sent)**

```sh
read -rs ZC_GEMINI_KEY && export ZC_GEMINI_KEY
env -i PATH=/usr/bin:/bin ZC_GEMINI_KEY="$ZC_GEMINI_KEY" .venv-local/bin/python scripts/h05_registry.py binding "$REG_DIR/registry.yaml" --provider gemini
```

At the hidden prompt, type the last four characters of the key as AI Studio shows it, for the Default Gemini Project.

**Expected:** `{"key_format": "authorization", "matches_console_suffix": true, "note": "format is a heuristic, not proof of provider authentication", "provider_key_shape": true, "set": true, "variable": "ZC_GEMINI_KEY"}` and exit code 0. A key created before 2026-05-28 may show `"key_format": "standard"` instead; both are accepted.

Since 2026-05-28, AI Studio creates authorization keys by default (`AQ.` followed by URL-safe characters). Older standard keys start with `AIza` and have 39 characters. Google documents neither format, so the check is a heuristic and proves nothing about authentication: only a provider request does. The gateway itself checks no key format: it passes the key unchanged in the `x-goog-api-key` header of the native `generateContent` request, never in the URL or an `Authorization` header (tested offline with fake keys of both formats).

This binds the key in your shell to the one key of the free-tier project, and the registry's credential to that variable. No identifier or key character is printed.

**G3. Console re-check (time V) and the Gemini-only registry**

Re-open the AI Studio project, billing and rate-limit pages; note the exact UTC second V. If the 16:50 reading is used, its evidence expires 24 h later.

```sh
GEMINI_VERIFIED_AT="2026-12-10THH:MM:SS+00:00"           # V
REG_GEMINI="$HOME/zcgw-private/h05-registry-$STAMP-gemini"; mkdir -m 700 "$REG_GEMINI"
env -i PATH=/usr/bin:/bin PAYMENT_METHOD=none VERIFIED_AT="$GEMINI_VERIFIED_AT" \
  LIMITS_REFERENCE="private-gemini-console-limits-$(date -u +%Y%m%d)" \
  .venv-local/bin/python scripts/h05_registry.py derive "$REG_DIR/registry.yaml" "$REG_GEMINI/registry.yaml" \
  --provider gemini --requests 240 --tokens 500000
.venv-local/bin/python scripts/h05_registry.py show "$REG_GEMINI/registry.yaml" | grep -E 'target|sharing|fallback'
```

**Expected:**
- `alias: agent-gemini`;
- evidence `V -> V + 24 h`;
- `dated_limits_renewed: 3`;
- `local_capacities_changed: [('REQUESTS', 20, 240), ('TOKENS', 20000, 500000)]`;
- `maximum_output_tokens: 256 -> 1024` (or `1024 -> 1024`);
- capabilities `text_generation`, `tool_calling`, `tool_history`;
- `... UNCHANGED`;
- `show`: only the Gemini target enabled, `signature_policy=required`.

**The tool refuses**, writing nothing:
- more than 240 requests;
- JSON for Gemini;
- a V that is not later than the current evidence;
- any change to another provider's limits, evidence or model;
- any change to a scope, target identity or credential identity;
- an output the gateway schema rejects.

**G4. Dry run on a copy (the volume is not written)**

```sh
gateway_pass "$REG_GEMINI" "$REG_GEMINI" copy 2>&1 | tee "$RUN_DIR/g4-dry-run.txt"
```

**Expected:**
- `reservations before:` and `after:` both `2 ['COMMITTED'] {'<groq scope>': 2}` (nothing pruned; Groq untouched);
- doctor: `evidence.agent-gemini` OK until `V + 24 h`, `quota.agent-gemini` OK, `quota.reservations` OK;
- `quota.limit_evidence` ERROR with **2** not current (the OpenRouter limits). After 2026-12-11T15:17:07Z it is 6: Groq's four expire as well, which is harmless.

**Stop if:** `quota.agent-gemini` is refused, or the gateway does not start.

**G5. Backup before the gateway writes**

```sh
docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data:ro -v "$RUN_DIR":/backup \
  --entrypoint python "$IMAGE" - snapshot /app/data/quotas.sqlite3 "/backup/quotas-pre-gemini-$STAMP.backup" \
  < scripts/ledger_inventory.py
( cd "$RUN_DIR" && shasum -a 256 "quotas-pre-gemini-$STAMP.backup" > "quotas-pre-gemini-$STAMP.backup.sha256" )
```

**Expected:** `"source_unchanged": true`, `"snapshot_integrity": "ok"`.

**G6. Gemini-only gateway, stage 0 and budget**

No Groq key is passed:

```sh
docker network create --label org.zerocost.h05=gemini zcgw-h05-net
docker run -d --name zcgw-h05-gw --network zcgw-h05-net \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --memory 768m --pids-limit 256 --cpus 2 \
  -v "$VOL":/app/data -v "$REG_GEMINI":/app/config:ro \
  -e ZEROCOST_GATEWAY_API_KEY -e ZC_GEMINI_KEY \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
  "$IMAGE" python -m zerocost_gateway.local_server
sleep 5; docker logs zcgw-h05-gw 2>&1 | tail -20   # startup only; must show no error
docker port zcgw-h05-gw                      # must print nothing
docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status | python3 -c '
import json,sys; d=json.load(sys.stdin)
for m in d["models"]: print(m["target_id"], [(l["metric"], l["capacity"], l["remaining"]) for l in m["limits"]])'
```

**Expected:** `agent-gemini` only, with REQUESTS 240, TOKENS 500000 and the three mirrors 15, 250000, 500, all at full remaining.

Then stage 0 as in the H05.0 report, section 9.4: the client image, `$CLIENT_DIR` and `client()`, with `H05_EXPECTED_ALIASES=agent-gemini`. It must end `SUMMARY: PASS` and leave 0 reservations.

**G7. Canary: 2 requests, with a ledger checkpoint between them (needs owner authorization)**

Terminal 1:

```sh
export H05_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY"
ledger recent --count 50 > "$RUN_DIR/gemini-before.json"
client -i -e H05_GATEWAY_KEY "$CLIENT_IMAGE" \
  python /opt/rehearsal/canary_first.py agent-gemini --pause-before-request-2 | tee "$RUN_DIR/canary-gemini.jsonl"
```

The client sends request 1, which offers one tool. It prints one line and waits.

**Terminal 2, at the pause:** set `IMAGE`, `VOL` and `RUN_DIR` to the same values and paste `ledger()`. Then run:

```sh
ledger recent --count 50 > "$RUN_DIR/gemini-after-1.json"
python3 tests/container_rehearsal/h05_2_checkpoint.py "$RUN_DIR/canary-gemini.jsonl" "$RUN_DIR/gemini-before.json" "$RUN_DIR/gemini-after-1.json"
```

**Continue only on `CHECKPOINT: PASS (1 new reservation(s))`:** type `CONTINUE` in terminal 1. Anything else stops the canary, and request 2 is never sent. After request 2:

```sh
ledger recent --count 50 > "$RUN_DIR/gemini-after-2.json"
python3 tests/container_rehearsal/h05_2_checkpoint.py "$RUN_DIR/canary-gemini.jsonl" "$RUN_DIR/gemini-before.json" "$RUN_DIR/gemini-after-2.json"
docker logs --since 10m zcgw-h05-gw 2>&1 | grep -iE 'error|denied|unknown|warning|continuation' || echo "no diagnostics"
```

**Expected:**
- request 1: 200, `tool_calls`, one valid `lookup_record` call, `model` `agent-gemini`, usage present;
- request 2: 200, `stop`, final answer, no tool call;
- `CHECKPOINT: PASS (2 new reservation(s))`;
- both reservations COMMITTED, on Gemini limits only.

**Stop conditions** (no retry, no fallback):
- any non-200 status, including 502 `provider_response` (for example a reply without a thought signature: UNKNOWN, charged);
- `continuation_unavailable`;
- `finish_reason` `length`;
- a checkpoint STOP;
- any console change.

**G8. Close**

```sh
docker stop zcgw-h05-gw && docker rm zcgw-h05-gw && docker network rm zcgw-h05-net
unset ZC_GEMINI_KEY
docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data:ro -v "$RUN_DIR":/backup \
  --entrypoint python "$IMAGE" - snapshot /app/data/quotas.sqlite3 "/backup/quotas-post-gemini-$STAMP.backup" \
  < scripts/ledger_inventory.py
```

Then check AI Studio usage for the project: exactly 2 requests, no charge.

## 3. Consequences for tomorrow's Groq migration (H05.2 plan)

**Gemini activity cannot delay it,** provided one rule is kept:

> **Always derive the next registry from the registry last used by the gateway.**

After G6, that is `$REG_GEMINI`, so the H05.2 T3 source becomes `REG_DIR="$REG_GEMINI"`.

**Changes in the H05.2 plan:**
- T1 and T4 expect the Gemini rows next to the Groq rows. T4 and T6 must leave **0 Groq** rows and keep the Gemini rows, which are younger than 24 h.
- The Groq registries keep Gemini's definitions (240 / 500,000 and the renewed evidence), with Gemini disabled.
- After V + 24 h, the Gemini evidence expires: `quota.limit_evidence` then counts Gemini's 3 limits, and Gemini is refused until it is renewed. That does not affect Groq.

**Using the Stage D registry by mistake fails safe:**
- the maintenance start refuses to start (`active_limit_modified`);
- the T4 dry run shows it before the volume is touched.

**Both providers in one gateway** is not prepared. It would be a registry with both targets enabled, derived in turn from the registry in use, and needs a separate review.

## 4. Offline validation (2026-12-10, synthetic only)

| Check | Result |
| --- | --- |
| `tests/integration/test_h05_3_gemini.py` (11 tests; 25 after the credential format correction) | PASS |
| Gemini registry derivation | Gemini-only; capabilities, signature policy and output cap set; every other definition unchanged. Refusals checked: 300 requests, JSON for Gemini, bad times, foreign model, tampered limits or identities |
| Canary: real gateway, derived registry, real `canary_first.py` with its pause | 2 PASS. The checkpoint at the pause passes with 1 reservation and at the end with 2. The second request carried the thought signature. Only Gemini limits used |
| Missing signature | 502 `provider_response`, UNKNOWN, request 2 not sent |
| Groq independence: real repository with a controlled clock, and the exact H05 image on Docker volumes | As in section 1.3 |
| `show` and `binding` | No identifier, variable value or key character printed |
| Credential format correction (fake keys only) | `binding` recognizes standard (`AIza`) and authorization (`AQ.`) keys and rejects other shapes; suffix check unchanged. The real `resolve_secret` and native adapter send both formats unchanged in `x-goog-api-key`; the key appears in no reply, error or log, also on a 401 |

## 5. Blockers and owner decisions

1. **The 240 / 300 decision** (section 1.4): approve 240, or authorize the guard-limit alternative before G7.
2. **The terms rule** (section 1.2): confirm that Gemini stays reachable only by the owner, with synthetic data.
3. **Authorization** of G0–G6 (registry and start) and, separately, of the G7 canary (2 requests).
4. **G1 must confirm** on the real registry: no shared scope, R = 86,400 s, and Gemini limits equal to the console.
5. **Authorization keys:** that the provider accepts the owner's `AQ.` key on `generateContent` is verified only by the first live request. Google does not say whether these keys work on its OpenAI-compatible endpoint; the Gemini target with a signature policy does not use it.
6. **Undocumented provider behaviour:** a missing signature fails closed in the gateway, but the provider's own behaviour is unknown. One of the 2 requests could end UNKNOWN.
