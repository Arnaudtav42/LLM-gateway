# H06 — Hackathon Technical Freeze

**Status:** **FINAL technical freeze** (2026-12-11), after H05.2 completed with all four stages live validated. H06 is not a development milestone: no new feature, refactoring or benchmark. A blocker found during the hackathon is fixed only in a new, separately authorized commit.

**Reference:**
- Branch `hackathon-readiness` on `origin`. The final reference commit is the last commit that changed this file: `git log -1 --format=%H -- docs/hackathon/H06_FREEZE.md`.
- **Runtime code is unchanged since H04.1** (`a12294b`): `src/`, `Dockerfile`, `pyproject.toml`, `uv.lock` and `compose.yaml` have no later change. Every later commit is tests, scripts or documentation. An image built from the reference commit therefore runs the same gateway code as the owner's validated image (`sha256:3e7cb492…`); its digest differs because builds are not byte-reproducible.
- `main` and the `v0.1.0` release are untouched. This branch is not a release.

## 1. What is supported

| Capability | Status | Evidence |
| --- | --- | --- |
| Groq `openai/gpt-oss-20b` (alias `agent-groq`): text, native tool calling, two-turn tool loop | **LIVE** (owner-reported) | [H05.1](H05_1_VALIDATION_REPORT.md) |
| Gemini `gemini-3.5-flash-lite` (alias `agent-gemini`): two-turn native tool continuation with thought signatures | **LIVE** (owner-reported; usage reconciled with the console) | [H05.3](H05_3_VALIDATION_REPORT.md) |
| Groq: LangGraph multi-turn tool calling (3 turns), LangChain explicit tool loop, strict `json_schema` output without tool history, the reference worker (`examples/agents/triage_worker.py`) | **LIVE VALIDATED** (owner, 2026-12-11; H05.2 stages A–D, 8 requests) | [H05.2 report](H05_2_VALIDATION_REPORT.md) |
| Fail-closed quotas, no paid fallback, bounded reservations, owner-attested evidence | Offline and live | H04, H05 reports |

**Known limitations:**
- **Per-request size:** with `max_tokens` 1024, a request body (all messages plus tool definitions) above about 5.5 KB is refused locally, because of the 8,000 tokens per minute limit ([integration guide](APP_INTEGRATION_GUIDE.md) section 3).
- **Daily budget (owner gateway, after H05.2):** 400 requests and 150,000 tokens per rolling 24 h on Groq. Gemini: 240 requests and 500,000 tokens, owner use only.
- **Evidence lasts 24 h.** Afterwards every request to that provider is refused, and nothing is sent, until the owner renews it ([H05.2 plan](H05_2_PLAN.md) section 3).
- **No streaming, no `parallel_tool_calls`, no `tool_choice`, no multiple tool calls per turn.** Strict JSON on Groq only without tools or tool history.
- **Provider-side usage is reconciled for H05.3 (Gemini) only.** The Groq console has not been compared with the H05.2 requests. Billing was never independently verified; the free-tier status rests on the owner's console readings.
- **Darwin Forensics has not been integration-tested** with the gateway. Only the connection path (section 3) was rehearsed, offline, and the reference worker stands in for the application's loop.
- **Latency:** up to 7 s for a first turn. Use a client timeout of at least 30 s.
- **Ambiguous failures stay charged** (502, 503, timeouts: UNKNOWN). No automatic retry or fallback.
- **The gateway is reachable only from a container in its own network namespace** (section 3). A host process or a published port cannot reach it.
- **Gemini continuation is in memory:** a gateway restart, or 1,800 s of inactivity, ends a multi-turn Gemini task.

## 2. Teammate quickstart (own credentials, own ledger, Groq only)

Each person runs their **own** gateway with their **own** Groq key, gateway key, registry and ledger volume. Never share keys, registries, ledgers or backups. Gemini stays disabled: the owner's Gemini use is private and is not shared.

Rehearsed on 2026-12-11 with Docker Desktop for macOS, with synthetic values and no network: derive, fresh ledger, start, quota status.

