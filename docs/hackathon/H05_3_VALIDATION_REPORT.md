# H05.3 — Gemini Live Canary: Validation Report

**Status:** **Executed and owner-reported** (2026-12-10). **Canary usage reconciliation: VALIDATED** (owner, 2026-12-11): the provider console's model-specific requests and tokens match the gateway exactly (section 2.5). Billing was not independently verified: the free-tier status rests on the owner's console reading. One console discrepancy is recorded without an assumed cause (section 2.5).

**Scope:**
- one provider: Gemini, model `gemini-3.5-flash-lite` (the M06 target, identity unchanged), physical alias `agent-gemini`;
- one two-request native tool exchange with thought-signature continuation;
- free tier only, synthetic data only, reachable by the owner only.

**Not in scope:** Groq requests, OpenRouter, frameworks, structured output, streaming, longer loops and both providers in one gateway. All remain NOT VERIFIED live for Gemini.

**Who ran what:**
- The owner ran every live and owner-data command, following the [H05.3 plan](H05_3_GEMINI_PLAN.md) (G0–G8).
- The agent prepared and rehearsed the commands on synthetic data, and never accessed credentials, the owner's registry or the owner's ledger.
- Figures below are owner-reported unless marked *observed* (seen by the agent on synthetic data only).
- Private paths, identifiers, the verification time and backup hashes are kept in the owner's private log, not here.

## 1. Pre-live stages (G0–G6, owner-reported)

| Stage | Result |
| --- | --- |
| G0–G1: variables, registry last used, retention | PASS. No provider shares a quota scope. Retention R = 86,400 s |
| G2: credential binding | PASS after the format correction (section 4): `key_format` `authorization`, suffix matches the console, variable set. No key character printed |
| G3: console re-check and Gemini-only registry | PASS. All three dated Gemini limits renewed. Local limits set to **240 requests and 500,000 tokens per rolling 24 h** (owner choice: the continuation guard of 240, not the proposed 300). Every other definition and identity unchanged |
| G4: dry run on a ledger copy | PASS. Both historical Groq reservations untouched |
| G5: backup before the gateway writes | PASS |
| G6: Gemini-only gateway and stage 0 | 12/12 security checks PASS. No unauthorized reservation |

## 2. Canary execution (G7)

The client ran [`canary_first.py`](../../tests/container_rehearsal/canary_first.py) `agent-gemini` with `--pause-before-request-2`. The owner ran the ledger checkpoint ([`h05_2_checkpoint.py`](../../tests/container_rehearsal/h05_2_checkpoint.py)) at the pause and after request 2.

### 2.1 Requests

| | Request 1: tool call | Request 2: tool result, then final answer |
| --- | --- | --- |
| HTTP status | 200 | 200 |
| Functional result | One valid native tool call | Native tool continuation with the thought signature; final answer present |
| Usage (prompt / completion / total) | 99 / 22 / 121 | 156 / 12 / 168 |
| Latency | 6,999 ms | 644 ms |
| Ledger checkpoint | PASS | PASS |

### 2.2 Final accounting

| Item | Value |
| --- | --- |
| Reservations | 4 COMMITTED: 2 new Gemini, 2 historical Groq (H05.1). 0 UNKNOWN, 0 held slots, 0 cooldowns |
| Gemini consumption | 289 tokens, 2 requests |
| Gemini local budget left (rolling 24 h) | 238 requests and 499,711 tokens |
| Diagnostics | None unexpected |

### 2.3 Shutdown and backup

| Item | Result |
| --- | --- |
| Gateway and dedicated network | Removed; no remaining ledger writer |
| Provider key | Unset |
| Post-Gemini backup | Integrity ok, source unchanged, inventory check PASS, all four reservations present. Hash in the owner's private log. **This is now the only valid restore point** |
| Gemini registry | Its private path is recorded in the owner's log. **It is the registry the gateway last used**, and therefore the source of every next registry (section 5) |

### 2.4 Dispatch proof

The client's count is not proof of what reached the provider. The dispatch count rests on the 2 new ledger reservations, confirmed by the two checkpoints, and on the provider console (section 2.5).

### 2.5 Provider console confirmation (owner-reported, 2026-12-11)

| Console item (Google AI Studio) | Value | Gateway | Match |
| --- | --- | --- | --- |
| Tier | Free | — | — |
| Requests, model-specific chart (`gemini-3.5-flash-lite`) | 2 | 2 reservations | Yes |
| Input tokens | 255 | 99 + 156 = 255 prompt tokens | Yes |
| Output tokens | 34 | 22 + 12 = 34 completion tokens | Yes |
| Success rate | 100% | 2 × HTTP 200 | Yes |

**Discrepancy (recorded, cause not determined):** the console's global API request counter shows **3** requests, while the model-specific chart shows **2**. The gateway ledger holds exactly 2 Gemini reservations, and no Gemini request is known to have been sent outside it. This report does not assume what the third count represents. If it matters, the owner can compare the counter's breakdown by method or time in AI Studio.

