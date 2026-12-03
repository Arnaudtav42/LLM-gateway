# M04 routing configuration and operation

> M05 strengthens evidence, context, provider pricing and dispatch binding. Follow [security migration](M05_SECURITY.md) before live use.

Virtual aliases use only explicitly listed registry targets. They do not discover accounts, credentials or models. The checked-in `config/gateway.example.yaml` entries are synthetic and disabled; they assert no free eligibility, quota independence or model support. Registry changes require restart. The legacy M01 configuration supports its existing physical alias only and continues to use the same M03 quota service.

## Configure a virtual alias

1. First complete [registry](M02_CONFIGURATION.md), [quota](M03_QUOTAS.md), owner authorization and provider billing verification independently for every target. Every target requires current target-bound billing evidence, actual configured quota scopes and limits, an independently verified context window, upstream and gateway text support, a maximum output limit and a credential reference. Context checks use the existing approximate token estimator, not a proven upper bound. Unsupported provider quota policies or unknown model metadata must remain disabled.
2. In your Git-ignored private registry YAML, add a `routing_profiles` entry with unique `id`, `strategy` (`balanced`, `latency`, `quality`, or `quota_preserving`), `max_provider_attempts` (1–3; default 2), `max_candidate_evaluations` (1–32; default 16), and `deadline_seconds` (>0–120; default 30). Only the first configured targets up to the evaluation cap are considered. Deadlines use a monotonic clock and do not authorize a new call after expiry; per-provider timeouts still apply. Requests that cancel during a database operation may leave conservative reservations for M03 recovery.
3. Add a `virtual_models` entry with a unique public `id`, the profile's `routing_profile_id`, an explicit nonempty `target_ids` list, and `enabled: true`. No recursive aliases, unknown targets or collisions with physical aliases are accepted. Targets remain independently gated. Example:

```yaml
routing_profiles:
  - id: my-balanced
    strategy: balanced
    max_provider_attempts: 2
    max_candidate_evaluations: 8
    deadline_seconds: 30
    allow_rate_limit_fallback: false
    independent_target_pairs: []
virtual_models:
  - id: my-free-alias
    routing_profile_id: my-balanced
    target_ids: [my-authorized-target-a, my-authorized-target-b]
    enabled: true
```

4. Fallback after a confirmed provider 429 is disabled by default. To permit it, explicitly set `allow_rate_limit_fallback: true` and add a pair of existing target IDs to `independent_target_pairs` only after independently verifying the providers, accounts and actual quota boundaries are genuinely independent. The runtime also requires different provider and account IDs and disjoint configured scopes. This cannot prove provider-side independence, including an aggregator's upstream provider. No fallback is performed after a timeout, 5xx, provider authentication failure, malformed successful response, cancellation or reconciliation failure. Candidate rejection or reservation loss before dispatch may select the next authorized target; no live provider call is counted for these. Never configure a pair to circumvent provider limits.
5. Set optional target `priority` from 0 to 100 and `quality_preference` from 0 to 1. Quality is an operator preference, not a benchmark. Optionally supply `weights` with nonnegative finite values up to 1 for `priority`, `quota`, `latency`, `reliability`, `quality`; at least one must be positive. See the scoring details below. No score overrides mandatory security, capability or quota filtering.

The protected model-list endpoint exposes eligible configured virtual aliases alongside eligible physical aliases; listing is not a quota guarantee. A completion requested with a virtual alias returns the **selected physical public alias** in the OpenAI-compatible `model` field so the response does not imply a particular upstream model was used. It never returns internal account, credential or secret references. Physical aliases select exactly one target and never automatically fall back.

## Filtering, scoring and diagnostics

Every considered target first passes the existing Zero Cost Guard, text capability and model-parameter support checks, context/output limits, and M03 quota policy and advisory availability. Unknown context windows are excluded. Capacity headroom is the minimum across applicable limits of `max(0, (remaining - required) / capacity)`; incompatible metric units are never added. The highest-ranked eligible target must still obtain a new atomic reservation, pass a final guard and cooldown check, and be durably marked dispatched. A concurrent cooldown check and dispatch update share a SQLite write transaction; authorization and quota policy are checked again after any database-lock wait and before the provider call. No transaction stays open during inference.

Scores are the normalized weighted average of components in [0,1]: priority/100; quota headroom; `1/(1 + observed_latency_seconds)`; `(successes + 1)/(successes + failures + 2)`; and configured quality. Missing latency and quality are neutral 0.5; reliability uses the stated smoothing. Default weights, in priority/quota/latency/reliability/quality order, are balanced `.30/.30/.15/.15/.10`, latency `.10/.15/.60/.10/.05`, quality `.15/.15/.05/.10/.55`, and quota-preserving `.10/.65/.05/.10/.10`. Ties sort by physical public alias, then internal target ID. Observations cover only dispatched provider results, with EWMA latency (alpha 0.2) and success/failure counts capped at 1000 per target; at most 1024 targets are retained. They are in-memory, reset on restart, and do not represent provider benchmarks or health guarantees.

With the same registry environment and an already initialized quota database, inspect a synthetic short request without resolving credentials, reserving quota, dispatching inference or writing accounting:

```sh
python -m zerocost_gateway.cli routing inspect my-free-alias --max-tokens 16
```

The output gives public aliases, exclusion categories, local quota headroom/cooldowns, components, rank and predicted alias. A separate CLI process has cold-start statistics and cannot see the running server's in-memory observations. The result is advisory. `--owner-local` simulates the owner-local guard for inspection only; it does not authorize an API request or bypass the loopback launcher.

## Failure policy

| Condition | Routing behavior |
| --- | --- |
| Local quota/cooldown rejection or reservation race | Try another pre-authorized candidate without counting a provider attempt. |
| Credential or guard failure before dispatch | Release the undispatched reservation and consider another candidate. |
| Confirmed upstream 429 | Conservatively reconcile; consider an explicitly verified independent pair only if enabled and within budget. |
| Provider authentication failure, 5xx, timeout or malformed response | Reconcile conservatively and stop; no fallback. |
| Client cancellation, deadline or reconciliation/persistence failure | Stop; no second dispatch. |

Provider cooldowns and shared scopes are inherited from M03; target-specific cooldowns are also stored in SQLite. The additive SQLite schema migration to version 2 runs at application startup. The final dispatch transaction checks both scope and target cooldowns again. Local accounting cannot see other clients or prove provider quotas, eligibility, or zero billing. No real-provider routing has been live-verified in M04.
