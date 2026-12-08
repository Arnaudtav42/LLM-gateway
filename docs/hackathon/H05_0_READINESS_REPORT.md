# H05.0 — Live Campaign Operational Readiness

**Status: offline preparation APPROVED** (owner, 2026-12-08). **Owner-operated prerequisites PENDING.** Live readiness is **not** validated until they pass.

**Owner decisions (2026-12-08):**
- `m06v-smoke` is the candidate authoritative ledger; `m06v-routing` stays a read-only archive. The two are never merged.
- Overlapping historical usage is accounted for.
- Existing limit ids are reused where their quota domains and enforcement semantics match.
- The named-volume migration (section 7) runs only after the inventory is approved.
- Unverified capabilities stay disabled, including Groq structured outputs after tool history and OpenRouter Flint tool calling.
- Billing stays disabled. NVIDIA integration stays deferred.
- **Gemini:** private developer testing may be considered, subject to current provider terms. Gemini free inference is never exposed to third-party users. A public or shared deployment needs a separate review of the regional Paid Services restriction.

| | |
| --- | --- |
| Date | 2026-12-08 |
| Branch | `hackathon-readiness` (base: H04.1 commit `a12294b`) |
| Authorization | H05.0, 2026-12-08 |
| Scope | Preparation only: offline checks with synthetic data, public documentation review, and owner-run commands. No live inference. |

**What H05.0 did not do:**
- no live inference;
- no credential access;
- no access to, copy of or migration of the owner databases;
- no change to private configuration;
- no quota reset and no UNKNOWN refund;
- no new provider integration and no production code change;
- no push, merge, tag or release. The preparation work was committed locally on owner authorization: `docs(h05.0): prepare owner-operated live validation`.

Every owner command below is **NOT EXECUTED**.

## Summary

### Completed checks (offline, synthetic data, observed)

| # | Check | Result |
| --- | --- | --- |
| 1 | H04.1 marked VALIDATED and committed locally (`a12294b`), after the blocking gates | PASS |
| 2 | H05 runtime image identified by full ID. Source byte-identical to `a12294b`. No rehearsal hooks | PASS |
| 3 | Connected-network isolation: egress bridge, loopback-only bind, shared namespace, no published port, unrelated containers refused | PASS |
| 4 | Exact Groq model `groq/openai/gpt-oss-20b`: A1 check in the exact image, synthetic transport | PASS (offline only) |
| 5 | Provider documentation read on 2026-12-08 (public facts only) | Done. Gaps are listed in section 5 |
| 6 | Read-only ledger inventory tool: written, unit-tested, and smoke-tested on the host's Python 3.9 | PASS (synthetic) |
| 7 | Named-volume migration commands rehearsed end to end on a synthetic ledger with the exact image | PASS (synthetic) |
| 9 | First-canary client: written and tested against an in-memory transport (no socket) | PASS (offline) |
| — | Full test suite, Ruff, container rehearsal re-run, privacy and credential scans | Section 11 |

### Pending owner actions (each NOT EXECUTED; each needs its own owner authorization)

| Step | Action | Section |
| --- | --- | --- |
| O1 | Review this report | — |
| O2 | Read-only inventory of every historical ledger, and the overlap decision | 6 |
| O3 | Migrate the authoritative ledger into one named volume | 7 |
| O4 | Renew provider and billing evidence on the day of the canary | 5, 8 |
| O5 | Prepare the private H05 registry | 8, 9.2 |
| O6 | Stage 0 with the real registry and real keys, with no inference | 9.4 |
| O7 | First live canary, at most 4 requests: Groq exchange, review, then Gemini exchange | 9.5–9.7 |

## 1. H04.1 consolidation commit

The owner approved H04.1 on 2026-12-08, within its offline validation scope. `CLAUDE.md` and `docs/ROADMAP.md` record H04.1 as VALIDATED and H05.0 as IN_PROGRESS.

**Commit:** `a12294b` `fix(h04.1): release reservations on proven pre-dispatch rejection`, on `hackathon-readiness`. It is local only: not pushed or merged.

These ran before the commit, chained with `&&`:

| Gate | Result |
| --- | --- |
| Blocking privacy gate on staged content (no personal name, e-mail or home path) | PASS |
| Staged credential scan (gitleaks, pinned digest) | PASS: only the known, accepted `curl-auth-header` example in `docs/milestones/M07_1_VALIDATION_REPORT.md:183` |
| `git diff --cached --check` | PASS |
| `ruff check .` and `ruff format --check .` | PASS (208 files) |
| `pytest`, all locked groups | PASS: 1506 passed |

H04.1's documented limitations still apply:
- there is no dedicated container-level F1 scenario;
- no new live capability was validated;
- residual image vulnerabilities remain.

The connected-network gap that H04.1 left open is closed offline in section 3.

## 2. Exact runtime image identity

**The H05 image is the H04.1-validated image. It was not rebuilt.**

| Property | Value (observed 2026-12-08) |
| --- | --- |
| Image ID | `sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934` |
| Local tags | `zcgw-h041:rehearsal`, `zerocost-gateway-validation:zcgw-validate-20261208113822-86601` |
| Platform | linux/arm64 |
| Created | 2026-12-08T10:37:35Z |
| User | `gateway` (uid 10001, gid 999) |
| Python | 3.12.16 |
| `ssl` OpenSSL | 3.5.10 |
| cryptography | 51.0.1 (bundled OpenSSL 4.1.1) |
| SQLite | 3.46.1 |
| LiteLLM | 1.111.1 |
| Distributions | 69 |
| Label `org.zerocost.validation` | `zcgw-validate-20261208113822-86601` |
| Default command | `uvicorn zerocost_gateway.main:app --host 0.0.0.0 --port 8000` |

**Source identity.** All 59 package files under `/app/src/zerocost_gateway` match the committed `src/zerocost_gateway` at `a12294b` byte for byte (SHA-256).

**No rehearsal hooks in the image:**
- no `org.zerocost.h04.instrumented` label;
- no `/opt/rehearsal` directory;
- `synthetic_server` is not importable.

**Selection safeguards for H05:**
1. **Select the image by full ID only, never by tag.** Several older gateway images remain on this machine, including:
   - `zcgw-h04:rehearsal` (`80c9e126…`), which predates the F1 fix;
   - `zerocost-gateway-validation` (`4d01b47b…`);
   - `zerocost-gateway-rc:m09-2`, `zcgw-m092-qs-gateway`;
   - `zerocost-gateway-audit:m09-1`, `m09-1b`, `m09-1c`.

   The H04 instrumented image is built on top of a production image and carries `org.zerocost.h04.instrumented`. The rehearsal script removes it at the end of every run.
