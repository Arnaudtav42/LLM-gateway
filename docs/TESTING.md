# Testing strategy

M00 regression tests cover settings validation, no-key startup, operational endpoints and network-free import. M01 tests validate authentication, bounded inputs, policy denials, credential resolution, normalized errors, an injected fake and an OpenAI SDK client against in-process ASGI. Run the commands in the README. No test requires provider credentials; automated CI must never invoke live inference.

Future milestones should add unit tests for domain rules, configuration, policy and normalization; integration tests against isolated SQLite and deterministic mock providers; and end-to-end tests across the HTTP boundary without external providers. Test atomic reservations under concurrent requests and multiple shared scopes, expiration and reconciliation. Test fallback authorization and guard checks per attempt, exhausted quotas, invalid keys, rate limits, timeouts and unknown consumption. Verify a partially delivered stream is never retried or switched. Exercise security regressions for fail-closed billing, redaction, tenant isolation, payload handling and unauthorized credentials. Test tool calling and streaming against compatible client fixtures.

Live smoke tests are explicitly opt-in, outside automated CI, and require authorized credentials, explicit provider selection, currently verified free eligibility, pricing and quotas, and provider-side billing controls. They cannot establish a permanent zero-cost guarantee. Never put sensitive recordings in fixtures or version control.

M01 tests globally block socket connects and DNS, and use HTTP mock transports to exercise the real LiteLLM Groq path, including single-attempt failures and unavailable usage. The optional `examples/smoke_groq.py` calls an already configured local gateway and is never part of CI; it requires explicit operator confirmation and does not bypass the guard. No live smoke test had been run at M01 time; the owner later reported a successful Groq smoke (see the [M01-V.1 report](milestones/M01_VALIDATION_REPORT.md)).

M01-V.1 adds owner-attestation tests for local context, expiration, missing and contradictory evidence, paid fallback, authorization, target binding, and the normal application entry point. Loopback and forwarded-header behavior use an offline ASGI transport. The smoke-client test uses a stub opener to verify one bounded request, without proxy or redirect; it is not a live smoke test.

## M02 offline tests

