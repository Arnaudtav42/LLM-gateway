# M05 dispatch security and operator recovery

## Guarantees and trust boundaries

The gateway locally enforces client authentication for inference APIs, configured target selection, current authorization and billing-evidence assertions, supported text capabilities and request bounds, an atomic quota reservation tied to the logical request/attempt/target/scopes/demand, cooldown checks, a durable one-time dispatch transition and one provider-adapter invocation per attempt. It does not silently substitute synthetic output for live inference. Fallback repeats the boundary and is restricted by M04 policies. These guarantees assume trusted application code and configuration, intact local SQLite storage, and the host's operating-system protections. Programmatic dependency injection and direct imports of adapters or the quota repository are trusted testing/integration interfaces; they are not public HTTP routes. The low-level repository retains unbound quota-only operations for prior accounting tests, but an unbound reservation cannot authorize a target-bound service dispatch.

External assumptions remain: actual account ownership and eligibility, accuracy and provenance of operator evidence, provider-side billing controls and current model pricing, other clients' quota consumption, provider routing and provider-side enforcement, and actual independence of fallback targets. A local boolean, zero price, documentation URL or model name is not independent proof and cannot guarantee zero charges. No security certification is claimed.

## Execution-path audit

| Path | Authentication | Authorization, evidence and bounds | Quota, cooldown, dispatch and reconciliation | Network |
| --- | --- | --- | --- | --- |
| Legacy physical HTTP completion | Gateway Bearer | Legacy configuration normalized into the shared evidence policy; model, account, credential and request checked repeatedly | Common bound reservation and one-time durable dispatch; M03 reconciliation | Explicit Groq adapter, one attempt |
| Registry physical HTTP completion | Gateway Bearer | Exact immutable registry target, account/project/credential/model evidence; supported parameters and context | Same common boundary | Configured approved adapter, one attempt |
| Virtual HTTP completion | Gateway Bearer | Each explicit candidate passes shared policy and capability checks before scoring; selected target rechecked | Same boundary with unique logical/attempt/target binding | One attempt per permitted target |
| Provider-429 fallback | Same authenticated request | Explicit owner-asserted independent pair, M04 eligibility and a fresh shared-policy check | New bound reservation and reconciliation for each attempt | No fallback on ambiguous consumption |
| Owner smoke client | Local gateway Bearer; owner-attested launcher requires direct loopback | Same API and guard; forwarded headers never establish local trust | Same common boundary | One explicitly invoked gateway request; no test ran during M05 |
| Local quota/routing inspection | Local operator process; no inference endpoint | Sanitized local diagnostics, no credential resolution for routing inspection | Read-only snapshots; no reservation or dispatch | No inference |
| Application factory / injected fake or transport | Programmatic trusted code, not client-selectable | Factory builds approved adapters; explicit injected dependencies are trusted test/integration code | Normal service boundary still runs when using the service | A direct adapter import is not an authenticated gateway interface and must not be exposed |
| `/health`, `/version`, `/v1/models` | Public operational endpoints; model listing requires Bearer | No inference dispatch | No reservation | No provider inference |

## Evidence and compatibility migration

Both configuration branches normalize evidence into one common authorization evaluator. Allowed evidence sources are `owner_attested` and `provider_verified`. The old default `ZEROCOST_VERIFICATION_SOURCE=legacy` is no longer sufficient for live use. **Do not relabel an owner attestation as provider-verified.** `provider_verified` means the operator has independently obtained provider-side evidence; the gateway still cannot independently authenticate that claim. Owner-attested evidence remains valid only through the dedicated direct-loopback launcher, with no registered payment method, explicit local authorization, exact account/project (when applicable)/credential/model binding and at most 24 hours' validity. Forwarded headers do not create local trust. Evidence is not renewed automatically.

