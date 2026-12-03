# M02 registry and owner setup

> M05 requires verified context, explicit supported parameters, and OpenRouter zero per-request pricing; see [security migration](M05_SECURITY.md). M04 adds optional registry-only virtual aliases; see [routing setup](M04_ROUTING.md). M03 adds mandatory persistent quota configuration before either registry or legacy live execution. Complete [M03 quota setup](M03_QUOTAS.md) first; without it the steps below fail closed.

The checked-in [illustration](../config/gateway.example.yaml) is deliberately disabled: its aliases and models are fictitious, its pricing is unknown, and it supplies no verification evidence. Configuration is read once at startup, using safe YAML with duplicate keys and unknown fields rejected. Reference IDs are internal aliases, not email addresses. Never put keys in YAML. Restart to pick up edits. The original M01 environment workflow, including `.env.owner-local` and its guard, is unchanged when `ZEROCOST_REGISTRY_FILE` is unset; it does not automatically migrate evidence to the registry. Never copy Groq evidence to another provider, account, project, credential or model.

## Construct a private configuration

1. Copy the illustration to `config/gateway.local.yaml` (ignored by Git). Choose your own internal IDs. Set `ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml` in the gateway process. The file is not bundled into the Docker image; a Docker deployment must mount it read-only and set the matching in-container path.
2. For each desired target, explicitly enable its provider, account, optional project, credential, model and target. Set `account.authorization_status: authorized` and `account.billing_policy: free_only` only after verifying them. Set `credential.secret_reference` to the exact environment-variable name that will hold that account's key; never put the key itself into the file. A project on the credential and target must match exactly. Each public alias names exactly one target. Add entries for more accounts, credentials or models by duplicating the relevant entries with unique IDs. One provider may have many models; an account may have several credentials. There is no automatic selection or rotation.
3. Set the verified exact external model ID (Groq uses the LiteLLM `groq/` prefix, Gemini uses `gemini-…`, OpenRouter uses `publisher/model`), `maximum_output_tokens`, `upstream_capabilities.text_generation: true`, `prompt_price: 0`, `completion_price: 0` and `pricing_verified_at` to facts verified for that specific account and model. These price fields represent the applicable verified free execution, not assumed list prices. Keep unverified metadata absent. For later agent capabilities and their explicit assertions, see [M06](M06_AGENT_COMPATIBILITY.md). Unknown price, bounds or eligibility blocks live requests.
4. Add a unique target-bound entry to `verification_evidence` with `id`, `provider_id`, `account_id`, optional `project_id` (null when absent), `credential_id`, `model_id`, `source` (`owner_attested` or `provider_verified`), `free_tier_verified: true`, `billing_protection_verified: true`, `no_charge_confirmed: true`, `account_plan: free`, a non-secret `evidence_reference`, an official HTTPS `documentation_reference`, and timezone-aware `verified_at` and `expires_at`. Point `target.verification_evidence_id` to it. Do not mark something provider-verified without independent provider evidence. Evidence is valid at most 30 days; pricing verification must occur between its beginning and now. Recheck rather than extending expired evidence. The software does not independently establish that an attestation or external billing protection is true.
5. For owner-attested local use additionally set `payment_method: none`, `local_development_authorized: true`, and an expiry at most 24 hours after verification. The local launcher and a loopback client without forwarded headers are required. The account/model must be verified to be unable to incur inference charges even after free limits. For OpenRouter also set `byok_disabled: true`, `upstream_provider` to the exact approved endpoint slug and target `openrouter_provider` to that same slug (e.g. `provider/variant`, not a broad provider). Independently verify account BYOK is disabled, explicit model pricing is free, and billing controls are effective. `openrouter/auto` and `openrouter/free` are rejected. The adapter sends one upstream, `allow_fallbacks: false` and a zero price ceiling; a suffix alone proves nothing.
6. Scope references describe actual provider-defined limits. Attach the same account/organization/shared-model-group scope to all affected targets, and attach multiple scopes when limits overlap. Keys do not create independent quota. M02 does not count, enforce, or reserve quota.
7. Set registry `policies.live_enabled: true`, `policies.free_only: true` and `policies.paid_fallback_enabled: false` only after verification. Keep unverified targets disabled. The gateway process also requires `ZEROCOST_EXECUTION_MODE=live`, `ZEROCOST_LIVE_INFERENCE_ENABLED=true`, `ZEROCOST_PAID_FALLBACK_ENABLED=false` and a separate `ZEROCOST_GATEWAY_API_KEY`. For the owner-local launcher set `ZEROCOST_VERIFICATION_SOURCE=owner_attested`; global owner evidence variables are not substituted for registry evidence.

