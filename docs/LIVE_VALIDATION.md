# Owner-operated live validation (M06)

This is an incremental, owner-run procedure. The assistant does not run it, read credentials or see responses. Run each phase only after the previous one has passed. **Stop at the first unexpected denial, error, charge or provider behavior.** Never paste a key into chat, a file or a command argument.

**Budget:** at most **21 provider requests** in total (19 required plus 2 optional), each with at most 64 output tokens, using only the fixed non-sensitive prompts in `examples/`. Every phase lists its own budget.

| Phase | What | Requests |
| --- | --- | --- |
| 0 | One-time preparation (no inference) | 0 |
| 1 | Groq basic text | 1 |
| 2 | Gemini basic text (OpenAI-compatible endpoint) | 1 |
| 3 | OpenRouter basic text | 1 |
| 4 | Two-turn tool workflows: Groq, Gemini native metadata, OpenRouter (+ optional LangChain) | 6 (+2) |
| 5 | Streaming: text on all three; tool-call streaming on Groq/OpenRouter only | 5 |
| 6 | Routing: virtual alias, capability-aware selection, local exhaustion → alternative | 5 |
| 7 | Accounting and billing comparison (no inference) | 0 |

## Rules that the gateway enforces (plan around them)

- **Registry and evidence are read at startup.** Restart the gateway (`stop_gateway; start_gateway`) after every edit of `config/gateway.local.yaml`.
- **Owner-attested evidence lasts at most 24 hours.** To renew, verify again, then set a new `verified_at`/`expires_at` **and** re-stamp the model's `pricing_verified_at` at or after the new `verified_at`. Otherwise the request is denied (`zero_cost_policy`). Never just move dates forward.
- **Quota limits freeze on first use.** Once a provider's scope has served a request, changing or adding limits for that scope in the same database is refused (`quota_configuration`, fail closed). Decide that provider's limits **before** its first request. If they must change later, use a new database file name (`ZEROCOST_QUOTA_DATABASE`) and note it in your results. Enabling a *new* provider later in the same database is fine.
- **The owner-attested path requires `payment_method: none`.** An account with a registered payment method (or OpenRouter credits) is refused by design. Keep that provider disabled.
- Disabled providers need no key; press Enter at their prompt.

## Phase 0 — Preparation (once, no inference)

1. Create your private registry from the sanitized template. `-n` never overwrites an existing file, and the target is Git-ignored:

   ```zsh
   cd /path/to/zero-cost-llm-gateway
   cp -n config/live-validation.example.yaml config/gateway.local.yaml
   git check-ignore -q config/gateway.local.yaml && echo 'ignored: OK'
   ```

2. Timestamp helper. Run it **when you finish verifying a provider** and paste the three values:

   ```zsh
   .venv-local/bin/python -c "from datetime import datetime,timedelta,timezone as z; t=datetime.now(z.utc).replace(microsecond=0)-timedelta(minutes=2); print('verified_at:        ', t.isoformat()); print('pricing_verified_at:', (t+timedelta(minutes=1)).isoformat()); print('expires_at:         ', (t+timedelta(hours=23)).isoformat())"
   ```

3. Open one clean shell for the whole session. Keep it open between phases.

   ```zsh
   env -i PATH=/usr/bin:/bin HOME="$HOME" TERM="${TERM:-dumb}" /bin/zsh -f
   cd /path/to/zero-cost-llm-gateway
   umask 077
   ask_key() { local v; read -rs "v?$1 key (hidden, Enter to skip): "; print; typeset -g "$2=$v"; }
   ZC_GROQ_KEY= ZC_GEMINI_KEY= ZC_OPENROUTER_KEY=
   ZEROCOST_GATEWAY_API_KEY="$(.venv-local/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
   export ZEROCOST_GATEWAY_API_KEY
   export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3
   export ZEROCOST_EXECUTION_MODE=live ZEROCOST_LIVE_INFERENCE_ENABLED=true
   export ZEROCOST_PAID_FALLBACK_ENABLED=false ZEROCOST_VERIFICATION_SOURCE=owner_attested
   export ZEROCOST_SMOKE_CONFIRM=I_HAVE_VERIFIED_FREE_BILLING

   start_gateway() {   # provider keys go only into the gateway process environment
     ZC_GROQ_KEY="$ZC_GROQ_KEY" ZC_GEMINI_KEY="$ZC_GEMINI_KEY" ZC_OPENROUTER_KEY="$ZC_OPENROUTER_KEY" \
       .venv-local/bin/python -m zerocost_gateway.local_server &
     GATEWAY_PID=$!
     for i in {1..30}; do curl --noproxy '*' -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && break; sleep 1; done
     curl --noproxy '*' -fsS http://127.0.0.1:8000/health >/dev/null 2>&1 && print 'gateway up' || print 'gateway NOT healthy: stop'
   }
   stop_gateway() { kill "$GATEWAY_PID" 2>/dev/null; wait "$GATEWAY_PID" 2>/dev/null; }
   preflight() {   # no inference: lists only aliases that pass every guard (header sent via stdin, not argv)
     print -r -- "Authorization: Bearer $ZEROCOST_GATEWAY_API_KEY" |
       curl --noproxy '*' -fsS -H @- http://127.0.0.1:8000/v1/models; print
   }
   accounting() {  # local, read-only; no credentials, no provider calls
     .venv-local/bin/python -m zerocost_gateway.cli quotas status
     /usr/bin/sqlite3 -readonly "$ZEROCOST_QUOTA_DATABASE" \
       "SELECT target_id, state, count(*) FROM reservations GROUP BY 1,2;" \
       "SELECT count(*) AS unbound FROM reservations WHERE logical_request_id IS NULL OR target_id IS NULL OR target_fingerprint IS NULL;" \
       "SELECT r.target_id, e.limit_id, sum(e.reserved), sum(e.consumed) FROM entries e JOIN reservations r ON r.id=e.reservation_id GROUP BY 1,2;"
   }
   ```