**Not claimed:** independent billing verification. The free-tier and no-billing status is the owner's console reading only.

The screenshots are private and not part of the repository.

## 3. Findings

1. **Native Gemini tool continuation works live** (owner-reported). The reply to request 1 carried a thought signature; the gateway restored it on request 2, and the provider accepted the continuation. Missing-signature behaviour was not observed live: it stays undocumented by the provider. The gateway still fails closed on it (observed offline: 502, UNKNOWN).
2. **Authorization keys work on the native endpoint** (owner-reported). The `AQ.` key, passed unchanged in `x-goog-api-key`, was accepted on `generateContent`. Its use on Google's OpenAI-compatible endpoint stays unverified; the Gemini target never uses that endpoint.
3. **Gemini did not touch Groq's accounting.** The two Groq rows are unchanged, and no Groq limit was referenced. The [Groq migration](H05_2_PLAN.md) is not delayed, provided its registries are derived from the Gemini registry (section 5).
4. **Small requests are cheap.** The exchange used 289 tokens. The 240-request limit, not the 500,000-token budget, binds first.
5. **Latency.** Request 1 took 7.0 s, request 2 0.6 s. Use a client timeout of at least 30 s, as for Groq.

## 4. Code change (committed locally: `1863033`, `fix(h05.3): recognize Gemini authorization keys in the binding check`)

**Cause:** AI Studio creates authorization keys (`AQ.`) by default since 2026-05-28. The G2 binding check in [`scripts/h05_registry.py`](../../scripts/h05_registry.py) recognized only standard `AIza` keys, and reported `provider_key_shape: false` for the owner's valid key.

**Change** (operational helper only; no runtime change, the validated H05 image is unchanged):
- the check recognizes standard (`AIza`, 39 characters) and authorization (`AQ.` plus at least 20 URL-safe characters) keys;
- it reports `key_format` and a note that the format is a heuristic, not proof of authentication;
- the console-suffix check is unchanged.

**Tests** (fake keys only), in [`test_h05_3_gemini.py`](../../tests/integration/test_h05_3_gemini.py):
- both formats are recognized; other shapes are refused;
- the exit code is correct and no key character is printed;
- the real credential resolver and native adapter send both formats unchanged in `x-goog-api-key`, never in the URL or an `Authorization` header;
- the key appears in no reply, error or log, also on a 401.

The H03 config secret scan also looks for `AQ.` keys.

**Checks before the commit (observed):**
- full suite `.venv-local`: 1549 passed, 10 skipped;
- full suite `.venv-agents`: 1583 passed;
- Ruff check and format: PASS;
- `git diff --cached --check` and the privacy scan: PASS;
- gitleaks (pinned digest) on the staged files: no leaks.

## 5. Consequences for tomorrow (H05.2 Groq migration)

The [H05.2 plan](H05_2_PLAN.md) is updated for the state this canary left:

- **Source registry:** T0 sets `REG_DIR` to the Gemini registry. Deriving from the Stage D registry would put Gemini back at 20 / 20,000 while its two rows pin 240 / 500,000. The gateway would then refuse to start (`active_limit_modified`); this fails safe, but blocks the migration.
- **Gemini capacities:** the derive tool keeps every Gemini definition unchanged. A new check after T3 (`gemini_same`) compares the Gemini target and its five limits between the source and each derived registry, and stops on any difference. *Observed* on synthetic registries in bash and zsh: `GEMINI UNCHANGED: 5 limits` when derived from the Gemini registry, `STOP` when derived from the Stage D registry.
- **Gemini rows:** the maintenance pass prunes only reservations that ended more than 24 h earlier. The Groq rows age out from 2026-12-11T16:02:18Z. The two Gemini rows stay until 24 h after the canary's last reservation ended; the exact time is in the owner's log. **If T6 runs before that time, both Gemini rows are kept,** and T4 and T6 must show them. If T6 runs later, retention prunes them as designed, as it did for the 24 historical rows in H05.1. They stay in the post-Gemini backup; nothing is lost and Groq is unaffected.
- **Gemini evidence:** it expires 24 h after the G3 verification time. From then on, Gemini is refused until renewed, and the doctor's `quota.limit_evidence` lists 5 limits not current instead of 2. This does not affect Groq.
- **Gemini after the migration:** the Groq registries keep Gemini disabled. Using Gemini again needs a Gemini registry derived from the registry then in use, with renewed evidence, and a gateway restart. One gateway runs one provider; both together is not prepared.

## 6. Limitations

**Verified live (owner-reported):** one model, one two-request exchange with tool continuation, and an authorization key on the native endpoint.

**Still NOT VERIFIED live for Gemini:**
- loops longer than two turns;
- LangChain and LangGraph;
- structured output and streaming (not declared);
- the provider's behaviour without a thought signature;
- restart or continuation-store expiry during a real task.

**Use rule (unchanged):** Gemini free tier is for the owner's private development with synthetic data only, and is never reachable by other users ([plan](H05_3_GEMINI_PLAN.md), section 1.2).