**1. Get the code and build the images** (needs network once):

```sh
git clone --branch hackathon-readiness --single-branch https://github.com/Arnaudtav42/LLM-gateway.git
cd LLM-gateway
git log -1 --oneline
docker build -t zcgw:hackathon .
docker build -t zcgw-client:hackathon -f tests/container_rehearsal/Dockerfile.client .
```

**2. Check your own Groq console** and note the exact UTC second V:
- `https://console.groq.com/settings/billing`: plan Free, **no payment method**, spend $0;
- `https://console.groq.com/settings/limits`: `openai/gpt-oss-20b` at 30 RPM, 1,000 RPD, 8,000 TPM, 200,000 TPD.

If a payment method or spend appears, stop. If a limit differs, stop and ask the owner: the template mirrors these values.

**3. Build your private registry** from the sanitized template, outside the repository:

```sh
umask 077; REG="$HOME/zcgw-private/registry-$(date -u +%Y%m%dT%H%M%SZ)"; mkdir -p "$REG"
docker run --rm --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  -v "$PWD/scripts":/s:ro -v "$PWD/tests/fixtures/h05_stage_d_synthetic.yaml":/template.yaml:ro -v "$REG":/out \
  -e PAYMENT_METHOD=none -e VERIFIED_AT="2026-12-11THH:MM:SS+00:00" \
  -e LIMITS_REFERENCE="private-groq-console-$(date -u +%Y%m%d)" \
  --entrypoint python zcgw:hackathon /s/h05_registry.py derive /template.yaml /out/registry.yaml \
  --provider groq --requests 400 --tokens 150000
```

- **The template** is the synthetic test registry: synthetic identifiers, no secret, only Groq enabled.
- **`VERIFIED_AT`** is your V from step 2.
- **Expected output:** `alias: agent-groq`, evidence `V -> V + 24 h`, `dated_limits_renewed: 4`, `local_capacities_changed: [('REQUESTS', 20, 400), ('TOKENS', 20000, 150000)]`, and `... UNCHANGED`.
- **Any `STOP:` line** means nothing was written.
- **On Linux,** run `sudo chown 10001 "$REG"` first: the container user is uid 10001.

**4. Keys and ledger:**

```sh
read -rs ZC_GROQ_KEY && export ZC_GROQ_KEY                # your Groq key, typed at a hidden prompt
ZEROCOST_GATEWAY_API_KEY=$(openssl rand -hex 32); export ZEROCOST_GATEWAY_API_KEY
docker volume create zcgw-team-ledger
```

**5. Start** (section 4 of this document): use `IMAGE=zcgw:hackathon VOL=zcgw-team-ledger REG_DIR="$REG"`.

**6. Check** the budget: `agent-groq` with `('REQUESTS', 400, 400)`, `('TOKENS', 150000, 150000)` and the four provider mirrors. Then run the application (section 3).

**7. Every ~20 h:** renew the evidence. Repeat step 2, then step 3 with the template replaced by `"$REG/registry.yaml"` (the registry in use) and a new output folder. Then restart (section 4) with the new folder. **Capacities freeze at first use:** never change 400 / 150,000 afterwards.

## 3. Darwin Forensics integration

The application's code is not in this repository and has not been reviewed. These rules come from the [integration guide](APP_INTEGRATION_GUIDE.md), which has the details and examples.

**Topology.** Run the LLM-calling part as a batch or CLI container in the gateway's network namespace. It reads inputs from `/input` and writes results to `/output`. Serve any interface separately, from those files.

**Connecting to the running owner gateway** (`zcgw-h05-gw`, REG_JSON, Groq only). Nothing here restarts it, publishes a port or changes its network.

