# H05.1 — First Groq Live Canary: Validation Report

**Status:** **VALIDATED** (owner, 2026-12-10, Groq-only scope). Executed and owner-reported on 2026-12-10. The owner's provider-console acceptance criterion was met on 2026-12-10 at about 16:17 UTC (section 2.4).

**Scope:**
- one provider: Groq, model `openai/gpt-oss-20b`, physical alias `agent-groq`;
- one two-request native tool exchange: request 1 with the tool, request 2 with the tool result.

**Not in scope:** Gemini, OpenRouter, frameworks, structured output, streaming and longer loops. All remain NOT VERIFIED live.

**Who ran what:**
- The owner ran every live and owner-data command.
- The agent prepared the commands, rehearsed them on synthetic data, and never accessed credentials, the owner's registry or the owner's ledger.
- Figures below are owner-reported unless marked *observed* (seen by the agent on synthetic data only).

## 1. Pre-live stages (H05.0 owner prerequisites)

| Stage | Result (owner-reported) |
| --- | --- |
| Read-only inventory of both M06 ledgers | `m06v-smoke`: schema v4, integrity ok, 24 reservations (14 COMMITTED, 10 UNKNOWN, 4 of them holding a slot). `m06v-routing`: schema v3, 2 COMMITTED, archived read-only. No shared reservation or request ids; 15 shared limit ids with identical definitions. All historical windows (60 s and 86400 s rolling) expired. The pre-M06.2 backups are copies |
| Held slots (Step A) | 4 UNKNOWN slots: Gemini 3, OpenRouter 1, Groq 0. No `CONCURRENT_REQUESTS` limit exists, so they constrained nothing. None released manually |
| Named-volume migration | Source identical to the reviewed inventory. Backup integrity ok. Validated image. Volume `zcgw-owner-ledger`, file 0600 uid 10001, `VOLUME IDENTICAL TO BACKUP`. Old path retired behind a mode-000 placeholder. Routing archive and backups read-only |
| Groq console (Stage C) | Plan Free, spend $0, no payment method; model listed. Limits: 30 RPM, 1000 RPD, 8000 TPM, 200000 TPD. All six historical Groq limits compatible |
| Private registry (Stage D) | Derived from the M06 registry. Only `agent-groq` enabled. 4 dated Groq limits renewed. All limit ids, enforcement fields, scopes and identities unchanged. Mode 0600. Evidence 2026-12-10T15:17:07Z to 2026-12-11T15:17:07Z |
| Read-only doctor (Stage E) | Configuration, evidence, ledger and `quota.agent-groq`: OK. Two expected exceptions: `quota.reservations` WARNING (the 4 historical UNKNOWN slots) and `quota.limit_evidence` ERROR (5 expired dated limits, all on disabled Gemini and OpenRouter targets) |

## 2. Canary execution

**Runtime:**
- image `sha256:3e7cb492dcbf8eb75ddf79633ee93c6f3436b33feb966d430464c7074423d934`, started with `python -m zerocost_gateway.local_server`;
- loopback only, no published port, read-only root, all capabilities dropped;
- only the Groq key and the gateway key in the container;
- `max_tokens` 1024, provider retries 0, no streaming, cache, storage, recording, audit or paid fallback;
- synthetic prompt and tool (`lookup_record` on the fictional record `rec-007`).

**Startup retention.** At startup, the gateway's retention cleanup removed the 24 historical rows. Every window that could count them had passed, and no concurrency limit kept them. The ledger then showed no reservation before the canary. This is designed behaviour, not a reset: the full history stays in the migration backup.

### 2.1 Stage 0 (no inference)

| Check | Result |
| --- | --- |
| 12 boundary checks of `client_checks.py production`: loopback bind, health, alias list, forwarded header denied, missing, invalid and wrong-scheme keys refused, completion without a valid key refused, output cap enforced before dispatch, no secret in the client environment, no ledger or registry mount, no access to the gateway's process environment | 12/12 PASS |
| Gateway reachable from the Docker network | Refused |
| Reservations created by stage 0 | 0 |

### 2.2 Requests

The client ran [`canary_first.py`](../../tests/container_rehearsal/canary_first.py) with the new `--pause-before-request-2` checkpoint (section 4). The owner checked request 1's ledger reservation before allowing request 2.

| | Request 1: tool call | Request 2: tool result, then final answer |
| --- | --- | --- |
| HTTP status | 200 | 200 |
| Functional result | One valid native `lookup_record` call (`finish_reason` `tool_calls`) | Final answer present, no further tool call (`finish_reason` `stop`) |
| Usage (prompt / completion / total) | 175 / 77 / 252 | 222 / 109 / 331 |
| Reserved tokens | 1,662 | 2,176 |
| Latency | 5,349 ms | 815 ms |
| Reservation | COMMITTED, no slot held | COMMITTED, no slot held |