`pytest` blocks socket connects and DNS for every test. Registry tests cover duplicates, cross-associations, shared scopes, secret isolation and per-target fail-closed evidence; mocked HTTP transports cover Gemini and OpenRouter endpoint, credential, model, error and one-attempt behavior, including concurrent requests, alongside the existing Groq handler and OpenAI SDK compatibility. These tests use synthetic credentials only. Live Gemini/OpenRouter remains unverified. Run `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, and `uv run --locked pytest -v`. Optional smoke testing is owner-invoked only as described in [M02 configuration](M02_CONFIGURATION.md); CI never invokes it.

## M03 quota tests

Use real temporary SQLite files and deterministic clocks for window, state, recovery, overrun and concurrency tests. The full suite blocks network/DNS. Multi-connection stress and ASGI tests verify shared quotas and zero provider calls on denial. Docker validation should confirm UID 10001 and database persistence across two isolated containers using the same volume; it does not require credentials or live inference.

## M04 routing tests

Use synthetic explicit targets and mocked providers with temporary SQLite databases. Tests exercise routing configuration, capability and security filtering, deterministic strategies, quota races, bounded attempts/deadlines, independent 429 fallback, ambiguous failures and read-only diagnostics. The suite blocks outbound sockets and does not perform live inference. Run concurrency and fallback scenarios repeatedly in addition to the complete suite; do not infer real-provider routing behavior from mocks.

## M05 adversarial security tests

`tests/unit/test_security_m05.py` covers bound reservation identity, invalid states, policy drift, request mutation, unsupported parameters, credential isolation and fixed endpoints. M00–M04 tests continue to cover forwarded headers, fallback, concurrent credentials and single-attempt transports. Consult the [M05 traceability matrix](M05_SECURITY.md#security-requirement-to-test-traceability). Tests use synthetic secrets and mocked transports; do not run live inference in CI.

## M06 offline tests

Install all locked groups with `uv sync --locked --all-groups`; then run `uv run --all-groups --locked pytest -v` and the Ruff commands. Agent tests cover history and schema bounds, capability routing, actual OpenAI SDK and optional LangChain workflows through in-process ASGI and mocked upstreams. Stream tests cover SDK parsing, interleaved calls, cancellation, quota concurrency and partial-stream failure. Tests deny external sockets and use synthetic credentials only. Live agent compatibility is not established by these tests.

M06.1 adds `tests/integration/test_gemini_continuation.py` and `tests/unit/test_gemini_continuation_store.py`: actual SDK and LangChain round trips, native ordered signed parts, repeated same-name calls, sequential turns, target/client/prefix binding, expiry before dispatch, quota and evidence denial, restart, capacity, and concurrent access. Mocked HTTPS transports and temporary SQLite databases are used; signatures and credentials are synthetic. Gemini tool streaming remains unsupported.

## M06-V operational validation

`sh scripts/validate_docker.sh` is the project-owned Docker check. It builds the production image, runs two `--network none`, read-only, capability-dropped containers on a fresh uniquely named volume with synthetic credentials, verifies UID 10001, health, version, 401 denial and blocked egress, drives one bound reservation through the real completion service with the injected fake provider, then replaces the container and verifies persistence and enforcement of the persisted usage. It removes only the resources it created, including after interruption. M06-V adds tests for concurrent clients sharing one gateway key, concurrent store lookups, and a test that keeps `config/live-validation.example.yaml` fail-closed as shipped while proving the documented routing-smoke snippet behaves as described. M06-V also adds `tests/integration/test_groq_reasoning_truncation.py` (a GPT-OSS response truncated during reasoning is returned and committed; per-failure `inflight`/cooldown triage signals) and sanitized smoke-client diagnostics tests. `tests/integration/test_groq_reasoning_suppression.py` covers the gateway-fixed Groq `include_reasoning: false` control (exact models, outbound bodies, client refusal, tools and continuation, JSON, streaming, other providers untouched). `tests/integration/test_quota_incremental_providers.py` enables providers one at a time on one SQLite database and proves existing accounting is unchanged while changes to used limits still fail atomically. `tests/integration/test_openrouter_tool_diagnostics.py` covers OpenRouter tool-call response variants, per-failure accounting and the sanitized `provider_response_rejected` diagnostics line; `tests/unit/test_example_budgets.py` covers the bounded example output budgets. `tests/integration/test_openrouter_reasoning_exclusion.py` covers the opt-in per-model OpenRouter `reasoning: {exclude: true}` policy, its binding in `enforce_adapter`, and that reasoning returned next to tool calls is still refused. `tests/integration/test_gemini_stream_diagnostics.py` covers Gemini stream terminal sequences (usage on the finish chunk or in a separate final chunk), exact SDK accounting, the no-usage `UNKNOWN` case, malformed, truncated and interrupted streams, and the sanitized `provider_stream_failed` diagnostics line. `tests/integration/test_gemini_stream_metadata.py` covers the Gemini text-stream `extra_content.google.thought_signature` normalization (accepted placements, refused structures, size and depth bounds, other providers, tool-call interaction, ordering, interruption and no leakage). `tests/integration/test_gemini_stream_usage.py` covers the gateway-requested Gemini stream usage: the exact outbound body, usage delivered to the client only when it asks, exact accounting, absent usage staying `UNKNOWN`, invalid usage still rejected, and unchanged Groq and OpenRouter bodies. `tests/integration/test_virtual_client_compat.py` covers the virtual-alias response contract (the selected physical public alias is returned) and the example clients' `--allow-resolved` validation: strict physical matching, the explicit allowlist, refusal of provider IDs, and the virtual agent pinned to the validated physical alias. It also covers the same contract for `examples/langchain_tool_agent.py` (M06.2). `tests/integration/test_quota_evidence_renewal.py` covers schema v4 renewable quota evidence: renewal without accounting changes, frozen enforcement identity, refusal of regressed or unverified evidence, the v3→v4 migration (preservation, idempotence, atomic rollback, concurrency, fail-closed legacy mismatch) and service-level dispatch gating. `tests/integration/test_unknown_lifecycle.py` audits the `UNKNOWN` reservation lifecycle: windows, restart, bounded retention by pruning, and the documented manual marker clear.

## M07.1 execution modes and offline mock

### Tests

- **`tests/integration/test_execution_modes_m07.py`:**
  - The default mode and offline startup, and the refusal of contradictory configurations.
  - Every scenario served over HTTP with the synthetic marking, sanitized errors, and mandatory gateway authentication.
  - Unknown and live aliases, and the impossibility of selecting the mode or scenario from headers, body fields or prompts. Streaming refusal and the body limit.
  - MOCK inside a fully live-capable legacy or registry service: no provider call, credential, quota database or routing statistic.
  - Dispatch-boundary guards, the REPLAY and RECORD refusals without fallback, and LIVE being unchanged.
  - A fresh-interpreter run of the module-level app with a socket and DNS audit hook: no LiteLLM import and no files written.
  - `examples/mock_offline.py` with the OpenAI SDK and LangChain, including refusal of a gateway that is not in mock mode.
- **`tests/unit/test_mock_engine.py`:** determinism (no clock, no randomness), every scenario, budgets, the two-turn tool flow, the structured-output schema subset and its refusals, the shared request limits, and error scenarios without sleeping.
- **`tests/integration/test_mock_namespace_m07.py`** (owner review): the reserved `mock-` namespace. It covers:
  - reserved physical, virtual and legacy live aliases, in any case and whether enabled or disabled, with sanitized errors and no renaming;
  - unknown `mock-` aliases in LIVE and MOCK;
  - the dispatch-boundary refusals even when startup is bypassed, with zero upstream calls and no ledger rows;
  - valid synthetic aliases still served;
  - unaffected live aliases (`smoke-mock`, `mockery` and similar) and existing physical and virtual routing.
- **Modified assertion:** in `tests/unit/test_gateway.py::test_guard_rejections_do_not_call_provider`, the `replay` and `record` cases moved to `test_unavailable_modes_never_call_provider`, which expects the explicit `ExecutionModeUnavailableError` instead of `ZeroCostPolicyError`.

### Docker validation

`scripts/validate_docker.sh` step 6/8 drives the default MOCK image over HTTP inside the `--network none` container:

- the catalog, deterministic text, the two-turn tool flow and JSON;
- 429, 503, 504, 502 and 404 responses;
- 400 for streaming and 401 without a key;
- the synthetic header;
- no quota database created.

## M07.2 protected storage tests

- **`tests/unit/test_storage_crypto.py`** (48 tests):
  - key generation, the keygen command, strict parsing and its refusals (missing, encoding, padding, prefix, whitespace, length, non-canonical, weak);
  - no key material in repr, errors or logs;
  - the envelope round trip with fresh nonces;
  - wrong key, modified ciphertext, tag or nonce, truncation, every bound metadata field, and an unsupported envelope version;
  - per-database encryption keys (a ciphertext from one database fails in another under the same master key) and the keyed, database-bound key verifier;
  - keyed principals and fingerprints, unambiguous framing, and refusal of ambiguous or oversized input.
- **`tests/integration/test_protected_storage.py`** (76 tests, synthetic data only):
  - **protection and restart:** round trip and restart; no plaintext, bearer, canonical input or key in the database, WAL or SHM; tampered rows, swapped ciphertext and unsupported row formats rejected;
  - **isolation:** principals cannot read or delete each other's entries (indistinguishable from missing); recording and cache namespaces are separate; conflict and expired replacement;
  - **keys:** fail closed on missing or invalid keys at startup; nothing created when disabled; a wrong master key is refused before any entry is read, written or cleaned up, with entries, binding and counter unchanged; a forged `key_id` or verifier and a missing binding are refused; a file replaced while open (other key or same-key twin) is refused in every operation; a changed gateway key gets a new principal without access to old entries; principals are stable across restarts;
  - **encryption lifetime:** independent keys and counters for databases sharing a master key; the counter persists across restarts and store instances, never decreases on cleanup, counts failed writes, and is exact under concurrent writers;
  - **retention and bounds:** expiry, cleanup and per-category retention; the entry limit; the budget without eviction; concurrent writers within the budget; no partial record after a failed write; the encryption cap;
  - **inputs:** alias validation, including the reserved `mock-` prefix; the narrow payload contract; sanitized stats;
  - **filesystem:** owner-only files and sidecars; unsafe paths; symlinks never followed; permissions refused rather than repaired; group- or world-writable ancestors refused unless sticky; quota collisions and foreign quota databases refused; newer schemas and the unbound v1 development schema refused without reset;
  - **database failures:** atomic initialization failure; no plaintext fallback on database errors;
  - **unchanged behaviour:** MOCK with storage enabled (REPLAY and RECORD moved to M07.3); no quota or provider access; storage files and keys Git-ignored.
- **Docker:** `scripts/validate_docker.sh` step 7/10 (7/9 before M07.3) runs the storage primitives inside the `--network none` production container on tmpfs, with a synthetic key. It checks the round trip, principal isolation, the absence of plaintext, owner-only files, tamper rejection and refusal of a wrong key with entries unchanged, and reports the `cryptography`, OpenSSL and SQLite versions.

## M07.3 record and replay tests

- **`tests/integration/test_record_replay_m07.py`** (65 tests; synthetic keys, an in-process synthetic provider or `httpx.MockTransport`, temporary quota and storage databases). During every REPLAY phase, `forbid_live` makes provider adapters, HTTP clients, quota managers, credential resolution and routing statistics raise if reached.
  - **mode isolation:** RECORD needs consent, live authorization and storage, and refuses paid fallback; REPLAY needs storage and explicit aliases, and refuses `mock-`, duplicate aliases, live settings and live files; consent and replay aliases are refused in other modes; LIVE never records or opens the store; startup opens the store; a wrong storage key fails at startup; clients cannot change the mode;
  - **record and replay:** text and JSON-schema output recorded, then replayed after a restart with the recorded text, `usage: null`, the replay fingerprint and marker; `/v1/models` lists only the configured aliases; invalid JSON never recorded;
  - **eligibility:** tools, `tool_choice`, tool history, streaming and `stream_options` refused before dispatch with no reservation; truncated, `content_filter`, empty and no-usage (`UNKNOWN`) results returned but not recorded, with the real accounting kept; provider failures and undeclared tool calls never recorded; no prompt, answer, key or canonical bytes in the database files; the stored payload holds only text and finish reason;
  - **identity:** a change of prompt, message order, role, temperature, `top_p`, `max_tokens`, `stop`, response format, an explicit text format or the requested alias is a miss; omitted and explicit values distinguished; unambiguous framing; no Unicode normalization; unclassified request fields fail closed; another principal (rotated gateway key) gets the same response as a missing recording;
  - **aliases and failures:** physical and virtual response aliases preserved without target or provider identifiers; unauthorized response alias refused; expired and corrupt recordings refused; no fallback on misses or errors; no quota, cooldown, routing statistic or credential use during replay;
  - **accounting and duplicates:** a storage failure after completion keeps the `COMMITTED` accounting with one provider call; storage or budget failures before dispatch spend nothing; duplicates refused before dispatch and never overwritten; an expired recording may be recorded again; concurrent duplicates dispatch once; a recording written by another process meanwhile is preserved and both executions are accounted;
  - **example:** `examples/record_replay_offline.py` passes all ten steps in a clean subprocess, removes its directory, and refuses to run with any `ZEROCOST_*` variable set.
- **Changed M07.1 and M07.2 tests (justified):** the tests that expected 501 `execution_mode_unavailable` for REPLAY and RECORD were removed or narrowed to MOCK and LIVE, because those modes now exist: `test_unavailable_modes_start_without_live_dependencies`, `test_replay_and_record_refuse_every_request`, `test_unavailable_modes_do_not_fall_back_even_when_live_is_configured`, `test_unavailable_modes_never_call_provider` (replaced by `test_record_and_replay_without_their_requirements_never_call_provider`), and the RECORD cases of two parametrized offline tests. The storage test `test_mock_replay_record_and_live_are_unchanged_with_storage_enabled` became `test_mock_is_unchanged_and_never_opens_storage_when_enabled`.
- **Docker:** `scripts/validate_docker.sh` step 8 (8/10 in M07.3, 8/11 since M07.4) records one completion through the fake provider and replays it offline in the `--network none` image (tmpfs, synthetic key), checking `usage: null`, zero provider calls, no quota database, a miss for a modified request and no plaintext in the store.

## M07.4 exact cache and storage administration tests

- **`tests/integration/test_exact_cache_m07.py`** (78 tests; synthetic keys, an in-process counting provider or `httpx.MockTransport`, temporary quota and storage databases):
  - **activation:** both opt-ins, protected storage, live inference and no paid fallback are required; cache settings are refused in MOCK, REPLAY and RECORD; disabled by default, and LIVE without the cache never opens the store or emits cache headers; startup opens the store, and a wrong key fails at startup;
  - **correctness:** a miss stores and a hit then serves the same text with `usage: null`, the cache fingerprint, a fresh id and no internal identifiers, with no provider call, credential, reservation or statistics change (all forbidden after the miss); the OpenAI SDK reads hits and misses; every request change is a miss; another principal misses; tool requests and streaming bypass the cache and follow the live path; truncated, empty and no-usage results and provider errors are returned but never stored; structured output is cached and re-validated, and invalid JSON is never stored; virtual aliases hit the selected physical alias with separate keys per requested alias; a target configuration change is a miss;
  - **identity:** the target identity covers the upstream model, credential, secret reference, OpenRouter reasoning and the legacy `provider_model`; renewed evidence and pricing timestamps do not change it; every registry field is classified; unclassified registry or request fields fail closed with no dispatch; cache and recording namespaces are separate; native Gemini targets are not cacheable;
  - **authorization:** revoked target or model authorization, pricing, billing, eligibility, quota-scope verification or expired evidence prevent any lookup; tightened limits refuse rather than serve; unknown and `mock-` aliases never reach the cache;
  - **accounting:** a hit is served while quota is exhausted and during a cooldown, which it leaves unchanged;
  - **storage:** a write failure returns the live response without retry; lookup unavailability, substitution and key mismatch fail closed without dispatch; tampered ciphertext and alias give `cache_integrity`; an entry moved to another principal is invisible; a stored entry with usage is refused; a small budget and oversized payloads are served live and not stored; cache writes never evict recordings;
  - **retention and concurrency:** hits do not extend the TTL; an expired entry misses and is replaced atomically; concurrent misses are each accounted and one entry is kept; no prompt, answer or key bytes reach the database files;
  - **example:** `examples/exact_cache_offline.py` passes its 14 steps in a clean subprocess, removes its directory, and refuses any `ZEROCOST_*` variable.
- **`tests/integration/test_storage_admin_m07.py`** (12 tests): sanitized `stats`; `list` returns only the principal's metadata, bounded by the limit; `delete` removes exactly one own entry and answers "not found" for a wrong category, another principal or a missing id; `purge` is a dry run unless the category is confirmed, and spares recordings and other principals; `cleanup` removes only expired entries; a wrong or invalid key and disabled storage fail closed; a missing store is never created; principal commands need the gateway key; no secret flags exist; the CLI loads no provider, quota, registry, routing, credential, core, HTTP or framework module.
- **Unchanged:** the 849 earlier tests are kept unmodified.
- **Docker:** `scripts/validate_docker.sh` step 9/11 runs a LIVE cache miss and hit through the fake provider in the `--network none` image (tmpfs, synthetic key). It checks `usage: null`, no new provider call or reservation and no plaintext. The CLI child process then lists the entry (metadata only) and deletes it, and the next lookup misses.

## M08.1 metrics tests

- **`tests/integration/test_metrics_m08.py`** (42 tests; synthetic keys, in-process providers or `httpx.MockTransport`, temporary databases):
  - **collector:** a bounded, documented inventory; unknown label values become `other`; undeclared labels, negative counter updates and NaN durations are isolated and counted; fixed histogram buckets with no retained samples; bounded cardinality under 5,000 distinct inputs; thread safety under 8 threads;
  - **endpoint:** 401 without a key, with a wrong key or with another scheme, and the failures are counted; scraping is not an LLM request and touches no resolver, service, quota manager or ledger; `/health` and `/version` are unchanged;
  - **live counters:**
    - a success (requests, 2xx, attempts, reservation, DISPATCHED and COMMITTED, confirmed tokens, durations);
    - provider failures, rate limits and timeouts (UNKNOWN, not COMMITTED; no confirmed tokens);
    - local rejections: quota exhausted, unknown model, invalid body, unauthenticated, none with a provider attempt;
    - a policy refusal reserves nothing;
    - two attempts for one virtual request (rate limit, then fallback) are counted once each, with one gateway request;
  - **modes:**
    - MOCK: synthetic success and scenario errors, with no provider or quota metrics and no quota database;
    - RECORD: recorded, duplicate refusal and storage failure;
    - REPLAY: hit and miss, with no provider or quota metrics;
    - cache: hit, miss, bypass and write failures; a hit while quota is exhausted;
  - **lifecycle:**
    - concurrent requests return the in-flight gauge to zero, and the gauge is 1 during a request;
    - a cancelled upstream attempt is counted once, as `cancelled`, with UNKNOWN;
    - middleware cancellation, interruption and internal errors are terminal once and leak no message;
    - a stream success is measured to the end with confirmed tokens;
    - an interrupted upstream stream is an error outcome (UNKNOWN);
    - a client disconnect mid-stream is `interrupted`;
    - cache hits do not contaminate upstream latency;
  - **final targeted checks:** an unexpected provider exception and an interrupted upstream stream are one failed attempt each; a routing candidate that is never tried is not an attempt; a collector failure is counted once without recursion, cannot make the in-flight gauge drift, and never prevents COMMITTED or UNKNOWN reconciliation;
  - **privacy:** no prompt, answer, key, alias, account, credential reference, path or completion id appears in the exposition; hostile aliases and bearers cannot grow it or inject lines; scraping does not modify protected storage; offline metrics open no live database;
  - **example:** `examples/metrics_offline.py` passes its 11 steps in a clean subprocess and refuses any `ZEROCOST_*` variable.
- **Unchanged:** the 939 earlier tests are kept unmodified.
- **Docker:** `scripts/validate_docker.sh` step 7 scrapes the running MOCK server over HTTP inside the `--network none` image: 401 without the key; with the key, the Prometheus text format with synthetic counters only, no provider or quota activity, in-flight 0 and no key in the text.

## M08.2 quota audit history tests

- **`tests/integration/test_audit_m08.py`** (52 tests; synthetic ledgers, injected clocks, in-process providers, temporary databases; no owner database):
  - **migration:** a populated v4 ledger (COMMITTED, UNKNOWN, RELEASED, EXPIRED rows, a cooldown) migrates to v5 with every row, amount, pin, scope fingerprint and availability unchanged; repeated and concurrent (8 threads) activation create one coverage event; an injected failure rolls back to an unchanged v4; versions 6 and 99 are refused; disabled audit never migrates and refuses an active ledger; evidence renewal and regression refusal behave identically with and without auditing;
  - **capture:** every lifecycle transition (creation, dispatch, release, a no-op release, lease expiry, outcome-uncertain and usage-missing UNKNOWN, orphan recovery by the M05 command, late reconciliation) is captured, and the last event matches the ledger state; quantities distinguish estimates, charged amounts and provider-confirmed usage; refused and rolled-back transactions (including a failed commit) leave no event; pruning keeps the final UNKNOWN state and amounts; the documented manual marker clear is captured by the trigger (not while coverage is off);
  - **delivery:** pending events survive a restart and are delivered once; a destination failure keeps every event and is reported; crashes before the destination commit and between the commit and the acknowledgment are recovered without loss or duplicates; a conflicting duplicate is an integrity failure that overwrites nothing; 4 concurrent writers (160 reservations) and 2 concurrent drains deliver exactly 481 distinct events;
  - **retention and coverage:** only expired history is removed; late deliveries are flagged and kept one full period; pending events survive every cleanup; coverage start, end and restart (epochs) are recorded without imported history, and a pre-coverage UNKNOWN row pruned under coverage is observed;
  - **capacity:** the outbox refuses only new reservations; three in-flight dispatches reconcile while the outbox is full; pruning is deferred without room; a full destination stops delivery without loss or deletion;
  - **gateway:** backpressure refuses before dispatch (no provider call, no retry) and clears after delivery; it never causes a virtual-alias fallback; audit operations never change quota usage; MOCK and REPLAY refuse auditing and create nothing; disabled auditing creates nothing; a cache hit creates no event; scraping metrics changes nothing; unsafe paths, collisions, symlinks, group-readable directories, foreign databases (a ledger copy, protected storage) and a newer schema are refused;
  - **privacy:** no prompt, answer, exception text, key, credential, account, alias, model or path in the outbox, the audit database files or the export; exported fields are an allowlist; owner-only permissions;
  - **CLI:** status, history, export and the cleanup dry run leave both databases unchanged; drain is bounded; cleanup and deactivate require explicit confirmation; missing, colliding and unconfigured databases are refused and nothing is created; the CLI loads no provider or credential module;
  - **example:** `examples/audit_offline.py` passes its 15 steps in a clean subprocess and refuses any `ZEROCOST_*` variable.
- **Unchanged:** the 981 earlier tests (the M08.1 baseline) are kept unmodified.
- **Final targeted review (8 tests):** unsafe deactivation refused (pending events, destination unavailable, outbox at capacity, RESERVED, DISPATCHED, UNKNOWN without acceptance) with nothing changed; an accepted end recorded as incomplete; reconciliation after deactivation; reactivation as a new epoch after a gap; a complete end; a deactivated v5 ledger restarted with auditing disabled keeps every row, pin and UNKNOWN charge and is never downgraded; the claim invariant over every terminal path and idempotent repeats; repeated UNKNOWN → UNKNOWN refused at capacity; capacity reduction with outstanding reservations; destination saturation leading to controlled backpressure without loss; read-only CLI commands never create, migrate, recover or renew.
- **Docker:** `scripts/validate_docker.sh` step 11/13 runs one audited LIVE reservation through a fake provider on tmpfs inside the `--network none` image, checks the v5 ledger, then drains and exports with the audit CLI in a child process (no prompt or completion text, no re-delivery).

## M08.3 diagnostics and recovery tests

- **`tests/integration/test_doctor_m08.py`** (34 tests; synthetic settings, ledgers, stores and audit databases in temporary directories; injected `now`; no owner data):
  - **read-only:** MOCK creates nothing; a missing ledger is reported and not created; a v4 ledger with an expired lease and an orphaned dispatch keeps its bytes, schema and states, and no lock file appears; on a v5 ledger the doctor neither delivers, cleans up nor activates; protected storage is neither cleaned up nor decrypted; a subprocess check shows that the doctor and `quotas.admin` load no provider, HTTP or credential module;
  - **configuration and evidence:** valid LIVE configuration with recorded evidence; owner-attested labelling; expired and expiring evidence; a missing target and a missing storage key; registry targets evaluated through the guard; contradictory and invalid settings (the value is never shown); disabled features;
  - **quota:** rolling and fixed windows with reset, earliest and full release times; exhaustion; UNKNOWN charges and concurrent slots distinguished; cooldowns; ledger clock ahead of the wall clock;
  - **storage and audit:** valid store, wrong key, unsafe permissions, missing store; outbox pending and backpressure; destination unavailable, full and saturated; incomplete coverage; disabled configuration on an active ledger;
  - **output:** no secret, identifier or path in the output; the JSON contract, human output and exit codes 0, 1, 2, 3 and 64; bounded output with many targets and limits;
  - **recovery:** `unresolved` and `preview` are read-only; unconfirmed, invalid and ineligible requests are refused; active work (a held lock, an unexpired lease) is never recovered; a valid release frees only the slot and keeps the charges, and a repeat is refused; concurrent releases succeed exactly once; the audit event is recorded and claims are respected; a failed recovery changes nothing; missing and unsupported ledgers are refused; CLI errors are sanitized;
  - **tightening:** the open-only audit store refuses a shared directory;
  - **example:** `examples/doctor_offline.py` passes its 15 steps in a clean subprocess and refuses any `ZEROCOST_*` variable.
- **Unchanged:** the 1033 earlier tests (the M08.2 baseline) are kept, and no assertion was weakened.
- **Docker:** `scripts/validate_docker.sh` step 12/14 runs the doctor (MOCK, then LIVE on a synthetic ledger with an UNKNOWN slot) and the recovery CLI on tmpfs inside the `--network none` image. It checks that nothing is created or changed by read-only commands and that `release-slot` keeps the reservation UNKNOWN and charged.

## M08.4 reliability tests

- **`tests/integration/test_reliability_m08.py`** (31 tests). Synthetic data, injected clocks, temporary files; sockets denied in the test process and in every child process.
- **Process interruption:** real SIGKILL at points the child announces on stdout, with pipes as barriers. No sleeps are used for coordination.
- **Coverage:**
  - **clock:**
    - the observed 55.754 ms step before dispatch and after dispatch;
    - restart with the clock behind;
    - expired evidence with a step;
    - a deterministic cross-process check that a commit between the snapshot and the clock read is not a false rollback (fails under the reversed-order mutation);
    - a 4-writer, 3-reader stress run on a global strictly increasing clock;
  - **recovery:**
    - `gateway_active` against another process's held lock (fails if the check is removed);
    - startup and admission refused within the bound while recovery holds the ledger;
    - recovery killed before commit; recovery committed;
    - two recovery processes (5 rounds);
    - recovery with the audit destination down;
  - **gateway process killed** before dispatch, at the provider, before reconciliation and after reconciliation, then restarted;
  - **SQLite:**
    - real lock contention at admission and at reconciliation;
    - read-only, corrupt and future-schema ledgers;
    - activation killed inside its transaction;
  - **audit:**
    - activation committed with an unusable destination;
    - deactivation killed before and after commit;
    - coverage markers at destination capacity;
    - end delivered but not acknowledged;
    - saturated outbox and destination with mandatory reconciliation, slot recovery and deferred pruning;
  - **metrics:** collector failure during complete and interrupted streams, with audit;
  - **sanitization:** sentinels across all failure paths;
  - **example:** `examples/reliability_offline.py`, 15 steps, refuses `ZEROCOST_*` variables.
- **Harness:** `tests/conftest.py::host_clock_steps_isolated` (see ARCHITECTURE, M08.4).
- **Repetition:**
  - the file passed 10 of 10 runs;
  - 5 existing concurrency tests passed 10 of 10 runs;
  - `test_virtual_client_compat.py` passed 20 of 20 runs;
  - the full suite passes under umask 0077.
- **Docker:** `scripts/validate_docker.sh` step 13/15 SIGKILLs a worker after dispatch inside the `--network none` image. It then recovers the worker as UNKNOWN, releases the slot with the CLI (charges unchanged) and refuses a 55.754 ms backward clock step.