## Owner-only startup and smoke client

The following assumes an owner has first constructed and verified `config/gateway.local.yaml` as above, and an isolated Python 3.12.16/OpenSSL 3.5.9-or-newer compatible `.venv-local` exists. Start a clean interactive shell and enter **only the selected target's** credential at the hidden prompt. Do not paste a credential into chat or put it in a command or shell history. Replace `EXAMPLE_GROQ_KEY_1` with the exact reference configured for the chosen target and `example-groq-1` with its public alias. No other provider credential is read unless its target is selected; model listing evaluates configured references but makes no inference call.

```zsh
env -i PATH=/usr/bin:/bin TERM="${TERM:-dumb}" /bin/zsh -f
cd /path/to/zero-cost-llm-gateway   # your local clone
read -rs 'EXAMPLE_GROQ_KEY_1?Provider key (hidden): '
print
export EXAMPLE_GROQ_KEY_1
ZEROCOST_GATEWAY_API_KEY="$(.venv-local/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ZEROCOST_GATEWAY_API_KEY
export ZEROCOST_REGISTRY_FILE=config/gateway.local.yaml
export ZEROCOST_EXECUTION_MODE=live ZEROCOST_LIVE_INFERENCE_ENABLED=true
export ZEROCOST_PAID_FALLBACK_ENABLED=false ZEROCOST_VERIFICATION_SOURCE=owner_attested
.venv-local/bin/python -m zerocost_gateway.local_server &
GATEWAY_PID=$!
```

Confirm the server bound `127.0.0.1:8000` and `curl --noproxy '*' -fsS http://127.0.0.1:8000/health` succeeds. The owner may then choose a public alias explicitly and send exactly one short prompt with a 16-token maximum:

```zsh
ZEROCOST_SMOKE_CONFIRM=I_HAVE_VERIFIED_FREE_BILLING .venv-local/bin/python examples/smoke_groq.py --model example-groq-1
```

To stop and disable live access:

```zsh
kill "$GATEWAY_PID"
wait "$GATEWAY_PID" 2>/dev/null
unset EXAMPLE_GROQ_KEY_1 ZEROCOST_GATEWAY_API_KEY GATEWAY_PID
export ZEROCOST_EXECUTION_MODE=mock ZEROCOST_LIVE_INFERENCE_ENABLED=false
exit
```

The `smoke_groq.py` name is historical; the explicit alias selects any independently authorized target. It reports only the returned text and usage (if present), status, alias and duration. No live test is run automatically. This local setup assumes a trusted host; environment secrets may be visible to privileged or same-user processes.

## Provider sources and privacy

Documentation reviewed 2026-12-01: [Groq LiteLLM](https://console.groq.com/docs/litellm), [rate limits](https://console.groq.com/docs/rate-limits), [billing](https://console.groq.com/docs/billing-faqs); [Gemini API](https://ai.google.dev/gemini-api/docs), [pricing and data use](https://ai.google.dev/gemini-api/docs/pricing), [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits), [LiteLLM Gemini](https://docs.litellm.ai/docs/providers/gemini); [OpenRouter](https://openrouter.ai/docs), [pricing](https://openrouter.ai/pricing), [free models](https://openrouter.ai/collections/free-models), [provider routing](https://openrouter.ai/docs/guides/routing/provider-selection), [LiteLLM OpenRouter](https://docs.litellm.ai/docs/providers/openrouter). Verify current terms, model eligibility and actual scopes before use. Gemini free-tier inputs and outputs may be used to improve services; OpenRouter routes data to the chosen upstream, whose retention and terms also apply. Avoid sensitive prompts and independently review current provider policies.