**Estimator check.** Request 1's reservation (1,662) equals the agent's offline prediction for this request: estimated input 638 plus `max_tokens` 1024. Request 2 reserved 2,176, against a predicted 2,148. The difference is the provider-generated assistant turn sent back in the history, whose exact size could not be known in advance.

### 2.3 Final accounting

| Item | Value |
| --- | --- |
| Reservations | 2 COMMITTED; 0 UNKNOWN, 0 held slots, 0 outstanding, 0 cooldowns |
| Tokens | 583 consumed, out of 3,838 reserved; 3,255 released at reconciliation |
| Quota limits | All six reconciled. Local rolling 24 h budget left: 18 requests and 19,417 tokens (20,000 − 583) |
| Ledger | Schema v4, integrity ok. No unexpected gateway diagnostics |
| Shutdown | Gateway container and network removed; no remaining ledger writer; provider key unset |
| Post-canary backup | Integrity ok, source unchanged, inventory check PASS. SHA-256 kept in the owner's private log. This is the only valid restore point from now on |

The client's own count of responses is not proof of how many requests reached Groq. The dispatch count rests on the 2 ledger reservations plus the Groq console (section 2.4).

### 2.4 Provider console confirmation (owner-reported, about 16:17 UTC on 2026-12-10)

| Console item | Value |
| --- | --- |
| Model | `openai/gpt-oss-20b` |
| Requests on 2026-12-10 | Exactly 2: matches the 2 ledger reservations |
| Spend shown | $0.00 USD; projected cost under $0.01 |
| Billing | The provider states that nothing is billed until the account is upgraded |

The owner reviewed console screenshots. They are private and are not part of the repository.

## 3. Findings

1. **The pin-preserving path works.** The H05 registry reused every M06 limit, scope and target identity; only the evidence fields and the alias changed. The ledger accepted it without a pin conflict.
2. **The local 24 h limits are the binding constraint.** They are 20 requests and 20,000 tokens, while the provider allows 1000 requests a day and 200,000 tokens a day. The [H05.2 plan](H05_2_PLAN.md), section 2, gives a migration that keeps the pins.
3. **The local per-minute token limit (8,000) caps the size of a single request.** Each reservation is the input estimate (1.25 × request bytes) plus `max_tokens`. With `max_tokens` 1024, the request body (messages plus tool definitions) must stay under about 5.5 KB, or it is refused locally. See the [integration guide](APP_INTEGRATION_GUIDE.md).
4. **Latency.** Request 1 took 5.3 s, request 2 0.8 s. Request 1 includes reasoning. Use a client timeout of at least 30 s.

## 4. Code change (committed locally: `d4d9c5f`, `test(h05.1): add owner checkpoint between canary requests`)

**What changed:**
- [`canary_first.py`](../../tests/container_rehearsal/canary_first.py) gains an opt-in `--pause-before-request-2` flag.
- After a passing request 1, which must then also report valid usage, the script waits on stdin. The conversation stays in memory.
- Only the exact line `CONTINUE` sends request 2. Any other input, end of input or an unreadable stdin stops it.
- A failing request 1 never reaches the pause.
- Without the flag, behaviour is unchanged. Test tooling only; no production code changed.

**Tests:** 16 new parametrized cases in [`test_canary_first_h050.py`](../../tests/integration/test_canary_first_h050.py). The commit message says 15; the count above is the correct one. They cover:
- continuation preserves the conversation;
- five non-`CONTINUE` answers stop;
- a broken stdin stops;
- five request-1 failures never read stdin;
- absent or zero usage stops;
- two invalid argument forms are refused.

**Checks before the commit (observed):**
- full suite `.venv-local`: 1523 passed, 9 skipped;
- Ruff check and format: PASS;
- `git diff --cached --check`: PASS;
- privacy scan: PASS;
- gitleaks (pinned digest): no leaks;
- the pause through `docker run -i` and `tee` in the client image, against a synthetic loopback server: `CONTINUE` sent 2 calls; any other answer, or a closed stdin, sent 1.

## 5. Limitations

**Verified live (owner-reported):** one model, one two-request exchange.

**Still NOT VERIFIED live:**
- loops longer than two turns;
- LangChain and LangGraph;
- structured output;
- streaming;
- Gemini and OpenRouter.

**Evidence:** it expires 2026-12-11T15:17:07Z. Any later Groq use needs renewed evidence ([H05.2 plan](H05_2_PLAN.md), section 3).