4. After every edit, validate the file offline. This resolves no credentials and makes no request:

   ```zsh
   .venv-local/bin/python -c 'import os; from zerocost_gateway.config.registry import load_config; print("enabled:", load_config(os.environ["ZEROCOST_REGISTRY_FILE"]).list_public_models())'
   ```

## Phase 1 — Groq basic text (1 request)

The M01 Groq smoke used the legacy environment path. This phase is the first live test of the registry → quota → bound-dispatch path.

**Verify today, for your account** (record a private note; its ID becomes `evidence_reference`):
- The plan is Free, there is no payment method, and usage cannot be charged even after the free limits: [billing FAQ](https://console.groq.com/docs/billing-faqs) plus your console billing page.
- The exact model ID is available: [models](https://console.groq.com/docs/models). M01 used `openai/gpt-oss-20b`; re-verify it, do not assume.
- Its context window, maximum output tokens (≥ 64 for later phases), and zero price for your plan.
- Your organization's actual limits for that model: console *Limits* page and [rate limits](https://console.groq.com/docs/rate-limits).

**Edit the Groq entries of `config/gateway.local.yaml`** (angle brackets are values you verified; keep every other provider disabled):

```yaml
providers:   - {id: groq, ..., enabled: true}
accounts:    - {id: owner-groq, ..., enabled: true, billing_policy: free_only, authorization_status: authorized}
credentials: - {id: owner-groq-key, ..., enabled: true}
models:      # owner-groq-model
    external_model_id: groq/<verified-model-id>
    enabled: true
    context_window: <verified>
    maximum_output_tokens: <verified, at least 64>
    prompt_price: 0
    completion_price: 0
    request_price: 0
    pricing_verified_at: "<pricing_verified_at from helper>"
quota_limits: owner-groq-requests and owner-groq-tokens -> enabled: true
  # Optional, decide NOW (limits freeze on first use): add your console's real limits, e.g.
  # - {id: owner-groq-provider-rpd, scope_id: owner-groq-account-scope, metric: REQUESTS, capacity: <from console>,
  #    window: {type: rolling, duration_seconds: 86400}, accounting_basis: actual, source: operator,
  #    source_reference: <private note id>, verified_at: "<...>", expires_at: "<...>", enabled: true}
verification_evidence:   # owner-groq-evidence
    free_tier_verified: true
    billing_protection_verified: true
    no_charge_confirmed: true
    account_plan: free
    payment_method: none
    local_development_authorized: true
    evidence_reference: <private note id, 12+ chars, no secrets>
    verified_at: "<verified_at from helper>"
    expires_at: "<expires_at from helper>"
targets:     # owner-groq-target
    quota_scopes_verified: true
    enabled: true
policies: {free_only: true, live_enabled: true, paid_fallback_enabled: false}
```

**Run:**

```zsh
# validate offline (Phase 0 step 4): expect enabled: ('smoke-groq',)
ask_key Groq ZC_GROQ_KEY
start_gateway
preflight                     # expect "smoke-groq" in data; if absent, STOP: a guard check failed
.venv-local/bin/python examples/smoke_groq.py --model smoke-groq
accounting
```

**Pass:** `Gateway status: 200`, `Model: smoke-groq`, a short text, and usage (or "unavailable"). `accounting` shows one `owner-groq-target COMMITTED` and `unbound = 0`. Within a day the request appears in Groq's usage view at $0.

## Phase 2 — Gemini basic text (1 request)

**Verify:** the API key's Google Cloud project and its billing status (the free tier applies only as stated on the [pricing page](https://ai.google.dev/gemini-api/docs/pricing); confirm your project's tier in Google AI Studio); the exact model ID ([models](https://ai.google.dev/gemini-api/docs/models)); context and output limits; zero price; and your project's limits for that model ([rate limits](https://ai.google.dev/gemini-api/docs/rate-limits), AI Studio). Free-tier content may be used by Google to improve services, so the fixed example prompts are deliberately non-sensitive.

**Edit:** as in Phase 1 for `gemini`, `owner-gemini`, **`owner-gemini-project`**, `owner-gemini-key`, `owner-gemini-model` (`external_model_id: gemini-<verified-id>`), the two `owner-gemini-*` limits, `owner-gemini-evidence` and `owner-gemini-target`. Do **not** set `gemini_signature_policy` yet: this phase tests the OpenAI-compatible endpoint, and Phase 4 tests the native one.

```zsh
stop_gateway
ask_key Gemini ZC_GEMINI_KEY
start_gateway && preflight    # expect smoke-groq and smoke-gemini
.venv-local/bin/python examples/smoke_groq.py --model smoke-gemini
accounting
```

## Phase 3 — OpenRouter basic text (1 request)

**Verify:** the account has no payment method or credits (otherwise stop: the owner-attested path refuses it); BYOK is disabled; the exact `:free` model and the **single** upstream endpoint you approve (model page, providers list), its zero prompt, completion and request pricing ([pricing](https://openrouter.ai/pricing)); and the free-model limits for your account. Upstream providers have their own data policies.

**Edit:** the OpenRouter entries as in Phase 1, plus `byok_disabled: true`, and the **same** endpoint slug in `owner-openrouter-evidence.upstream_provider` and `owner-openrouter-target.openrouter_provider`. `openrouter/auto` and `openrouter/free` are rejected.

```zsh
stop_gateway
ask_key OpenRouter ZC_OPENROUTER_KEY
start_gateway && preflight    # expect all three physical aliases
.venv-local/bin/python examples/smoke_groq.py --model smoke-openrouter
accounting
```

## Phase 4 — Two-turn tool workflows (6 requests, +2 optional)

**Verify per model** in official documentation ([Groq tool use](https://console.groq.com/docs/tool-use/overview), [Gemini function calling](https://ai.google.dev/gemini-api/docs/function-calling) and [thought signatures](https://ai.google.dev/gemini-api/docs/thought-signatures), [OpenRouter tool calling](https://openrouter.ai/docs/guides/features/tool-calling) and the model's supported parameters). Then set **in both** `upstream_capabilities` and `gateway_capabilities`: `tool_calling: true`, `tool_history: true`. For Gemini also set `gemini_signature_policy: required` (or `optional`, only if documented for that model). Restart.

```zsh
stop_gateway; start_gateway && preflight
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-groq --tool-choice auto --live
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-gemini --tool-choice auto --live
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-openrouter --tool-choice auto --live
accounting
```

**Pass:** each prints one `lookup_weather` call, the local synthetic result and a final response, with two `COMMITTED` reservations per provider. For Gemini, the second turn succeeding is the evidence that the original signed native parts were replayed. `continuation_unavailable` means they were not: stop and report. If a model answers without calling the tool, the example stops after one request; record that as model behavior.

*Optional LangChain (2 requests):* needs `required_tool_selection: true` (both sections) on that model. **Groq or OpenRouter only**: the example forces `required`, which is disabled for Gemini.

```zsh
.venv-local/bin/python examples/langchain_tool_agent.py --model smoke-groq --live
```

## Phase 5 — Streaming (5 requests)

Set `streaming: true` (both sections) on each verified model, then restart. For C4, also set `tool_call_streaming: true` and `required_tool_selection: true` on Groq or OpenRouter only.

```zsh
stop_gateway; start_gateway && preflight
for m in smoke-groq smoke-gemini smoke-openrouter; do .venv-local/bin/python examples/openai_stream.py --model $m --live; done
.venv-local/bin/python examples/openai_stream.py --model smoke-groq --tools --live        # C4; never Gemini
.venv-local/bin/python examples/openai_stream.py --model smoke-openrouter --tools --live  # C4
accounting
```

**Pass:** incremental text, or a reconstructed (never executed) tool call, then normal termination, with one `COMMITTED` reservation each. A denial for an unasserted capability is the correct result when nothing reached the provider.

## Phase 6 — Routing (5 requests)

Set `enabled: true` on `virtual_models: smoke-auto` and restart.

```zsh
stop_gateway; start_gateway
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-auto --owner-local   # no inference
.venv-local/bin/python examples/smoke_groq.py --model smoke-auto                           # D1: 1 request
.venv-local/bin/python examples/openai_tool_agent.py --model smoke-auto --tool-choice auto --live   # D2: 2 requests
```

**Pass:** D1's `Model:` is the physical alias that `inspect` predicted. D2 selects a tool-asserted target and pins turn two to the returned physical alias.

**D3 local exhaustion → authorized alternative (2 requests).** This uses a separate registry copy and database; no real quota is exhausted, and 429 fallback stays disabled. The snippet is verified offline by `test_completed_live_template_and_routing_snippet_behave_as_documented`.

```zsh
stop_gateway
cp -n config/gateway.local.yaml config/gateway.routing.local.yaml
# Append to the matching top-level lists of config/gateway.routing.local.yaml:
#   quota_scopes:     - {id: smoke-exhaustion, provider_id: groq, scope_type: credential, entity_ids: [owner-groq-key]}
#   quota_limits:     - {id: smoke-exhaustion-requests, scope_id: smoke-exhaustion, metric: REQUESTS, capacity: 1, window: {type: rolling, duration_seconds: 86400}, accounting_basis: actual, source: local, enabled: true}
#   routing_profiles: - {id: smoke-priority, strategy: balanced, weights: {priority: 1}, max_provider_attempts: 1, max_candidate_evaluations: 3, deadline_seconds: 30, allow_rate_limit_fallback: false}
#   virtual_models:   - {id: smoke-route, routing_profile_id: smoke-priority, target_ids: [owner-groq-target, owner-gemini-target], enabled: true}
export ZEROCOST_REGISTRY_FILE=config/gateway.routing.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-routing.sqlite3
start_gateway
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-route --owner-local   # predicts smoke-groq
.venv-local/bin/python examples/smoke_groq.py --model smoke-route                           # Model: smoke-groq
.venv-local/bin/python -m zerocost_gateway.cli routing inspect smoke-route --owner-local   # smoke-groq excluded (quota)
.venv-local/bin/python examples/smoke_groq.py --model smoke-route                           # Model: smoke-gemini
.venv-local/bin/python examples/smoke_groq.py --model smoke-groq                            # 429 local_quota_exhausted, no provider call
accounting                                                                                  # exactly 2 COMMITTED
stop_gateway
export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml ZEROCOST_QUOTA_DATABASE=data/m06v-smoke.sqlite3
```

The `{priority: 1}` weights are deliberate. With default balanced weights, the 1-request scope zeroes Groq's quota-headroom score, so Gemini would win the first request.

## Phase 7 — Accounting and billing (no inference)

1. Run `accounting` against both databases. Expect `unbound = 0`, one `COMMITTED` reservation per request that reached a provider, no reservation for denials, and **no `UNKNOWN`**. Investigate any `UNKNOWN` per [M05 recovery](M05_SECURITY.md#manual-recovery-of-uncertain-concurrent-slots); never delete or reset the database.
2. Per provider, compare local request counts with the provider's records: Groq console usage, Google AI Studio usage for the project, OpenRouter Activity. Token totals are approximate: local `consumed` uses provider-reported usage when supplied.
3. Independently confirm **$0** on each billing page: Groq Free plan with no charges; no billing or charges on the Gemini key's Google Cloud project; OpenRouter Activity cost $0 with an unchanged balance. Check again the next day, because dashboards lag.

## Shutdown (after every session)

```zsh
stop_gateway
unset ZC_GROQ_KEY ZC_GEMINI_KEY ZC_OPENROUTER_KEY ZEROCOST_GATEWAY_API_KEY ZEROCOST_SMOKE_CONFIRM GATEWAY_PID
exit
```

Then set `policies.live_enabled: false` in `config/gateway.local.yaml` (or let the evidence expire). Keep `data/m06v-*.sqlite3` (Git-ignored) as evidence.

## What to report back

For each phase: the date and time (UTC), alias, `Gateway status`/HTTP status, the selected `Model:`, usage lines, the `accounting` output, and the dashboard and billing observations. Do not include keys, the gateway key, or response text you consider sensitive. These results will be recorded as **owner-reported** live evidence. M06 can then be reviewed for validation; M07 starts only after that.