```sh
# 1. The gateway is up and publishes no port
docker ps --filter name=zcgw-h05-gw --format '{{.Names}} {{.Status}}'   # one line, "Up ..."
docker port zcgw-h05-gw                                                 # must print nothing
# 2. The gateway key, typed at a hidden prompt (the value the gateway was started with; never a provider key)
read -rs GATEWAY_API_KEY && export GATEWAY_API_KEY
export OPENAI_API_KEY="$GATEWAY_API_KEY"        # for applications that read the OpenAI SDK variables
# 3. Connection check, no inference: must print ['agent-groq']
docker run --rm --network container:zcgw-h05-gw --read-only --cap-drop ALL --security-opt no-new-privileges \
  -e GATEWAY_API_KEY zcgw-h04-client:rehearsal python -c "import json,os,urllib.request; r=urllib.request.Request('http://127.0.0.1:8000/v1/models', headers={'Authorization': 'Bearer ' + os.environ['GATEWAY_API_KEY']}); print([m['id'] for m in json.load(urllib.request.urlopen(r, timeout=10))['data']])"
# 4. The application, in the gateway's namespace
APP_INPUT="$HOME/darwin-input"; APP_OUTPUT="$HOME/darwin-output"; mkdir -p "$APP_OUTPUT"
docker run --rm --network container:zcgw-h05-gw --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m \
  --cap-drop ALL --security-opt no-new-privileges --memory 1g --pids-limit 256 \
  -e OPENAI_API_KEY -e OPENAI_BASE_URL=http://127.0.0.1:8000/v1 -e GATEWAY_MODEL=agent-groq \
  -v "$APP_INPUT":/input:ro -v "$APP_OUTPUT":/output \
  <darwin-forensics-image> <analysis-command>
```

- **Rehearsed offline** (2026-12-11, synthetic gateway on `--network none`, fake keys): steps 1 and 3 work, and the OpenAI SDK configured only by `OPENAI_API_KEY` and `OPENAI_BASE_URL` lists `['agent-groq']` through `--network container:`. No port was published. No inference was run.
- **`GATEWAY_MODEL`** is only a suggested variable name for the application to read; the gateway does not use it. Without the OpenAI SDK variables, pass `GATEWAY_API_KEY` and set the base URL in the application's own configuration.
- **Step 3 uses the existing client image** `zcgw-h04-client:rehearsal` (owner machine). Any image with Python works.

**Isolation rules (do not change):**
- The application container never receives a provider key, a `ZEROCOST_*` variable, the ledger volume or the registry folder.
- **Never** add `-p` or `--publish` to either container, change the gateway's network, or run the application with `--network host`.
- A container in the gateway's namespace cannot publish a port. A web interface runs as a separate container or process that reads `/output` and has no route to the gateway.
- **`--read-only`:** if the application needs writable space, give it a tmpfs or the `/output` mount. Do not remove `--read-only`, `--cap-drop ALL` or `no-new-privileges`.

**Client settings (OpenAI-compatible):**

| Setting | Value |
| --- | --- |
| Base URL | `http://127.0.0.1:8000/v1` |
| API key | `GATEWAY_API_KEY` |
| `model` | `agent-groq`, the same for every turn of a conversation |
| `max_tokens` | 512 to 1024 |
| Retries | `max_retries=0` |
| Timeout | ≥ 30 s |
| Streaming, `parallel_tool_calls`, `tool_choice` | Not used |
| Tools | ≤ 16, executed by the application, arguments validated, results capped to a few hundred bytes |

**Design for the size limit:** send short extracts and findings, never whole files, images or logs. Keep tool loops short, and restart a task with restated findings instead of growing one conversation.

**Errors:** follow the integration guide's section 6.
- On 429, 403, 502, 503, a timeout or `finish_reason: length`, **stop the task**. Do not retry automatically.
- Report a 403 `zero_cost_policy` to the gateway operator.

**Data (forensics):**
- **Send only synthetic or sanitized data.** No real case material, evidence content, personal data or credentials goes to a free-tier provider.
- Groq's data terms were **not reviewed** in this cycle. Read them before any change to this rule.

**Gemini:** `agent-gemini` is **not** available to Darwin Forensics, teammates, judges or any user other than the owner. A demonstration that others operate runs on Groq, or shows recorded results.

