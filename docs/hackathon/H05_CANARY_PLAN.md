# H05 bounded live canary plan (revised in H03, H04, H04.1 and H05.0)

**Owner-operated. Not executed. H05 needs explicit owner authorization.** This plan replaces the scenario table in section 8 of the H00 report. That section's preconditions and data-collection list still apply. The rules below take precedence.

## 1. Preconditions

- **H04 passed.** The gateway runs in the hardened container through `local_server`. Clients run in the trusted client container with `--network container:<gateway>` (see [H04_REHEARSAL.md](H04_REHEARSAL.md)).
- **H04 readiness steps done** (H04 report, [section 11](H04_VALIDATION_REPORT.md#11-exact-h05-preparation-commands)). Each step has its own owner authorization:
  - the exact image was rebuilt and re-scanned (A2);
  - the ledger is in one authoritative volume (A3, [section 10](H04_VALIDATION_REPORT.md#10-proposed-owner-ledger-migration-procedure-not-executed-for-separate-approval));
  - stage 0 passed without inference (A5).
- **Structured outputs on Groq.** LiteLLM's bundled model map reports `supports_response_schema` True for the exact Groq model (stage 0, check 3). Otherwise skip stages 3 and 4.
  - Since H04.1, LiteLLM's rewrite of such a request is refused **before** dispatch: 403 `zero_cost_policy`, reservation RELEASED, nothing sent ([H04.1 report](H04_1_VALIDATION_REPORT.md)).
  - It is still a stop condition (section 4), and it never proves the model supports strict schemas.
- **Gemini guard.** The continuation guard is on a `provider`-type scope listed by every Gemini target, with window 1860 s and capacity 240. Restart the gateway after any host sleep (H04 report, section 7).
- **Evidence is fresh.** Free-tier, billing and pricing evidence was re-verified **on the day**, for each provider used: `verified_at`, `expires_at` at most 24 hours later, and `pricing_verified_at`. Expired or stale attestations are never extended without re-verifying. If any evidence would expire during a stage, stop before that stage.
- **Ledger backed up.** The owner's existing quota ledger was backed up with every gateway stopped, and is reused: no new database, no reset.
- **Limits decided.** Local limits were decided before the first request (limits freeze on first use). They must admit each stage's **peak** reservation below (section 2) times the concurrency, which is 1 throughout this plan.
- **Capabilities match the stage.** The private registry declares only LIVE capabilities, as in [`config/agent.example.yaml`](../../config/agent.example.yaml). A candidate from [`config/agent.h05-candidates.example.yaml`](../../config/agent.h05-candidates.example.yaml) is merged **only** for the stage that needs it:
  1. after checking the provider's documentation for that exact model;
  2. with a gateway restart.

  If its stage fails, revert it.
- **Client settings.** `max_retries=0` everywhere. Fixed synthetic prompts and the fictional tools from `tests/agent_harness/tools.py` only. One request at a time.

## 2. Stages

Run the stages in this order. A stage starts only if every earlier stage passed or was explicitly skipped.

**First live canary (H05.0).** Stages 1 and 2 together are the first live canary: at most **4** inference requests, executed with the exact commands of [H05.0 report section 9](H05_0_READINESS_REPORT.md#9-exact-first-canary-execution-instructions-prepared-not-executed). Every later stage needs a separate review of the first canary's results and its own owner authorization. The planned stages now total 46 requests; the hard cap stays **48**, the first four included.

**Reading the budget columns.** The figures come from the gateway's estimator, measured on the H01 synthetic paths:
- reserved input is about 1.31–1.42 tokens per byte, plus the full `max_tokens`;
- real prompts with longer instructions reserve more.

The caps are **planning ceilings**: if a reconciled reservation exceeds its stage cap, stop. They are not predictions of provider usage.

| Stage | Scenario | Max requests | Max reserved tokens: stage total (single peak) | `max_tokens` per request | Required capabilities | Expected accounting |
| --- | --- | --- | --- | --- | --- | --- |
| **0** | Readiness without inference (section 2.1) | 0 | 0 | — | — | No reservation |
| **1** | **First live canary, part 1 (H05.0):** Groq two-request tool exchange: OpenAI SDK, `agent-groq`, 1 tool round then a final answer ([`canary_first.py`](../../tests/container_rehearsal/canary_first.py)) | 2 | 10,000 (5,000) | 1,024 | `tool_calling`, `tool_history` (LIVE) | 2 COMMITTED |
| **2** | **First live canary, part 2 (H05.0):** Gemini two-request tool exchange: native continuation, `agent-gemini`, 1 tool round then a final answer, only after part 1 passed and was reviewed | 2 | 10,000 (5,000) | 1,024 | `tool_calling`, `tool_history`, `gemini_signature_policy: required` (LIVE) | 2 COMMITTED |
| **3** | Groq structured answer after tool history: 1 tool round, then a flat strict `json_schema` answer with the history and no `tools`, then the same with `json_object` | 4 | 20,000 (5,000) | 1,024 | + `json_output`, `json_schema_output`, `json_after_tool_history` (candidate) | 4 COMMITTED |
| **4** | Nested and optional schemas on Groq: one schema with local `$defs`, one with a nullable `anyOf` field; each is asked once without history and once after 1 tool round | 6 | 25,000 (5,000) | 1,024 | as stage 3 | 6 COMMITTED |
| **5** | Real frameworks (client image): a LangGraph 3-turn loop on `agent-groq`, then `with_structured_output(..., method="json_schema", strict=True)` (1 request); a LangChain 3-turn loop on `agent-gemini` | 7 | 35,000 (5,000) | 1,024 | stages 1–3 | 7 COMMITTED |
| **6** | Longer loops, only after 1, 2 and 5 pass: a Groq 5-turn loop, then a Groq 10-turn loop only if the 5-turn loop passed, then a Gemini 5-turn loop | 20 | 100,000 (8,000) | 1,024 | stages 1–2 | 20 COMMITTED |
| **7** | OpenRouter tool calling, **only if** a free model and one exact endpoint are confirmed that day to list `tools` and `tool_choice`; `agent-openrouter`, reasoning excluded, 1 tool round then a final answer | 2 | 10,000 (5,000) | 1,024 | + `tool_calling`, `tool_history`, `openrouter_reasoning: exclude` (candidate) | 2 COMMITTED; on failure 1 UNKNOWN and stop |
| **8** | Streaming, **only if** time and quota permit: a Groq 3-turn streaming tool loop with `stream_options.include_usage` | 3 | 15,000 (5,000) | 1,024 | + `streaming`, `tool_call_streaming`, `stream_usage` (declare only after checking) | 3 COMMITTED |
| | **Hard cap** | **48** | | | | |

### 2.1 Stage 0: readiness without inference

Stage 0 sends **no** inference request. Every check must pass, and the owner records each result, before stage 1 is authorized. The commands are in [H04 report section 11](H04_VALIDATION_REPORT.md#11-exact-h05-preparation-commands), steps A1, A2 and A5.

1. **Exact runtime image.**
   - Rebuild from the authorized commit and record the image ID.
   - Verify in that image: Python 3.12.16, `ssl` OpenSSL ≥ 3.5.10, `runtime_supported()` True and SQLite version.
   - Re-run `scripts/validate_docker.sh`, the container rehearsal and the vulnerability scan on that ID.
   - Never reuse an earlier image's results.
2. **Internet-connected namespace isolation.** Start the gateway on its egress network, publishing no port. Then:
   - `docker port` is empty;
   - the trusted client in `--network container:<gateway>` passes the authentication, trust and isolation checks;
   - a separate container on the same network is **refused** at the gateway's address on port 8000.
3. **Exact Groq model compatibility.** Run in the exact image, offline:
   ```sh
   litellm.supports_response_schema(model="groq/<exact model id>")
   ```
   with `LITELLM_LOCAL_MODEL_COST_MAP=True`. It must print `True` before stages 3–4. With `False`, LiteLLM 1.111.1 rewrites `json_schema` into a forced `json_tool_call` tool and drops `strict` (H04.1, F3): skip stages 3 and 4.
4. **Provider documentation and availability.** On the day, from the official pages, check for each provider used:
   - the exact model IDs exist and are available;
   - the capabilities of each stage (tools, tool history, structured outputs and `strict`, Gemini thought signatures);
   - the free-tier rate limits.
5. **Fresh pricing and billing evidence.**
   - Renew `verified_at`, `expires_at` (≤ 24 h) and `pricing_verified_at`.
   - In each console: no payment method or credits that would make usage paid, and the OpenRouter endpoint confirmed.
6. **Authoritative quota ledger.** Verify exactly one authoritative ledger, the volume from H04 report section 10:
   - its read-only inventory matches the recorded post-migration inventory;
   - `integrity_check` is ok;
   - UNKNOWN reservations are reviewed and **never** released without review;
   - no other gateway, host process or old copy can open it.

**Notes on the stages:**
- **Stage 2** keeps the task short, well within the continuation lifetime. Stage 6 keeps the Gemini 5-turn task within 10 minutes.
- **Stage 3:** if Groq's documentation does not list structured outputs for the exact model, skip stages 3 and 4. Agent results then use the fresh-request workaround ([AGENT_GUIDE section 7.3](AGENT_GUIDE.md#73-structured-output-after-tool-history-on-gemini-or-any-target-without-the-capability)), which needs only `json_schema_output` without history. Test it as stage 3b: 1 request, 5,000-token cap.
- **Stage 6:** the Groq 10-turn loop's peak is about 5,720 tokens of input plus 1,024 of output, which is below 8,000. If a local per-minute limit refuses it before dispatch with `local_quota_exhausted`, record that as the F05 measurement and stop the stage. It is not a gateway failure.
- **Stages 7 and 8** are optional. Skip them rather than relax any rule.

## 3. Pass criteria for every stage

- Each response is HTTP 200, with `finish_reason` `tool_calls` on tool rounds and `stop` on the final answer. A `length` result fails the stage.
- Tool-call IDs round-trip. Every tool argument validates against its schema. The application never executed a tool outside the allowlist.
- Structured stages: the answer parses and validates against the requested schema.
- Every reservation of the stage is COMMITTED, with provider-reported usage, and stays within the stage's caps. The remaining capacity drops by exactly the reconciled usage.
- No diagnostic line other than the expected ones. No new `invalid_tool_call` detail code.

## 4. Stop conditions

Stop immediately, record the result, and do not retry.

**Stop the stage and the provider on:**
- any **unexpected UNKNOWN** reservation;
- any **malformed provider response**: 502 `provider_response` (including the `invalid_tool_call` diagnostic) or a missing usage block;
- any **authorization failure**: 401, 403 `zero_cost_policy` of any reason, 403 `no_authorized_target`, or `provider_authentication`;
- any **pricing uncertainty**:
  - a charge or a paid-plan prompt in a provider dashboard;
  - a changed pricing page;
  - evidence about to expire;
  - a `billing_unknown` or `billing_evidence_expired` refusal;
- an upstream 429, `continuation_unavailable`, or an unexpected `local_quota_exhausted` (see the stage 6 note);
- 403 `zero_cost_policy` from an outbound refusal before dispatch (H04.1). Nothing was sent and the reservation was RELEASED, but the request the provider would have received differs from the one the gateway authorized;
- any other unexpected 4xx or 5xx;
- a reservation above the stage cap.

**Stop the whole campaign on:**
- two stage failures;
- any single sign of a charge.

**Never, at any point:**
- paid fallback;
- quota reset, a new ledger, a raised limit or a rotated credential to gain headroom;
- extending stale attestations;
- retrying after an ambiguous outcome.

## 5. Record per request (sanitized: no prompt, body, key or identifier beyond the public alias)

- the stage;
- the alias;
- the HTTP status;
- `finish_reason`;
- the reservation state;
- the reserved tokens against the reconciled usage, and their ratio;
- the latency;
- any diagnostic reason or detail code.

Report every stage as PASS, FAIL, SKIPPED or NOT VERIFIED. Only the owner marks results as LIVE.