For legacy Groq use, independently reverify the selected account/model pricing and all earlier authorization evidence, then configure `ZEROCOST_VERIFICATION_SOURCE=owner_attested` or `provider_verified` as appropriate, `ZEROCOST_LEGACY_PRICING_VERIFIED=true`, and `ZEROCOST_LEGACY_CONTEXT_WINDOW` to the independently verified model context size. Owner-attested legacy evidence must also set `ZEROCOST_OWNER_ATTESTED_PROJECT_ID` when a project is configured. For `provider_verified` legacy evidence, set `ZEROCOST_LEGACY_VERIFIED_ACCOUNT_ID`, optional `ZEROCOST_LEGACY_VERIFIED_PROJECT_ID`, `ZEROCOST_LEGACY_VERIFIED_CREDENTIAL_ID`, and `ZEROCOST_LEGACY_VERIFIED_PROVIDER_MODEL` to the exact already-configured target aliases/model; these are evidence associations, not API keys. Recheck the existing timezone-aware evidence timestamps; do not extend stale attestations merely to satisfy the software. Existing M03 quota policy and owner-local requirements remain mandatory. No private configuration file is modified automatically.

For registry targets, specify a verified `context_window` and `supported_parameters`; only `max_tokens` is assumed when parameter metadata is absent. `temperature`, `top_p` and `stop` are rejected unless explicitly configured for that model. OpenRouter additionally requires explicitly verified `request_price: 0` alongside zero prompt/completion pricing and target-specific evidence. Unknown pricing or context is denied. These values must be independently checked for the actual account and target; no checked-in example asserts a real value.

## Reservation binding and upgrade

Before a provider call, the boundary validates the normalized request and the exact target and adapter, resolves all quota scopes, and creates a reservation with a non-secret logical request ID, unique attempt ID, target ID and a fingerprint of configuration identifiers. It never stores request content or API keys. Registry validation rejects one environment reference assigned to different accounts or projects; it cannot detect the same secret copied into different environment variables, so the operator must ensure actual credential ownership. At dispatch, one SQLite transaction compares that identity with the reservation's state, expiry, full applicable limit set, scopes and freshly recomputed demand, checks policy signatures and cooldowns, and performs the one-time RESERVED-to-DISPATCHED transition. Request content integrity is checked transiently in memory before dispatch; its digest is neither stored nor logged. Missing, mismatched, released, expired or reused bound reservations are denied. Reconciliation checks the same attempt/target binding and applicable limit set. Post-dispatch uncertainty remains conservatively accounted.

M05 adds SQLite schema version 3 and pins full quota-policy revisions, scope-to-limit sets, and target-to-scope/configuration bindings. Stop **all** old gateway processes sharing the database before upgrading, take a SQLite-consistent backup including WAL state, and verify that the startup configuration matches the accounting policies previously in use. The v3 migration adds nullable binding columns and policy revision fingerprints without deleting existing reservations. Historical unbound entries remain accounted but cannot authorize a new target-bound service attempt. The first M05 use pins current policy revisions; it cannot independently reconstruct historical configuration. A later change to a pinned capacity, source, dates, scope, window, basis, limit membership or target binding fails closed. Stop the service and plan a reviewed migration that preserves active-window consumption; do not replace IDs or delete the database merely to clear the error. Configuration and evidence changes require restart. **M06.2 (schema v4) change:**
- The pinned policy revision is now the enforcement identity only. Quota-limit evidence dates and the reference are pinned separately in `evidence_revisions`.
- On a used limit, evidence may only be renewed with a strictly newer, non-future `verified_at`. Regression (`limit_evidence_regressed`) and unverified extension (`limit_evidence_not_reverified`) are refused, and expiry is still enforced at dispatch.
- Legacy v3 pins migrate only when the startup configuration reproduces them exactly; otherwise they fail with `legacy_pin_mismatch`.

See [M06_VALIDATION_REPORT §27](milestones/M06_VALIDATION_REPORT.md).

## Provider and outbound policies