2. **Override the default command** with `python -m zerocost_gateway.local_server`. That command binds to 127.0.0.1 and checks the runtime. The default `uvicorn` command binds to `0.0.0.0` and must never be used for H05.
3. **Run this check before every gateway start.** It must print `OK`:
   ```sh
   IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
   test "$(docker image inspect -f '{{.Id}}' "$IMAGE")" = "$IMAGE" &&
   test -z "$(docker image inspect -f '{{index .Config.Labels "org.zerocost.h04.instrumented"}}' "$IMAGE")" &&
   docker run --rm --network none --entrypoint sh "$IMAGE" -c 'test ! -e /opt/rehearsal' &&
   echo OK
   ```

## 3. Connected-network isolation results

**Script:** new [`tests/container_rehearsal/connected_isolation.sh`](../../tests/container_rehearsal/connected_isolation.sh). Run it with `IMAGE=zcgw-h041:rehearsal sh tests/container_rehearsal/connected_isolation.sh OUT`.

**Setup.** Synthetic sentinel credentials, a synthetic registry, and a fresh labelled volume. Everything is removed at exit. No inference request is sent.

**The gateway runs with:**
- `python -m zerocost_gateway.local_server`;
- a read-only root, `--cap-drop ALL`, `no-new-privileges`, and memory and process limits;
- `ZEROCOST_PAID_FALLBACK_ENABLED=false`;
- a user-defined **non-internal** bridge network (`Internal=false`) with a default route, so it has real internet egress;
- no published port.

**The script refuses an image carrying the instrumented label.**

| Requirement | Evidence | Result |
| --- | --- | --- |
| Gateway binds only to 127.0.0.1 | Listeners in the namespace: `127.0.0.1:8000`, plus Docker's embedded DNS resolver on `127.0.0.11:<random port>`; no IPv6 listener. The check now requires port 8000 on 127.0.0.1 only, any other listener on 127.0.0.11 only, and no tcp6 | PASS |
| Trusted client shares the namespace | The client runs with `--network container:<gateway>` and reaches `127.0.0.1:8000`; `/health` returns 200 | PASS |
| No host port published | `docker port` is empty; `HostConfig.PortBindings` is `{}` | PASS |
| An unrelated container cannot reach the gateway by its network address | Same network to the gateway's IP on port 8000: `ConnectionRefusedError`. Same network to its own loopback: `ConnectionRefusedError`. Default bridge to the gateway's IP: `TimeoutError`. Control from inside the namespace to `127.0.0.1:8000`: connected | PASS |
| Authentication is mandatory | 401 for: a missing key, an invalid key, the `Basic` scheme, and a completion without a valid key | PASS |
| Forwarded headers do not bypass the loopback policy | With `X-Forwarded-For: 127.0.0.1`, `/v1/models` returns an empty list. Owner-attested aliases are listed only for the direct loopback request | PASS |
| Over-cap request refused before dispatch | `max_tokens` 4096 → 403 `zero_cost_policy` | PASS |
| Client cannot see credentials or the quota directory | The client has no `ZC_*` or `ZEROCOST_*` variable, no `/app/data` or `/app/config`, and cannot read the gateway's process environment (separate PID namespace) | PASS |
| No inference, no secret leak | Ledger: 0 reservations, `integrity_check` ok, WAL, `user_version` 4. Sentinel values found in outputs: 0. No leftover container, network or volume | PASS |

**Trust consequence.** A client in the gateway's namespace also shares the gateway's **internet egress**. The trusted client must therefore be trusted code: the client image, the fictional tools, and `canary_first.py`.

**Change to `client_checks.py` in H05.0:**
- the alias list for stage 0 is configurable (`H05_EXPECTED_ALIASES`);
- the process-environment check now looks for any `ZC_` or `ZEROCOST_` name, which also covers the live credential names. Before, it looked for the rehearsal prefix only.

The connected-isolation run was repeated after this change: PASS, with the same results.

## 4. Groq exact-model compatibility results

**Script:** new [`tests/container_rehearsal/a1_model_check.py`](../../tests/container_rehearsal/a1_model_check.py). It runs in the exact image with `--network none` and a read-only root. A synthetic transport captures the outbound request; nothing leaves the container.

```sh
docker run --rm -i --network none --read-only --tmpfs /tmp --cap-drop ALL \
  --security-opt no-new-privileges --entrypoint python "$IMAGE" - groq/openai/gpt-oss-20b \
  < tests/container_rehearsal/a1_model_check.py
```

**Locked LiteLLM behaviour.** LiteLLM 1.111.1 reports `supports_response_schema` True and `supports_function_calling` True for this model.

| Case | `response_format` preserved | `strict` preserved | Nested schema not weakened | No forced `json_tool_call` | Tools exact | Outbound contract authorized |
| --- | --- | --- | --- | --- | --- | --- |
| Strict nested `json_schema` | PASS | PASS | PASS | PASS | PASS | PASS |
| `json_schema` after tool history | PASS | PASS | PASS | PASS | PASS | PASS |
| `json_object` | PASS | PASS | PASS | PASS | PASS | PASS |
| Tool round | PASS | PASS | PASS | PASS | PASS | PASS |

Result: `A1 RESULT: PASS`. The outbound request passes `authorize_outbound`, the H04.1 preflight that checks byte-identity through digests.

**Limits of this result:**
- It shows that the **gateway and its locked LiteLLM** send the request unchanged. It does **not** show that Groq accepts it.
- Groq's structured-outputs page says: "Streaming and tool use are not currently supported with Structured Outputs" (section 5.1). Live behaviour of `json_schema` after tool history is therefore uncertain.
- `json_output`, `json_schema_output` and `json_after_tool_history` stay **undeclared** in the registry. They are not needed for the first canary.

## 5. Current provider verification checklist

### 5.0 Method

**Sources.** Official pages, read on 2026-12-08. Short quotes; figures as published.

**Two kinds of evidence:**
- **Public (P):** what the documentation says.
- **Owner account (O):** what only the owner's console shows. Never assumed here.

Historical availability and quotas (M06, 2026-12-03/04) are **not** relied on.

**Status values:**
- *documented*: the page states it;
- *gap*: the page does not state it, or is ambiguous;
- *owner*: the owner must verify it in the console.

### 5.1 Groq: `openai/gpt-oss-20b` (gateway ID `groq/openai/gpt-oss-20b`)

