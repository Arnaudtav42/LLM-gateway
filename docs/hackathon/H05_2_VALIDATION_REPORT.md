# H05.2 — Hackathon Quota Migration and Reduced Live Plan: Validation Report

**Status:** **COMPLETE** (owner, 2026-12-11). Stages A, B, C and D are **LIVE VALIDATED** (owner, 2026-12-11, Groq-only scope). Executed and owner-reported on 2026-12-11 following the [H05.2 plan](H05_2_PLAN.md).

**Scope:**
- one provider: Groq, model `openai/gpt-oss-20b`, physical alias `agent-groq`;
- the pin-preserving migration of the local 24 h limits;
- four bounded live stages, 8 requests at most.

**Not in scope:** Gemini (disabled in every H05.2 registry), OpenRouter, streaming, parallel or multiple tool calls per turn, JSON after tool history.

**Who ran what:**
- The owner ran every live and owner-data command.
- The agent prepared and rehearsed the commands on synthetic data, and never accessed credentials, the owner's registries or the owner's ledger.
- Figures below are owner-reported unless marked *observed* (seen by the agent on synthetic data only).
- Private paths, verification times, identifiers and backup hashes are in the owner's private log, not here.

## 1. Migration (T0–T8)

| Step | Result (owner-reported) |
| --- | --- |
| T0–T1: source registry | The H05.3 Gemini registry, the registry the gateway last used. 15 limits, R = 86,400 s, no shared scope |
| T2: Groq console | Re-verified; time V recorded privately |
| T3: three derived registries (R1, REG_BASE, REG_JSON) | Evidence renewed; Gemini definitions unchanged (`gemini_same`) |
| T4: dry run on a copy | READY; no Groq row left after the simulated start |
| T5: backup | Integrity ok, source unchanged |
| T6: maintenance pass | Groq rows pruned by natural retention. Gemini rows handled by natural retention only, never deleted by hand |
| T7: doctor | `quota.agent-groq` OK with 400 / 150,000 |
| T8: start with REG_JSON, Groq only | PASS; stage 0 12/12 PASS |

**Result:** the local Groq limits are **400 requests and 150,000 tokens per rolling 24 h**, under the same limit, scope, target and credential identities. No pin was bypassed, and no identity was created. Gemini keeps 240 requests and 500,000 tokens.

## 2. Live stages

| Stage | Proves | Requests | Tokens | Result |
| --- | --- | --- | --- | --- |
| A | LangGraph multi-turn native tool calling (`StateGraph`, `ToolNode`, `bind_tools`; two lookups, then a final answer) | 3 | 1,109 | PASS, checkpoint PASS |
| B | LangChain explicit tool loop (`bind_tools`, `ToolMessage`, final answer) | 2 | 583 | PASS, checkpoint PASS |
| C | Strict structured output (`with_structured_output`, `json_schema`, `strict=True`, no tools or tool history) | 1 | 466 | PASS, strict JSON schema validated, checkpoint PASS |
| D | Reference worker (`examples/agents/triage_worker.py`, `run_task` pinned to the alias) | 2 | 613 | PASS, worker status `final`, checkpoint PASS, no diagnostics |
| **Total** | | **8 of 8** | **2,771** | All four stages reconciled with the ledger |

**Stage D detail:**

| | Request 1 | Request 2 |
| --- | --- | --- |
| HTTP status | 200 | 200 |
| Result | Valid tool call | Final answer |
| Tokens | 243 | 370 |
| Latency | 694 ms | 504 ms |

**Stage D's first attempt** stopped before dispatch with `ModuleNotFoundError`. The client folder had been built from `tests/container_rehearsal/*.py`, which does not include `examples/agents/triage_worker.py`.
- It sent **0 requests** and created **0 reservations**.
- The cause was reproduced offline in the client image (*observed*).
- The plan now checks the client imports before any stage ([plan](H05_2_PLAN.md) section 4.1).
- After adding the file, stage D was resumed alone, within its own 2-request budget. Stages A–C were not repeated.

**Dispatch proof.** Each stage's checkpoint passed: the ledger held exactly the reported number of new COMMITTED reservations, each consuming exactly the reported usage, with no held slot. The client's own counts are not the proof.

## 3. Final accounting (owner-reported)

| Item | Value |
| --- | --- |
| Requests | 8 successful, 0 failed, 0 UNKNOWN |
| Tokens | 2,771 |
| Local Groq budget left, rolling 24 h (expected) | 392 requests, 147,229 tokens |
| Gateway | Running with REG_JSON, Groq only, kept running for the hackathon application |

## 4. Capabilities now live (Groq `openai/gpt-oss-20b`)

- native tool calling over three turns with LangGraph;
- an explicit LangChain tool loop;
- strict `json_schema` structured output, **without** tools or tool history;
- the reference worker pattern (bounded loop, pinned alias, no retries).

Declared in REG_JSON: `text_generation`, `tool_calling`, `tool_history`, `json_output`, `json_schema_output`.

**Still off:** `json_after_tool_history`, `multiple_tool_calls`, `parallel_tool_calls` and streaming.

## 5. Limitations

- **Provider-side usage is not verified** for H05.2. Nobody has compared the Groq console's request and token counts with these 8 requests yet. The accounting evidence is the gateway ledger only. Billing was not independently verified; the free-tier status rests on the owner's console reading (T2).
- **The hackathon application (Darwin Forensics) has not been integration-tested** with the gateway. The reference worker and the H06 connection check stand in for it ([H06](H06_FREEZE.md) section 3).
- **One request shape per stage** was verified. Larger prompts, longer loops and concurrent tasks are bounded by the local limits but not exercised live. Remember the roughly 5.5 KB per-request body limit at `max_tokens` 1024.
- **Evidence expires 24 h after V.** Every Groq request is then refused, and nothing is sent, until the owner renews it. Renewal needs a gateway restart ([plan](H05_2_PLAN.md) section 3).
- **The local limits are now frozen** at 400 / 150,000 by the new reservations, until every window has passed again.