Reviewed 2026-12-01: [Groq LiteLLM documentation](https://console.groq.com/docs/litellm), [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), and [OpenRouter provider routing](https://openrouter.ai/docs/guides/routing/provider-selection). Groq uses its fixed HTTPS endpoint and a single-call LiteLLM transport. Gemini uses its fixed Developer API HTTPS endpoint; no grounding, search, plugins or other auxiliary features are supplied. OpenRouter is restricted to the configured model and one approved upstream, `allow_fallbacks: false`, BYOK-disabled evidence, and `max_price` zero ceilings for prompt, completion and the documented per-request charge. No tools, plugins or user-supplied headers are passed through. Provider-side interpretation of those controls remains an external assumption.

HTTPX TLS verification is explicitly enabled; environment proxies and redirects are disabled. The Groq transport also checks the exact endpoint and prevents a second outbound request. Gateway request schemas reject user-supplied API keys, endpoints, headers, provider parameters and billing overrides. Adapter and transport injection is available only to trusted programmatic code and tests, not via a client request. The pinned LiteLLM package is trusted application code: tests verify its actual configured path uses the injected single-attempt handler, but this is not an operating-system egress firewall or a guarantee against a compromised dependency.

## Manual recovery of uncertain concurrent slots

A timed-out or interrupted request may remain `UNKNOWN` with `inflight=1`; the provider might still be executing it. Lease expiry does not prove completion. **Do not change accounting based on elapsed time alone.** If the provider cannot supply reliable request-specific evidence that execution is terminal, leave the slot reserved and seek a reviewed operational resolution.

1. Stop every gateway process that can access this SQLite file, including other local processes and Compose containers (`docker compose stop gateway` when applicable). Verify the correct database path and that no other process is using it. Never operate on a live or shared network filesystem database.
2. Take a verified, access-controlled SQLite-consistent backup with SQLite's backup API, including any WAL state. For a local file, the following creates a new owner-only backup and refuses to overwrite an existing one:

```sh
python - <<'PY'
import os, sqlite3
from pathlib import Path
path = Path(os.environ.get("ZEROCOST_QUOTA_DATABASE", "data/quotas.sqlite3")).resolve()
if not path.is_file():
    raise SystemExit("Database not found; no backup created.")
backup = path.with_name(path.name + ".before-recovery.backup")
fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
os.close(fd)
with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as source:
    with sqlite3.connect(backup) as destination:
        source.backup(destination)
print("SQLite-consistent backup created; verify and retain it privately.")
PY
```

Keep the backup private; never restore an old snapshot into live service without a separate accounting review. Preserve the M03 volume.
3. With all gateway processes stopped, inspect the correct database read-only. This prints only reservation IDs and timestamps, not credentials or payloads:

```sh
python - <<'PY'
import os, sqlite3
from pathlib import Path
path = Path(os.environ.get("ZEROCOST_QUOTA_DATABASE", "data/quotas.sqlite3")).resolve()
if not path.is_file():
    raise SystemExit("Database not found; no changes made.")
with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
    for row in db.execute("SELECT id,state,datetime(created,'unixepoch'),inflight "
                          "FROM reservations WHERE state IN ('UNKNOWN','DISPATCHED')"):
        print(*row)
PY
```

4. If a record is `DISPATCHED`, recover orphaned process locks **only after stopping all processes** using the following local command; this moves safely detected orphaned work to `UNKNOWN` and does not release usage:

```sh
python - <<'PY'
import os
from pathlib import Path
from zerocost_gateway.quotas.repository import QuotaRepository
path = Path(os.environ.get("ZEROCOST_QUOTA_DATABASE", "data/quotas.sqlite3")).resolve()
if not path.is_file():
    raise SystemExit("Database not found; no recovery performed.")
QuotaRepository(path).recover()
print("Orphan recovery completed; inspect reservations again.")
PY
```

Reinspect. A provider request ID or authoritative provider status/log must establish that this specific request is terminal and no longer consuming a concurrent slot. The gateway does not persist provider request IDs, so reliable correlation may be unavailable. An HTTP timeout, lack of a dashboard entry, or an expired lease alone is not sufficient. Record the evidence privately; if it cannot be obtained, leave the slot reserved.
5. Only after independent review of that evidence, and while all gateway processes remain stopped, the operator may clear **only** the concurrent in-flight marker for the matching `UNKNOWN` reservation. The following explicit local command prompts for the reservation ID and confirmation; it does not change `UNKNOWN`, request/token entries, amounts or reset windows:

```sh
python - <<'PY'
import os, re, sqlite3
from pathlib import Path
path = Path(os.environ.get("ZEROCOST_QUOTA_DATABASE", "data/quotas.sqlite3")).resolve()
if not path.is_file():
    raise SystemExit("Database not found; no changes made.")
rid = input("Reviewed reservation ID: ").strip()
if not re.fullmatch(r"[0-9a-f]{32}", rid):
    raise SystemExit("Invalid reservation ID; no changes made.")
if input("Type CONFIRMED_TERMINAL_PROVIDER_REQUEST: ").strip() != "CONFIRMED_TERMINAL_PROVIDER_REQUEST":
    raise SystemExit("Not confirmed; no changes made.")
with sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=3) as db:
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("BEGIN IMMEDIATE")
    changed = db.execute("UPDATE reservations SET inflight=0 "
                         "WHERE id=? AND state='UNKNOWN' AND inflight=1", (rid,)).rowcount
    if changed != 1:
        db.rollback()
        raise SystemExit("No matching unknown in-flight reservation; no changes made.")
    db.commit()
print("Concurrent marker cleared; unknown request/token accounting remains.")
PY
```

When M08.2 audit coverage is active on this ledger, step 4 records `orphan_recovered` events and step 5 records a `concurrent_marker_cleared` event (a v5 trigger) in the same transaction; deliver them with `python -m zerocost_gateway.audit.admin drain`.

6. Reinspect accounting before restarting the gateway. Request and token amounts remain UNKNOWN and conservatively counted until their relevant windows expire or reliable reconciliation occurs. This is not a public reset, an automatic reset, or evidence that no tokens were consumed. Do not delete reservations or edit amounts.

## Security requirement-to-test traceability

| Area | Representative offline tests |
| --- | --- |
| Authentication and safe errors | `tests/integration/test_api.py::test_auth_and_api`, `tests/unit/test_security_m05.py::test_unconfigured_gateway_authentication_fails_closed` |
| Schema and configuration | `tests/unit/test_registry.py::test_invalid_references_fail_startup`, `tests/unit/test_routing.py::test_virtual_alias_configuration_and_collision` |
| Evidence and locality | `tests/unit/test_owner_attestation.py::test_owner_policy_denials_never_resolve_or_invoke`, `tests/integration/test_local_owner.py::test_owner_policy_requires_trusted_local_launcher`, `tests/unit/test_security_m05.py::test_unverified_legacy_source_and_missing_context_fail_closed` |
| Target-specific and per-request pricing evidence | `tests/unit/test_security_m05.py::test_provider_verified_legacy_evidence_is_bound_to_target`, `test_owner_legacy_project_evidence_must_match`, `test_physical_model_capability_and_openrouter_request_price` |
| Bound dispatch and policy drift | `tests/unit/test_security_m05.py::test_bound_reservation_rejects_wrong_identity`, `test_missing_reused_and_wrong_demand_reservation_rejected`, `test_expired_released_and_incomplete_reservations_rejected`, `test_quota_policy_revision_drift_fails_closed` |
| Zero-call pre-dispatch denial | `tests/unit/test_security_m05.py::test_common_boundary_rejects_wrong_target_with_zero_provider_calls`, `test_mutated_request_after_reservation_cannot_dispatch`, `test_mismatched_adapter_is_rejected_before_provider_call` |
| Request injection and outbound isolation | `tests/unit/test_security_m05.py::test_public_parameter_injection_rejected_with_zero_dispatch`, `test_fixed_endpoint_explicit_key_no_redirect_or_proxy`, `test_groq_rejects_wrong_provider_and_never_follows_redirect`, `test_litellm_transport_rejects_sdk_misdirection_before_network` |
| Fallback and ambiguity | `tests/unit/test_routing.py::test_exhaust_rate_limit_and_independent_fallback`, `test_expired_evidence_before_fallback_denies_second_dispatch`, `test_ambiguous_timeout_never_falls_back`, `test_reconciliation_failure_cannot_trigger_fallback` |
| Concurrency and credential isolation | `tests/integration/test_registry_providers.py::test_concurrent_explicit_targets_use_correct_endpoints_and_keys`, `tests/unit/test_routing.py::test_concurrent_virtual_requests_do_not_bypass_shared_quota` |
| No hidden retry or raw secrets | `tests/unit/test_litellm_adapter.py::test_real_litellm_failure_never_retries`, `tests/unit/test_security_m05.py::test_raw_secret_references_and_values_do_not_appear_in_representations` |