| Item | Public documentation (P) | Status | Owner verification (O) |
| --- | --- | --- | --- |
| Availability | In the **Production Models** table of [models](https://console.groq.com/docs/models). [Model page](https://console.groq.com/docs/model/openai/gpt-oss-20b): context window 131,072, max output 65,536. No deprecation notice or date | documented | Model listed for the owner's organization on the day |
| Free-tier eligibility | The [billing FAQ](https://console.groq.com/docs/billing-faqs) describes upgrading from Free to Developer by adding a payment method. It does not define what the free tier includes | gap | Console plan shows **Free**; no payment method on file |
| Rate limits | The [rate-limits](https://console.groq.com/docs/rate-limits) table row for this model: RPM 30, RPD 1K, TPM 8K, TPD 200K. **Ambiguous:** the fetched text did not show which plan tab the row belongs to. The [models](https://console.groq.com/docs/models) page lists 250K TPM and 1K RPM under "Developer plan". Limits apply per organization | **gap** | Read the organization's own limits in the console (Settings → Limits). Configure local limits at or below them |
| Tool calling | [Tool use](https://console.groq.com/docs/tool-use) table: local and remote tool use "Yes"; **parallel tool use "No"**; JSON mode "Yes" | documented | — |
| Structured outputs | [Structured outputs](https://console.groq.com/docs/structured-outputs): the model is in the strict-mode table (constrained decoding). Strict requires every field to be required and `additionalProperties: false`. `json_object` supported. "Streaming and tool use are not currently supported with Structured Outputs." Parts of this page were summarized, not quoted | documented, with a caveat | — |
| Pricing (paid tier, for reference only) | $0.17 input and $0.36 output per 1M tokens; cached input $0.09 | documented | Confirm that no charge accrues: plan Free, usage cost $0 |
| Billing | "We only bill you once your usage has reached at least $0.50." Upgrading needs a payment method. Promotional credits may be granted at hackathons | documented | No payment method and no credits that would move the account to a paid plan; record `account_plan` and `payment_method` |

**Consequences for H05:**
- Declare **no** parallel tool calls for Groq. The canary uses one tool call per round.
- Keep the structured-output capabilities undeclared until a stage-3 review.
- The rate-limit gap must be closed from the console before any local limit is set.

### 5.2 Gemini: `gemini-3.5-flash-lite`

Google's `ai.google.dev/gemini-api/docs/*` URLs now redirect (HTTP 301) to the same page names under `aistudio.google.com/docs/`.

| Item | Public documentation (P) | Status | Owner verification (O) |
| --- | --- | --- | --- |
| Availability | [Models](https://aistudio.google.com/docs/models) lists "Gemini 3.5 Flash-Lite" as **Stable**, code `gemini-3.5-flash-lite`. [Model page](https://aistudio.google.com/docs/models/gemini-3.5-flash-lite): input limit 1,048,576 tokens, output limit 65,536; latest update July 2026. No shutdown date | documented | Model available to the owner's project |
| Free-tier eligibility | Model page, Standard tab: input and output (including thinking tokens) "Free of charge" on the free tier. Paid: $0.30 input, $2.50 output per 1M | documented | The project's API key belongs to a project **without** an active Cloud Billing account. "Paid" applies only to projects with active billing ([terms](https://aistudio.google.com/docs/terms)) |
| Rate limits | [Rate limits](https://aistudio.google.com/docs/rate-limits): per **project**, not per key; RPD resets at midnight Pacific time. **No free-tier RPM, TPM or RPD figures for this model are published**: the page points to the project's AI Studio rate-limit view | **gap** | Read the project's limits in AI Studio. Configure local limits at or below them |
| Native continuation (thought signatures) | [Thinking](https://aistudio.google.com/docs/thinking): thought signatures "are required to maintain reasoning continuity across multi-turn interactions". In stateless mode, clients "MUST always resend all `thought` blocks exactly as they were received". With `generateContent`, signatures can sit on `functionCall` parts. Thinking is on for this model (minimal by default). What happens when a signature is missing is **not** documented | documented; failure mode is a gap | — The gateway keeps `gemini_signature_policy: required` and its continuation store, unchanged |
| Function calling | Model page: "Function calling: supported". Parallel function calling is described in general terms, not confirmed for this model | documented; parallel is a gap | — The canary uses one call per round |
| Data handling | [Terms](https://aistudio.google.com/docs/terms) (effective 2026-03-23), unpaid services: content is used "to provide, improve, and develop Google products", and "human reviewers may read, annotate, and process your API input and output". "Do not submit sensitive, confidential, or personal information." **EEA, Switzerland and UK:** "You may use only Paid Services when making API Clients available to users" there | documented | **Owner decision:** H05 prompts and tool results must be fictional (the canary's are). The owner must decide whether the hackathon use "makes API Clients available to users" in the EEA, Switzerland or the UK. If yes, the free tier is not permitted, and H05 must not use Gemini (paid use is out of scope) |

### 5.3 OpenRouter (stage 7 only; not part of the first canary)

| Item | Public documentation (P) | Status | Owner verification (O) |
| --- | --- | --- | --- |
| Free-model limits | [Limits](https://openrouter.ai/docs/api-reference/limits): 20 requests per minute. 50 per day with less than 10 credits purchased (all time), 1000 per day with at least 10. A 429 is returned above the limit. Whether failed requests count toward free-model limits is **not stated** | documented; failed-request counting is a gap | Credits purchased (all-time tier); `free_model_daily_requests` from the key status in the console |
| `recursive/flint-v1.1:free` | [Endpoints](https://openrouter.ai/api/v1/models/recursive/flint-v1.1:free/endpoints): one endpoint, provider Recursive, tag `recursive/bf16`; prompt and completion price `"0"`; context 262,144. `supported_parameters` includes `tools` and `response_format` but **not `tool_choice`**, while `supports_tool_choice` reports every mode as true | documented, inconsistent | Same check on the day |
| `nvidia/nemotron-3.5-lightning:free` | Lists `tools` and `tool_choice`, price `"0"`, tag `nvidia/nvfp4`. **Deferred:** Nemotron and NIM stay out of scope until after the hackathon | not used | — |
| Endpoint-specific parameters | [Provider routing](https://openrouter.ai/docs/features/provider-routing): `require_parameters: true` routes only to providers that support every parameter in the request. `allow_fallbacks: false` without `order` uses only the top-ranked provider. `only` restricts the provider list. `max_price` blocks a request when no price is available | documented | — |
| Zero pricing | Per-endpoint `pricing` must be `"0"` for prompt and completion | documented | Activity page shows $0. `byok_disabled`. No paid credits used for the free model |

**Consequence:** stage 7 stays **ineligible**. M06 observed a refusal when `tool_choice` was absent from `supported_parameters`, and Flint still lacks it. The only free model that lists both is deferred.

### 5.4 Missing public evidence (must come from the owner's console, or the stage is not run)

1. Groq free-plan limits for `openai/gpt-oss-20b`: the public table is ambiguous.
2. Gemini free-tier RPM, TPM and RPD for `gemini-3.5-flash-lite`: not published as a table.
3. Gemini: behaviour when a thought signature is missing; parallel function calling for this exact model.
4. OpenRouter: whether failed requests count toward free-model limits.
5. The Gemini EEA, Switzerland and UK condition: an owner decision, not a documentation fact.

## 6. Owner-operated ledger inventory commands

### 6.1 What the repository already records about these ledgers (owner-reported; not inspected in H05.0)

From [M06 report](../milestones/M06_VALIDATION_REPORT.md) sections 10.3 and 28.2:

| Ledger | Role | Recorded state |
| --- | --- | --- |
| `data/m06v-smoke.sqlite3` | Main M06 campaign ledger | Migrated v3 → v4 on 2026-12-04: integrity ok, pin formats `[(2, 15)]`, `COMMITTED` 14, `UNKNOWN` 10. Confirmed 1754 tokens; 7636 reserved tokens in UNKNOWN. Local budgets after renewal: Groq 10/20 requests, Gemini 13/20, OpenRouter 13/20 |
| `data/m06v-routing.sqlite3` | Test D3 fixture: a separate registry copy (`config/gateway.routing.local.yaml`, made with `cp -n` from the main registry) and a separate database | Archived at **v3**. `COMMITTED` 2 (Groq 126 tokens, Gemini 13 tokens), `UNKNOWN` 0, 139 confirmed tokens. Used the **same** Groq and Gemini targets as the main registry |
| `data/*.pre-m062-*.sqlite3` | Backups of both ledgers taken before the M06.2 migration | **Copies**: they share reservations with their sources and are not extra consumption |

**Known overlap.** The routing ledger recorded 2 real requests on the **same provider accounts** as the smoke ledger, during the same campaign. The smoke ledger alone does **not** represent all historical consumption: 16 COMMITTED in total, not 14.

### 6.2 Tool

New [`scripts/ledger_inventory.py`](../../scripts/ledger_inventory.py). It uses only the standard library and runs with the host's `python3` (3.9 or later) or inside the image. Tests: [`tests/unit/test_ledger_inventory_h050.py`](../../tests/unit/test_ledger_inventory_h050.py).

| Subcommand | What it does |
| --- | --- |
| `snapshot SOURCE DEST` | **Never opens the source with SQLite.** Copies the source and any `-wal`/`-shm`/`-journal` byte for byte into a private temporary directory. Refuses if the source's SHA-256 changed during the copy (a writer is still running). Then writes one self-contained snapshot with the SQLite backup API: new file, 0600, never overwritten. Prints `source_unchanged` and the snapshot's SHA-256 and integrity |
| `inventory SNAPSHOT [--hash-ids] [--stable]` | Opens the snapshot with `mode=ro` and `query_only`. Prints one JSON document (fields below) |
| `compare A B` | Counts the reservation ids, request ids, limit ids, scope ids and target ids the two snapshots share. Prints counts only |
| `recent SNAPSHOT --count N` | The latest N reservations by ordinal, for the canary (section 9) |

**Fields of the `inventory` document:**
- `integrity_check`, foreign-key violations, `user_version`, `application_id`, and the row count of every table;
- `metadata_last_time`;
- **fingerprints:**
  - per limit: the first 16 characters of the definition signature and of the enforcement pin, and the pin format;
  - evidence `verified_at` and `expires_at`, and a hash of the evidence reference (its text is never printed);
  - scope and target revision signature prefixes;
- per state: count, concurrency slots held, first and last created, last ended;
- `RESERVED` leases past expiry;
- latest creation time among `DISPATCHED`/`COMMITTED`/`UNKNOWN` (dispatch is not timestamped separately in a v4 ledger);
- per target and state: count and last created;
- **quota domains:** per (limit, scope, state): count, reserved sum, consumed sum, first and last created, last ended;
- per limit, per UTC day: the same sums. Use them to check overlap with any window;
- cooldowns, the recovery cursor, and the audit state (v5: whether it is active, epoch, outbox rows, and the last outbox dispatch event).

**Never printed:** reservation ids, request ids, prompts, bodies, keys and the evidence text. Limit, scope and target names are the owner's configuration names. `--hash-ids` replaces them with stable 12-character SHA-256 prefixes: the same name gives the same label in every ledger.

### 6.3 Commands (owner; read-only towards every source file)

```sh
cd /path/to/the/repository                  # the H05.0 working tree
umask 077
INV="/absolute/owner-only/h05-inventory"    # outside the repository, not synced
mkdir -m 700 "$INV"

# 1. Stop every writer, then prove it. Each of the next three lines must print nothing.
docker ps -q
pgrep -fl zerocost_gateway
lsof -- data/*.sqlite3 data/*.sqlite3-wal data/*.sqlite3-shm 2>/dev/null

# 2. List every candidate ledger, including copies and volumes. Sizes and names only.
ls -l data/ | grep -E '\.sqlite3' | awk '{print $5, $NF}'
docker volume ls --format '{{.Name}}' | grep -Ei 'quota|ledger|zcgw|zerocost'

# 3. Snapshots. Each must print "source_unchanged": true and "snapshot_integrity": "ok".
python3 scripts/ledger_inventory.py snapshot data/m06v-smoke.sqlite3   "$INV/smoke.sqlite3"
python3 scripts/ledger_inventory.py snapshot data/m06v-routing.sqlite3 "$INV/routing.sqlite3"
#    Repeat for every pre-m062 backup and any other ledger file found in step 2:
#    python3 scripts/ledger_inventory.py snapshot data/<file> "$INV/<short-name>.sqlite3"

# 4. Inventories and comparisons (sanitized JSON).
for n in smoke routing; do
  python3 scripts/ledger_inventory.py inventory "$INV/$n.sqlite3" > "$INV/$n.json"
done
python3 scripts/ledger_inventory.py compare "$INV/smoke.sqlite3" "$INV/routing.sqlite3" > "$INV/compare.json"

# 5. Which provider identities each registry binds to. Prints only configuration names,
#    never a secret. Run from the repository with .venv-local.
for f in config/gateway.local.yaml config/gateway.routing.local.yaml; do
  echo "== $f"
  .venv-local/bin/python - "$f" <<'PY'
import sys, yaml
c = yaml.safe_load(open(sys.argv[1]))
for s in c.get("quota_scopes", []):
    print("scope", s["id"], s.get("provider_id"), s.get("scope_type"), sorted(s.get("entity_ids", [])))
for t in c.get("targets", []):
    print("target", t["id"], t.get("provider_id"), t.get("account_id"), t.get("credential_id"), t.get("model_id"))
for l in c.get("quota_limits", []):
    w = l.get("window", {})
    print("limit", l["id"], l.get("scope_id"), l.get("metric"), l.get("capacity"), w.get("type"), w.get("duration_seconds"), w.get("anchor"), w.get("timezone"))
PY
done > "$INV/identities.txt"
```

**What to share for review:**
- `smoke.json`, `routing.json`, `compare.json` and `identities.txt`. With `--hash-ids`, if preferred, add it to every `inventory` call.
- The snapshots themselves stay in `$INV` and are never shared or committed.

Step 5 reads the owner's private registries **on the owner's machine**. The agent never reads them.

### 6.4 Evidence needed to decide whether the ledgers overlap

| Question | Evidence | Where |
| --- | --- | --- |
| A. Do they account for the **same provider quota domains**? | The same provider account, credential, project or model in both registries; the same scope `entity_ids` | `identities.txt` |
| B. Is one a **copy** of the other? | `compare.json`: `reservation_ids.shared` greater than 0 means shared history. Count it once, never twice | `compare.json` |
| C. Did their **activity overlap in time**? | `compare.json` `activity` ranges; `daily_utc_by_limit` in both inventories | both |
| D. Were both **authoritative at the same time**? | Each ledger's `metadata_last_time`; the campaign log (M06 section 10.3: the routing ledger was used between `stop_gateway` and `start_gateway` of the main ledger, on the same accounts) | inventories and M06 report |
| E. Is any historical usage still **inside a window** of an H05 limit? | For each H05 limit on a shared domain, compare the routing (and smoke) `last_ended` per domain with the window length (`identities.txt`) and its anchor | both |
| F. Does the **provider console** agree? | Groq and Gemini usage for the campaign period, compared with the sum of both ledgers' consumed tokens (1893 in total per M06) | console (O) |
| G. Do **UNKNOWN** rows still hold concurrency slots? | `states.UNKNOWN.holding_concurrency_slot`, and per domain | `smoke.json` |

### 6.5 Conservative resolution (proposed for owner review)

1. **One authoritative ledger: `m06v-smoke`.** It is the migrated v4 campaign ledger with 24 of the 26 historical reservations.
2. **The routing ledger stays an archive.**
   - It is never merged, never written, and its rows are never copied into the smoke ledger. Concatenating rows would mix pins from another configuration and duplicate the reservation ids of the pre-m062 copies.
   - Its totals (`COMMITTED` 2, 139 tokens, once re-confirmed by `routing.json`) are recorded in the owner's private log as consumption **outside** the authoritative ledger.
3. **Account for that outside consumption before dispatch.** For every H05 limit whose domain matches question A:
   - If the routing ledger's `last_ended` is older than the limit's **longest** window (rolling duration, or the start of the current calendar window), nothing is owed now. Keep the archive as evidence.
   - Otherwise, before the first request (limits freeze on first use), either:
     - wait until that window has passed, **or**
     - set that H05 limit's capacity **lower** by the routing usage still inside the window.

     Never raise a limit to compensate.
4. **Keep the H05 limits on the same accounting identity.**
   - The ledger evaluates usage **per limit id**. A new limit id on the same provider account starts empty, even though the smoke ledger holds usage for that account under the old ids.
   - Two options:
     - reuse the campaign's limit and scope ids (unchanged enforcement fields, so the pins match) for the same accounts; **or**
     - give new ids a capacity reduced by the old ids' usage still inside their windows (the `daily_utc_by_limit` sums).
   - Decide this before O5.
5. **UNKNOWN reservations stay.** The 10 UNKNOWN (7636 reserved tokens) are not refunded.
   - If any still holds a concurrency slot on a domain H05 uses, review it with the owner-run `python -m zerocost_gateway.quotas.admin preview --reservation <id>` first.
   - A `release-slot` needs its own owner authorization and releases only the slot, never the tokens.
6. **Blocking cases.** If question B shows that the routing ledger shares rows with the smoke ledger in an unexpected way (anything other than the pre-m062 copies), or if F disagrees by more than the reported usage, **stop**. Report the figures for review before any migration.

## 7. Proposed named-volume migration commands (NOT EXECUTED; separate owner authorization)

This adapts the H04 procedure ([H04 report section 10](H04_VALIDATION_REPORT.md#10-proposed-owner-ledger-migration-procedure-not-executed-for-separate-approval)) to the actual source and to section 6.

**Preconditions:**
- section 6 was run and reviewed;
- the overlap decision is recorded;
- the snapshot of step 3 below is **fresh**: taken in this session, with all writers stopped.

### 7.1 Variables

```sh
cd /path/to/the/repository
umask 077
SRC="data/m06v-smoke.sqlite3"                       # the authoritative ledger (6.5)
BACKUP_DIR="/absolute/owner-only/h05-backup"        # mode 0700, outside the repository, not synced
IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
VOL="zcgw-owner-ledger"                             # the one authoritative volume
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 -p "$BACKUP_DIR"
```

### 7.2 Procedure

**1. Stop every writer.** No gateway container, no host gateway, doctor, storage, audit or quota CLI.
```sh
docker ps -q                      # must print nothing (stop any gateway first; never "compose down -v")
pgrep -fl zerocost_gateway        # must print nothing
lsof -- "$SRC" "$SRC-wal" "$SRC-shm" 2>/dev/null    # must print nothing
```

**2. Check the volume name is free, so nothing is overwritten.**
```sh
docker volume inspect "$VOL" >/dev/null 2>&1 && echo "STOP: $VOL exists" || echo "free"
```

**3. Consistent backup and integrity.**
```sh
python3 scripts/ledger_inventory.py snapshot "$SRC" "$BACKUP_DIR/quotas-$STAMP.backup"
shasum -a 256 "$BACKUP_DIR/quotas-$STAMP.backup" > "$BACKUP_DIR/quotas-$STAMP.backup.sha256"
```
The snapshot must print `"source_unchanged": true` and `"snapshot_integrity": "ok"`. Otherwise stop and leave everything as it is.

The snapshot holds the complete database: the main file and the committed WAL content. Lock files are not data and are not copied.

**4. Inventory of the backup** (comparison reference):
```sh
python3 scripts/ledger_inventory.py inventory --stable "$BACKUP_DIR/quotas-$STAMP.backup" > "$BACKUP_DIR/inventory-backup.json"
```
Check `user_version`. 4 is expected. If it is 5, the audit database must be transferred the same way and `ZEROCOST_AUDIT_DATABASE` set; at 4, never enable auditing.

Also check:
- the state counts, including UNKNOWN and slots held;
- the per-domain sums against section 6.

**5. Transfer into the volume** as the gateway user, with no network, never overwriting:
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

**6. Verify that the copy preserves every reservation, state and sum.**
```sh
docker run --rm -i --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 10001:999 -v "$VOL":/app/data --entrypoint python "$IMAGE" - \
  inventory --stable /app/data/quotas.sqlite3 < scripts/ledger_inventory.py > "$BACKUP_DIR/inventory-volume.json"
diff "$BACKUP_DIR/inventory-backup.json" "$BACKUP_DIR/inventory-volume.json" && echo identical
docker run --rm --network none --user 10001:999 -v "$VOL":/app/data --entrypoint sh "$IMAGE" \
  -c 'stat -c "%a %u %n" /app/data /app/data/quotas.sqlite3'
```
Expected output:
- `identical`;
- `700 10001 /app/data`;
- `600 10001 /app/data/quotas.sqlite3`.

Active reservations (RESERVED, DISPATCHED, UNKNOWN with a slot) and all historical rows are preserved, because the copy is page for page. At the first gateway start, recovery turns any DISPATCHED row into UNKNOWN. That is expected and must not be undone.

**7. Exactly one authoritative writable ledger: retire the old path.**
```sh
for f in "$SRC" "$SRC-wal" "$SRC-shm"; do
  [ -e "$f" ] && mv -n -- "$f" "$f.migrated-$STAMP-DO-NOT-USE" && chmod a-w "$f.migrated-$STAMP-DO-NOT-USE"
done
mkdir -m 000 "$SRC"       # placeholder: a host gateway pointed here now fails closed
chmod a-w data/m06v-routing.sqlite3   # the archive stays read-only (6.5)
ls -la data/ | grep -E 'm06v'
```

The placeholder directory stops SQLite from creating a fresh, empty ledger at the old path. A gateway started on the host with `ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3`, for example through the M06 `start_gateway` helper, now refuses to start with `QuotaPersistenceError`. Observed with the repository's `QuotaRepository` on a synthetic directory (section 7.3).

Also remove or comment out every `ZEROCOST_QUOTA_DATABASE` line for the old path in the owner's trusted environment.

**8. Record in the owner's private log:**
- the volume name;
- the backup file name and SHA-256;
- `$STAMP`;
- `inventory-backup.json`;
- the overlap decision of section 6.5.

**9. Concurrency.**
- Only one gateway container may mount `$VOL`.
- The H05 commands use the fixed name `zcgw-h05-gw`, so a second `docker run` with that name fails.
- The ledger's own file lock also excludes a second container on the same volume (observed in H04).
- Never mount `$VOL` or `$BACKUP_DIR` into the client container.

**Rollback limitations:**
- Before the first live request on the volume, rollback is to stop, remove the placeholder directory and rename the retired files back. Nothing is lost.
- **After** the first live request, **never** go back to the old file or any earlier backup: it lacks the new usage. Back up the volume with the step 3 approach run in a helper container (H04 report section 10.3) and keep using the volume.
- A restore after new consumption is allowed only after every window holding post-backup usage has passed.
- `docker volume rm`, `docker volume prune`, `docker compose down -v` and a Docker Desktop factory reset destroy the volume. Keep `$BACKUP_DIR` until a newer verified backup exists.

### 7.3 Synthetic rehearsal (observed 2026-12-08; no owner file)

**Input:** a synthetic WAL v4 ledger (1 COMMITTED, 1 UNKNOWN holding a slot) in a scratch directory, and a temporary labelled volume. `IMAGE` was the exact H05 image.

| Step | Observed |
| --- | --- |
| 3. Snapshot (host `/usr/bin/python3`, 3.9.6) | `source_unchanged: true`, `snapshot_integrity: ok` |
| 5. Transfer | `copied` |
| 6. Verify | `identical` (host inventory vs inventory in the image). `quotas.sqlite3` mode 600, uid 10001; `/app/data` mode 700, uid 10001 |
| 7. Placeholder directory | The old path holds a mode-000 directory. `QuotaRepository(<old path>)` raised `QuotaPersistenceError`: fail closed. It left only an empty `.init.lock` file, which is not data |
| Cleanup | Volume removed |

The unit tests also cover these cases:
- a source whose WAL holds committed but un-checkpointed rows: captured, and the source is byte-identical afterwards;
- refusal when the source changes during the copy;
- refusal to overwrite.

## 8. Owner evidence renewal instructions

Do this on the day of each live stage, **before** starting the gateway with live inference. It is all manual and owner-only. Nothing here is attested automatically.

**Credentials:**
- Never paste a key into chat, a file in the repository, or a command line.
- Type keys into the owner's shell at a hidden prompt: `read -rs ZC_GROQ_KEY && export ZC_GROQ_KEY`. Same for `ZC_GEMINI_KEY` and `ZEROCOST_GATEWAY_API_KEY`.
- Pass them to Docker as `-e NAME` without a value.
- OpenRouter is not used in the first canary: do not export its key.

### 8.1 Checklist (record the actual time of each check, in UTC)

| # | Evidence | Groq | Gemini | Registry field |
| --- | --- | --- | --- | --- |
| 1 | Exact model available for the account or project (console and models page) | `openai/gpt-oss-20b` | `gemini-3.5-flash-lite` | model `id`, target `model_id` |
| 2 | Free tier current: plan name shown in the console | Free | Project without an active Cloud Billing account | `verification_evidence`: `account_plan: free`, `free_tier_verified` |
| 3 | No payment method that would turn usage paid; no credits that change the plan | none | no billing account linked | `payment_method: none`, `billing_protection_verified`, `no_charge_confirmed` |
| 4 | Zero pricing for the exact model on the free tier, re-read today (section 5) | console usage cost $0 | "Free of charge" | `pricing_verified_at` |
| 5 | Current request and token limits, **from the console** (section 5.4) | org limits page | AI Studio rate-limit page | each `quota_limits` entry: `capacity` at or below the provider figure; `verified_at`; `source_reference` |
| 6 | Data-handling acceptance for fictional data only; Gemini EEA, Switzerland and UK decision (section 5.2) | — | owner decision recorded | owner log |
| 7 | Evidence timestamps and references | | | `verified_at` = the real check time, never in the future; `expires_at` at most **24 h** later (the guard refuses a longer owner-attested span) and **after** the planned end of the stage; `evidence_reference` (a private note name, not a secret); `documentation_reference` updated to the current official URL (Gemini pages moved to `aistudio.google.com/docs/`) |
| 8 | Local loopback restrictions | | | `source: owner_attested` with `local_development_authorized: true` on the evidence, `ZEROCOST_VERIFICATION_SOURCE=owner_attested`, gateway started only through `local_server` (loopback). Owner-attested evidence is honoured only for loopback requests (section 3) |
| 9 | Paid fallback | | | `ZEROCOST_PAID_FALLBACK_ENABLED=false`, set explicitly |

**Rules:**
- Change **only** evidence fields when renewing: `verified_at`, `expires_at`, `source_reference`, `pricing_verified_at`.
- Changing `capacity`, `window`, `metric`, `accounting_basis`, `scope_id`, `source` or `allow_estimates` on an existing limit is an enforcement change. The ledger pins refuse it.
- Make enforcement decisions (section 6.5, point 4) before the first request.
- Evidence about to expire during a stage means stop **before** the stage. Never extend stale evidence without re-checking.
- Any sign of a charge, a paid-plan prompt or a changed pricing page stops the campaign.

## 9. Exact first-canary execution instructions (prepared; NOT EXECUTED)

**Scope:**
- At most **4** inference requests: one Groq two-request exchange, a review, then one Gemini two-request exchange.
- These are stages 1 and 2 of the revised [H05_CANARY_PLAN](H05_CANARY_PLAN.md). The total H05 limit stays **48** requests, these four included.

**Constraints:**
- physical aliases only: `agent-groq`, `agent-gemini`;
- `max_retries=0`;
- no streaming, recording, cache or parallel requests;
- one fictional tool (`lookup_record` on the fictional record `rec-007`).

### 9.1 Preconditions (all required; otherwise do not start)

- [ ] This report reviewed (O1), the inventory and overlap decision done (O2), the migration done (O3).
- [ ] Evidence renewed today (O4); `expires_at` is after the planned end.
- [ ] Section 2 image check prints `OK`.
- [ ] No other gateway container is running (`docker ps -q` is empty).

### 9.2 Private registry (O5)

**Start from** [`config/agent.example.yaml`](../../config/agent.example.yaml), in an owner-only directory `$REG_DIR` outside the repository, as `registry.yaml`.

**Targets:**
- Enable **only** `agent-groq-target` (model `openai/gpt-oss-20b`) and `agent-gemini-target` (model `gemini-3.5-flash-lite`).
- Keep `agent-openrouter-target` disabled.

**Capabilities:** declare only LIVE capabilities:
- Groq: `tool_calling` and `tool_history`;
- Gemini: also `gemini_signature_policy: required`.

No structured-output, streaming or parallel-tool capability.

**Gemini continuation guard:** keep it on the provider-type scope listed by every Gemini target (window 1860 s, capacity 240).

**Limits:**
- Apply the section 6.5 decisions (ids and capacities).
- Every limit must admit one peak reservation of about 5,000 tokens: `max_tokens` 1024 plus the input estimate.
- Concurrency 1.

**Evidence:** fill it from section 8.

### 9.3 Start the gateway (no request is sent by starting it)

```sh
IMAGE=sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934
VOL="zcgw-owner-ledger"; REG_DIR="/absolute/owner-only/h05-registry"
read -rs ZEROCOST_GATEWAY_API_KEY && export ZEROCOST_GATEWAY_API_KEY
read -rs ZC_GROQ_KEY && export ZC_GROQ_KEY
read -rs ZC_GEMINI_KEY && export ZC_GEMINI_KEY
docker network create --label org.zerocost.h05=canary zcgw-h05-net   # egress; no port is ever published
docker run -d --name zcgw-h05-gw --network zcgw-h05-net \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --memory 768m --pids-limit 256 --cpus 2 \
  -v "$VOL":/app/data -v "$REG_DIR":/app/config:ro \
  -e ZEROCOST_GATEWAY_API_KEY -e ZC_GROQ_KEY -e ZC_GEMINI_KEY \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  -e ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS=1800 -e ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES=256 \
  "$IMAGE" python -m zerocost_gateway.local_server
docker logs zcgw-h05-gw 2>&1 | tail -20      # startup only; must show no error
docker port zcgw-h05-gw                      # must print nothing
```

**Settings deliberately absent:**
- `ZEROCOST_AUDIT_ENABLED`: enabling it migrates a v4 ledger to v5;
- `ZEROCOST_RECORDING_CONSENT`;
- `ZC_OPENROUTER_KEY`.

### 9.4 Stage 0 (O6): no inference

```sh
CLIENT_IMAGE=zcgw-h04-client:rehearsal
CLIENT_DIR="$(mktemp -d)"; chmod 755 "$CLIENT_DIR"
cp tests/container_rehearsal/client_checks.py tests/container_rehearsal/canary_first.py "$CLIENT_DIR/"
cp -R tests/agent_harness "$CLIENT_DIR/agent_harness"
client() {  # the trusted client: gateway namespace, gateway key only, no ledger or registry
  docker run --rm --network container:zcgw-h05-gw --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
    --cap-drop ALL --security-opt no-new-privileges --memory 1g --pids-limit 256 \
    -v "$CLIENT_DIR":/opt/rehearsal:ro "$@"
}
export H04_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY" H05_GATEWAY_KEY="$ZEROCOST_GATEWAY_API_KEY"
export H05_EXPECTED_ALIASES=agent-groq,agent-gemini
client -e H04_GATEWAY_KEY -e H05_EXPECTED_ALIASES "$CLIENT_IMAGE" \
  python /opt/rehearsal/client_checks.py production
# expect SUMMARY: PASS. The over-cap check (max_tokens 4096) is refused before dispatch: nothing is sent.

GW_IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' zcgw-h05-gw)
docker run --rm --network zcgw-h05-net --cap-drop ALL "$CLIENT_IMAGE" python -c \
  "import socket,sys; s=socket.socket(); s.settimeout(3)
try: s.connect((sys.argv[1], 8000)); print('REACHABLE: STOP')
except OSError as e: print('refused:', type(e).__name__)" "$GW_IP"
# expect: refused: ConnectionRefusedError
```

**Ledger check while the gateway runs.** This is a read-only snapshot through a helper container. The volume is mounted read-write only so that SQLite can open the WAL index; the connection is `mode=ro`.
```sh
ledger() {
  docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL \
    --security-opt no-new-privileges --user 10001:999 -v "$VOL":/app/data \
    --entrypoint sh "$IMAGE" -c 'cat > /tmp/inv.py && python /tmp/inv.py snapshot /app/data/quotas.sqlite3 /tmp/s.sqlite3 >/dev/null && python /tmp/inv.py "$@" /tmp/s.sqlite3' \
    sh "$@" < scripts/ledger_inventory.py
}
ledger inventory > "$BACKUP_DIR/canary-before.json"
```

**Checks on `canary-before.json`:**
- `integrity_check` is ok;
- the state counts match the post-migration inventory (any DISPATCHED is now UNKNOWN);
- no unexpected slot is held on a Groq or Gemini domain.

A snapshot taken while the gateway is writing may be refused (`source changed during the copy`). Simply rerun it: it never blocks or alters the gateway.

**Stage 0 gate.** Stage 0 passes only if every check above passed. Record the results, then decide on 9.5.

### 9.5 First canary, part 1: Groq (2 requests at most)

```sh
client -e H05_GATEWAY_KEY "$CLIENT_IMAGE" \
  python /opt/rehearsal/canary_first.py agent-groq | tee "$BACKUP_DIR/canary-groq.jsonl"
ledger recent --count 2 > "$BACKUP_DIR/canary-groq-ledger.json"
ledger inventory > "$BACKUP_DIR/canary-after-groq.json"
docker logs --since 10m zcgw-h05-gw 2>&1 | grep -iE 'error|denied|unknown|warning' || echo "no diagnostics"
```

[`canary_first.py`](../../tests/container_rehearsal/canary_first.py) sends request 1: one tool offered, `max_tokens` 1024, no stream. It sends request 2, the tool result on the same alias, **only if** request 1 returned:
- HTTP 200;
- `finish_reason` `tool_calls`;
- exactly one `lookup_record` call whose arguments validate;
- `model` equal to the alias.

Any error stops at once: no retry and no fallback. Request 2 passes only with HTTP 200, `finish_reason` `stop`, a non-empty answer, no further tool call and the same alias.

### 9.6 Review, then part 2: Gemini (2 requests at most)

**Review before part 2.** Continue only if every per-request record below matches its expectation and no stop condition occurred.

**Then run:**
```sh
client -e H05_GATEWAY_KEY "$CLIENT_IMAGE" \
  python /opt/rehearsal/canary_first.py agent-gemini | tee "$BACKUP_DIR/canary-gemini.jsonl"
ledger recent --count 2 > "$BACKUP_DIR/canary-gemini-ledger.json"
ledger inventory > "$BACKUP_DIR/canary-after-gemini.json"
docker logs --since 10m zcgw-h05-gw 2>&1 | grep -iE 'error|denied|unknown|warning|continuation' || echo "no diagnostics"
```

**Afterwards:** stop the gateway and remove the network, and the staged client directory if wanted.
```sh
docker stop zcgw-h05-gw && docker rm zcgw-h05-gw && docker network rm zcgw-h05-net
```

The volume and the backups are kept.

### 9.7 Per-request record (sanitized; one row per request)

| Field | Source | Expectation |
| --- | --- | --- |
| Alias, HTTP status, `finish_reason`, latency | `canary-*.jsonl` | 200; `tool_calls` then `stop`; returned alias equals the requested alias |
| Tool-call validation | `canary-*.jsonl` (`tool_call_valid`, `tool_calls`) | Exactly one valid `lookup_record` call in request 1; none in request 2 |
| Final completion result | `canary-*.jsonl` (`final_answer_present`) | true |
| Reported provider usage | `canary-*.jsonl` (`usage`) | present: prompt, completion, total |
| Reserved input and output tokens | `canary-*-ledger.json` `entries` (`reserved` per limit) | at or below about 5,000 per request |
| Reconciled usage | the same `entries` (`consumed`) | equal to the reported usage on token limits |
| Reservation terminal state | the same (`state`) | `COMMITTED` |
| Concurrency slot state | the same (`holding_concurrency_slot`) | false after completion |
| Ledger delta | `canary-before.json` vs `canary-after-*.json` | +2 `COMMITTED` per part; nothing else changes |
| Provider console | owner | usage visible, cost $0, model as requested |

### 9.8 Stop immediately (no retry), then report

Stop on any of:
- any **UNKNOWN** reservation, or a slot still held;
- a 403 `zero_cost_policy` from the **outbound preflight** (H04.1), or "Provider request denied" in the logs;
- a 502 `provider_response`, a missing usage block, or any other invalid upstream response;
- **unexpected tool-call behaviour:**
  - no call;
  - several calls;
  - invalid arguments;
  - a call in request 2;
  - `finish_reason` `length`;
- billing uncertainty: a console charge, a paid-plan prompt, a pricing change, `billing_unknown`, or `billing_evidence_expired`;
- an **unexpected endpoint or model**: the returned alias differs, or the console shows another model;
- a quota discrepancy between the reserved, reported, ledger and console figures;
- a 401, 403 `no_authorized_target`, `provider_authentication`, an upstream 429, `continuation_unavailable`, or `local_quota_exhausted`.

**Never** set `max_retries` above 0, start a second exchange on the same provider, enable fallback, raise a limit, reset the ledger, or extend evidence to continue. The later stages need a separate review of these results.

## 10. Remaining blockers

**No code blocker.** The remaining items are owner evidence or owner decisions. Each blocks the first live request until it is resolved.

| Id | Blocker | Resolution |
| --- | --- | --- |
| **B1** | Ledger overlap not yet measured: the routing ledger holds real usage on the same accounts outside the authoritative ledger (section 6.1) | O2: run section 6.3, then decide per section 6.5 |
| **B2** | H05 limit ids may differ from the campaign's ids. Usage under the old ids would then be invisible to the new limits | Decision in section 6.5, point 4, before O5 (limits freeze on first use) |
| **B3** | Ledger not yet in the named volume | O3: section 7 |
| **B4** | Groq free-plan limits ambiguous in public documentation; Gemini free-tier figures for the model not published | O4: read them in the consoles; set local limits at or below them |
| **B5** | Gemini EEA, Switzerland and UK condition for unpaid services | Owner decision (section 5.2). If it applies, do not use Gemini |
| **B6** | Evidence expired (last renewed 2026-12-04, expired 2026-12-05) | O4 on the day (section 8) |
| **B7** | Private registry for H05 not yet prepared | O5 (section 9.2) |

**Not blockers; carried forward:**
- **F2:** duplicate app construction. Deferred, covered by regression tests.
- **G1:** Gemini guard conditions. Restart after a host sleep.
- **R2:** residual Debian advisories.
- **R3:** `docker inspect` shows the gateway environment to Docker users.
- **R5:** lock-file growth.

**Stage-specific gaps:**
- the Groq structured-output-after-tool-history caveat (stage 3);
- OpenRouter tool eligibility (stage 7 ineligible today).

**NOT VERIFIED in H05.0:**
- any live provider behaviour;
- the owner's ledgers, registries and consoles;
- an x86-64 image;
- Compose-based startup;
- `canary_first.py` against a real gateway (it was tested against an in-memory transport only);
- the helper `ledger` function of section 9.4 while a live gateway writes (it was exercised on idle synthetic volumes only).

## 11. Verification results (H05.0, offline, synthetic)

| Check | Command | Result |
| --- | --- | --- |
| Image identity and source byte-identity | `docker image inspect`; SHA-256 of `/app/src/zerocost_gateway` vs `git show a12294b:src/...` | PASS (59/59 files) |
| Connected isolation | `IMAGE=zcgw-h041:rehearsal sh tests/container_rehearsal/connected_isolation.sh OUT` (run twice, the second after the final `client_checks.py` change) | PASS, PASS |
| A1 exact Groq model | section 4 command | PASS |
| H04 container rehearsal re-run (concrete reason: `client_checks.py` changed) | `IMAGE=zcgw-h041:rehearsal sh tests/container_rehearsal/run_rehearsal.sh OUT` | `[h04] PASS`. It ran before the final `H05_EXPECTED_ALIASES`/environment-marker edit, which the second connected run covers |
| New unit and integration tests | `pytest tests/unit/test_ledger_inventory_h050.py tests/integration/test_canary_first_h050.py` | 3 + 7 passed |
| Ledger tool on the host's Python 3.9.6, v3-like schema | snapshot, inventory, recent, compare | PASS |
| Migration rehearsal | section 7.3 | PASS |
| Full suite, all locked groups | `pytest -q` (isolated all-groups venv) | PASS: 1516 passed (1506 + 10 new) |
| Ruff | `ruff check .`, `ruff format --check .` | PASS (214 files) |
| Section 9.4 helpers on a synthetic WAL volume (no gateway running) | `ledger inventory`, `ledger recent --count 2`, the reachability probe snippet | PASS |
| Whitespace, privacy and credential scans of every changed file | `git diff --check`; trailing-whitespace grep; privacy scan (no personal name, e-mail or home path); gitleaks (pinned digest) on a copy of the changed files | PASS; gitleaks: no leaks found |
| Relative links in changed Markdown | link checker | PASS: 52 links, 0 broken |

**Changed files (uncommitted; no H05.0 commit):**
- new: `docs/hackathon/H05_0_READINESS_REPORT.md`, `scripts/ledger_inventory.py`, `tests/container_rehearsal/connected_isolation.sh`, `tests/container_rehearsal/a1_model_check.py`, `tests/container_rehearsal/canary_first.py`, `tests/unit/test_ledger_inventory_h050.py`, `tests/integration/test_canary_first_h050.py`;
- modified: `tests/container_rehearsal/client_checks.py`, `docs/hackathon/H05_CANARY_PLAN.md`, `docs/ROADMAP.md`, `CLAUDE.md`.