**Reference code:** [`examples/agents/triage_worker.py`](../../examples/agents/triage_worker.py) shows the loop, bounds and error handling to copy. It is live validated (H05.2 stage D: 2 requests, worker status `final`). When you package it, copy it from `examples/agents/`: it is not in `tests/container_rehearsal/`.

**Budget:** after H05.2, the owner gateway has about 392 requests and 147,229 tokens left in the rolling 24 h window. The live count is shown by `docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status`.

**Evidence:** the running gateway's Groq evidence expires 24 h after the H05.2 T2 verification time, in the owner's private log. Renewal needs a restart: plan it at a quiet moment ([H05.2 plan](H05_2_PLAN.md) section 3).

## 4. Startup, shutdown and recovery

**Start** (Groq; set `IMAGE`, `VOL`, `REG_DIR` and both keys first):

```sh
docker network create --label org.zerocost.h06=groq zcgw-h05-net
docker run -d --name zcgw-h05-gw --network zcgw-h05-net \
  --read-only --tmpfs /tmp:rw,noexec,nosuid,size=64m --cap-drop ALL \
  --security-opt no-new-privileges --memory 768m --pids-limit 256 --cpus 2 \
  -v "$VOL":/app/data -v "$REG_DIR":/app/config:ro \
  -e ZEROCOST_GATEWAY_API_KEY -e ZC_GROQ_KEY \
  -e ZEROCOST_EXECUTION_MODE=live -e ZEROCOST_LIVE_INFERENCE_ENABLED=true \
  -e ZEROCOST_PAID_FALLBACK_ENABLED=false -e ZEROCOST_VERIFICATION_SOURCE=owner_attested \
  -e ZEROCOST_CACHE_ENABLED=false -e ZEROCOST_STORAGE_ENABLED=false \
  -e ZEROCOST_REGISTRY_FILE=/app/config/registry.yaml -e ZEROCOST_MAX_OUTPUT_TOKENS=1024 \
  "$IMAGE" python -m zerocost_gateway.local_server
sleep 5; docker logs zcgw-h05-gw 2>&1 | tail -20      # must show no error
docker port zcgw-h05-gw                              # must print nothing
docker exec zcgw-h05-gw python -m zerocost_gateway.cli quotas status | python3 -c '
import json,sys; d=json.load(sys.stdin)
for m in d["models"]: print(m["target_id"], [(l["metric"], l["capacity"], l["remaining"]) for l in m["limits"]])'
```

Never add `ZEROCOST_AUDIT_ENABLED`, recording, cache or storage settings: they are outside the validated scope, and audit activation migrates the ledger.

**Stop** (at a quiet moment; an in-flight request may end UNKNOWN and stays charged):

```sh
docker stop zcgw-h05-gw && docker rm zcgw-h05-gw && docker network rm zcgw-h05-net
unset ZC_GROQ_KEY
```

**Recovery:**

| Situation | What to do |
| --- | --- |
| Gateway refuses to start with `active_limit_modified` | The registry is not derived from the registry last used. Use that one, and derive again from it. Never edit capacities in place, create new identities or delete rows |
| Every request refused with `billing_evidence_expired` | Renew the evidence (section 2 step 7, or H05.2 plan section 3), then restart |
| 429 `local_quota_exhausted` | Wait for the rolling window (`Retry-After`). Never raise a limit that is in use |
| UNKNOWN reservations after a timeout or 502 | They stay charged and are released only by their window. **No manual release** |
| Container crashed or host restarted | Start again with the same registry. Gemini tasks in flight are lost; Groq is unaffected |
| Ledger error or suspected corruption | Stop the gateway. Do not delete or replace the volume. The owner's restore procedure is H05.0 report section 7, from the **latest** backup only: an older backup forgets usage |
| Anything that looks like spend or a payment method | Stop the gateway and check the provider console. There is no paid fallback |

**Owner backups:** take one after each session ([H05.3 plan](H05_3_GEMINI_PLAN.md) G8 snapshot command), and keep every backup outside the repository.
