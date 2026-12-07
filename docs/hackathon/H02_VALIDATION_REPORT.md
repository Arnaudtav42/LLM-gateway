# H02 — Targeted Agent Compatibility Improvements

| Item | Value |
| --- | --- |
| Status | **VALIDATED** (owner, 2026-12-07, within the documented offline validation scope; every new provider capability remains NOT VERIFIED live) |
| Branch | `hackathon-readiness`, on top of `c57bf18` (`test(h01): establish multi-provider agent compatibility baseline`) |
| Date | 2026-12-07 |
| Scope | Narrow production changes for agent compatibility, regression tests, documentation |
| Live inference | None. Every provider is a scripted `httpx.MockTransport`; sockets and DNS stay blocked |
| Commit | `feat(h02): improve bounded agent and structured output compatibility` on `hackathon-readiness` (local commit authorized by the owner at H02 closure; not pushed) |

**Labels used in this report:**
- **Offline verified:** passes against the real gateway with synthetic providers.
- **Live:** NOT VERIFIED for every H02 behaviour. No provider has confirmed that it accepts the new request shapes.

## 1. H01 consolidation commit

| Item | Value |
| --- | --- |
| Commit | `c57bf18e5e76cf75c2a1f796c30a588f8ff5488b` |
| Subject | `test(h01): establish multi-provider agent compatibility baseline` |
| Author / committer | `Arnaudtav42` with the GitHub no-reply address |
| Parent | `4e58946` (`docs(h00): assess hackathon agent readiness`) |
| Content | 19 files: the harness, six H01 test files, `pyproject.toml` (examples group), `uv.lock`, `tests/conftest.py`, `.gitignore` (`.venv-agents/`), the H01 report (VALIDATED, section 13: limitations and the isolated install command), ROADMAP and `CLAUDE.md` (H01 VALIDATED, H02 IN_PROGRESS) |
| Checks before the commit | `git diff --cached --check`; gitleaks on the staged tree (only the known `docs/milestones/M07_1_VALIDATION_REPORT.md:183` finding); full suite in the isolated all-groups environment (1,339 passed); Ruff check and format |
| Pushed | No |

**Correction.** The privacy grep in that check chain matched the public GitHub owner name in the existing repository URL in `CLAUDE.md`. That content was already tracked and approved, and no personal data entered the commit; I re-checked this afterwards: 0 matches for name, home path or e-mail patterns in the added lines. However, the grep was written as `! …`, which does not stop a `set -e` chain, so it could not have blocked the commit. Later check chains use an explicit `if … then exit 1`.

## 2. Findings addressed

| H01 item | Priority | Result |
| --- | --- | --- |
| N1: JSON answer after tool history refused | P0 | **Implemented**, gated by a new explicit capability (section 5) |
| F03 / direction C: optional, nested and recursive schemas refused | P0 | **Implemented** for nullable `anyOf` and acyclic local `$defs` references; recursion stays refused (section 5.2) |
| F02 / direction A: `parallel_tool_calls` refused | P1 | **Implemented** (section 6) |
| N2: Gemini `MAX_TOKENS` without text gives 502 and UNKNOWN | P1 | **Implemented** (section 7) |
| Direction F: Gemini continuation settings | P1 | **Implemented**, operator-only and bounded (section 8) |
| Direction B: OpenRouter diagnostic reason codes | P1 | **Implemented** as closed `detail` codes (section 9) |
| N4: Gemini disallowed parallel calls log `unspecified` | P1 | **Implemented** (section 9) |
| Direction D: message `name` | P2 | **Implemented** (section 4) |
| Direction E: text-only list content | P2 | **Implemented** (section 4) |
| N3: Gemini 64 KiB entry limit | Deferred | Limit kept. Attribution corrected and both failure modes pinned (section 11) |
| Estimator, UNKNOWN charges, streaming changes, strict function tools, images | Deferred | Unchanged (section 11) |

## 3. Actual production changes

15 files: 12 source files, `.env.example` and two example configurations; 358 lines added, 27 removed (`git diff --shortstat -- src .env.example config`). There is no new dependency, no schema migration, no routing change and no change to any default.

| File | Change |
| --- | --- |
| `domain/contracts.py` | `validate_schema(..., local_refs=)`. New `expand_local_refs()`: bounded inlining of `#/$defs/<name>` references, refusing cycles, other forms, nested `$defs` and validating siblings, with a size budget applied *during* expansion and a depth limit. `JSONSchemaSpec` expands, re-applies the byte and depth limits to the result, and admits only the nullable `anyOf`. `ChatMessage.name` (pattern-bounded; refused on tool results). Text-only block lists flattened before validation. `CompletionRequest.parallel_tool_calls` (strict boolean, requires `tools`). The JSON-plus-tools refusal now applies to *declared tools* only |
| `config/registry.py` | Capability `json_after_tool_history`. `supported_parameters` may list `parallel_tool_calls`. Both are refused for non-Groq/OpenRouter models |
| `security/dispatch.py` | JSON after tool history requires `json_after_tool_history` in both capability sets. `parallel_tool_calls` must be listed in `supported_parameters` (Groq, OpenRouter); `true` requires `multiple_tool_calls`. A named message is refused for Gemini targets |
| `core/service.py` | Continuation store built from the settings. `parallel_tool_calls: false` lowers the "multiple calls allowed" flag for the streaming and Gemini adapters, and the post-check refuses more than one call |
| `core/recording.py` | `parallel_tool_calls` and `name` classified; a request using either is not recordable, so it is never cached either |
| `providers/litellm_adapter.py` | Forwards `parallel_tool_calls` and checks it in the outbound-payload verification. Adds `TOOL_CALL_DETAILS` and `tool_call_detail()` for sanitized sub-reasons |
| `providers/http_adapter.py`, `providers/streaming.py` | Forward `parallel_tool_calls` (never for Gemini) |
| `providers/gemini_native.py` | Valid empty `MAX_TOKENS` handled as `length` with nothing stored. Specific closed reasons instead of `unspecified` |
| `providers/gemini_continuation.py` | Approved upper bounds (1800 s, 256 entries, 64 KiB per entry, 16 MiB payload) enforced in the constructor |
| `domain/errors.py` | New reason `unexpected_parallel_tool_calls` |
| `settings.py`, `.env.example` | `ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS` (60–1800, default 600) and `ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES` (1–256, default 128) |
| `config/*.example.yaml` | Comments only |

**Documentation:**
- `docs/M06_AGENT_COMPATIBILITY.md`: three corrected sentences and a new "H02 additions" section.
- `docs/SECURITY.md`: two corrected sentences (schema subset, continuation lifetime and retention).

**Tests:**
- New: `tests/integration/test_agent_compat_h02.py`, 96 tests.
- Harness: `Turn.raw_response`.
- Updated where behaviour changed on purpose: H01 framework, harness, budget and diagnostic tests; `test_openrouter_tool_diagnostics.py` (the two `detail` values); `test_agent_contracts_m06.py` and `test_gateway.py` (the two shapes that became valid, replaced by stricter negative cases).

## 4. Supported request compatibility matrix

| Request feature | Groq | OpenRouter | Gemini (native) | Live |
| --- | --- | --- | --- | --- |
| Tool loop, physical alias | Offline verified (H01) | Offline verified (H01) | Offline verified (H01) | NOT VERIFIED (long loops) |
| JSON after completed tool history | Offline verified; needs `json_after_tool_history` | Same | Refused (no JSON output; registry refuses the assertion) | NOT VERIFIED |
| Nullable `anyOf`, local `$defs`/`$ref` in `json_schema` | Offline verified (sent inlined) | Same | n/a | NOT VERIFIED |
| `parallel_tool_calls: false` | Forwarded if listed; otherwise 400; gateway-enforced | Same | Not forwarded (no field); gateway-enforced | NOT VERIFIED |
| `parallel_tool_calls: true` | Forwarded if listed and `multiple_tool_calls` | Same | Accepted only with `multiple_tool_calls`; not forwarded | NOT VERIFIED |
| Message `name` (system/user/assistant) | Forwarded | Forwarded | 400 before dispatch | NOT VERIFIED |
| Text-only content blocks | Sent as one string | Same | Sent as one text part | n/a (gateway-side transformation) |
| Image, audio, file blocks | 400 | 400 | 400 | — |
| Virtual alias with tool history | 400 (guard kept) | 400 | 400 | — |

**Frameworks** (real client request shapes, offline):
- **LangChain:** `with_structured_output` (default, `json_schema`, `json_mode` and `function_calling`), optional and nested models, `bind_tools(parallel_tool_calls=…)`, `AIMessage.name`, `HumanMessage.name`, text blocks.
- **LangGraph:** `create_react_agent(response_format=Flat)` now returns `structured_response`. The final request carries the tool history, `response_format` and no `tools`.
- **OpenAI SDK:** `parse()` with optional and nested models.
- **Direct HTTP:** every case.

**Still refused (6 pinned `baseline_refusal` tests):**
- virtual-alias tool histories (LangChain and LangGraph);
- recursive models;
- image blocks;
- strict function tools;
- Gemini tool streaming.

## 5. Structured-output behaviour

### 5.1 JSON after tool history (N1)

**The rule found.** `CompletionRequest.model_post_init` refused `response_format` whenever `uses_tools()` was true, and tool *history* counts as tool use. The reason was conservative: the OpenAI-compatible APIs accept a JSON answer after a tool exchange, but no target had asserted it, and Gemini's native path has no JSON output. A request that also declares `tools` would let a model choose between a call and JSON, and that ambiguity remains refused.

**The new rule:**
- JSON output is refused only when `tools` are declared, so `tool_choice` cannot appear either.
- The existing history checks still apply first: every call has exactly one result, nothing is pending, and IDs are unique.
- At dispatch, the target must assert `tool_history`, the JSON feature (`json_output` or `json_schema_output`) and the new `json_after_tool_history`, all in **both** capability sets.
- Only Groq and OpenRouter may assert it. Virtual aliases still refuse histories.
- If the model returns a tool call anyway, it is refused as `unexpected_tool_calls` (UNKNOWN) and never becomes executable.
- Invalid JSON gives 502 after reconciliation (COMMITTED), with no repair call.

**Tests (offline):**
- accepted on Groq and OpenRouter for `json_object` and `json_schema`;
- refused before dispatch when any one of the capabilities is missing, including an upstream-only assertion;
- unresolved, unknown or duplicate results refused;
- tools plus JSON refused;
- Gemini assertion refused by the registry;
- virtual alias refused;
- an invalid answer and a tool-call answer both fail closed;
- quota exhaustion before the structured request: `429` before dispatch, earlier turns COMMITTED;
- LangGraph `response_format` agent and the S07 harness scenario.

**Workaround kept** for targets that do not assert the capability: send one fresh request without tool history that restates the findings.

### 5.2 Bounded schemas

**What is accepted:**
- **Nullable `anyOf`:** exactly two branches, one of which is exactly `{"type": "null"}`, with annotations (`title`, `description`, `default`) as the only siblings.
- **Local references:** `$ref` of the form `#/$defs/<name>` to a root-level definition, again with annotation siblings only. Arrays with `items`, `minItems` and `maxItems`, required lists and `additionalProperties` were already accepted and are kept.

**Inlining.** References are inlined inside the contract, so the client's schema is replaced by an equivalent reference-free schema before anything else sees it:
- The estimator, the cache and recording identities, the upstream body and the response post-check all use the same schema. A test asserts that a referenced schema and its inlined form give one identical request and one identical estimate.
- A schema without any `$ref` is returned unchanged, including any unused `$defs`.
- Every restriction is kept. Tests check `required`, `additionalProperties`, `maxItems`, `maxLength` and annotations after inlining.

**Bounds:**
- the existing 16 KiB and depth-16 limits apply to the source schema;
- a size budget of about 16 KiB is applied *while* expanding, so an exponential schema is refused early: a 1.6 KB schema that would expand to 32,768 copies is refused in 0.35 ms;
- the existing byte and depth limits are applied again to the expanded schema, together with the settings limits at dispatch.

**Refused (tested):**
- direct and indirect cycles;
- remote references, `#/definitions/…`, JSON-pointer paths into a definition and missing definitions;
- `$dynamicRef`;
- nested `$defs`;
- validating keywords beside `$ref`;
- `anyOf` that is not nullable, has three branches or has a validating sibling;
- `oneOf`;
- over-deep and over-large expansions.

Tool parameter schemas are unchanged and still refuse every reference.

**Provider differences:** none on the gateway side, because providers receive the inlined schema. Whether each provider accepts `anyOf` with `null` in strict `json_schema` mode is **NOT VERIFIED live**.

## 6. Tool-call behaviour (`parallel_tool_calls`)

| Case | Behaviour (offline verified) |
| --- | --- |
| Field omitted | Unchanged: nothing forwarded; more than one call needs `multiple_tool_calls` |
| Groq / OpenRouter, listed in `supported_parameters` | Forwarded verbatim (LiteLLM's outbound-payload check includes it) |
| Groq / OpenRouter, not listed | `400 unsupported_capability` before reservation: never silently dropped |
| `true` without `multiple_tool_calls` | `400` before reservation |
| `false`, provider still returns 2 calls | `502`, reason `post_check_tool_calls`, **COMMITTED** (valid usage kept), even when the model asserts `multiple_tool_calls` |
| `false`, Gemini | Not forwarded (no field); 2 calls give `502 unexpected_parallel_tool_calls`, UNKNOWN (Gemini's existing accounting for a refused parse) |
| `false`, streaming | Forwarded; the stream fails before `[DONE]` at the second call; UNKNOWN |
| Registry lists the parameter for Gemini | Refused at load |
| LangChain `function_calling` structured output | Works with `named_tool_selection` and the listed parameter; refused (400) otherwise |

Tool argument, ID, name and count validation are unchanged.

## 7. Gemini truncation behaviour (N2)

Matrix tested through the native adapter (`test_gemini_termination_matrix`):

| Provider response | Result | Accounting |
| --- | --- | --- |
| `MAX_TOKENS`, no `parts` | 200, `finish_reason: length`, empty content | COMMITTED (valid usage) |
| `MAX_TOKENS`, empty text | same | COMMITTED |
| `MAX_TOKENS`, thought-only parts | same; thought text never returned or logged | COMMITTED |
| `MAX_TOKENS`, no usage metadata | 200, `length` | **UNKNOWN** (no usage is fabricated) |
| `MAX_TOKENS` with a function call | 502 `finish_reason_mismatch`, never returned as a call | UNKNOWN |
| `STOP` with no parts or empty text | 502 `missing_content` | UNKNOWN |
| `SAFETY` | 502 `unsupported_finish_reason` | UNKNOWN |
| No `content`, or `parts` not a list | 502 `unspecified` (malformed) | UNKNOWN |

In every case nothing is stored in the continuation store. A client cannot send an empty assistant message back, so no continuation can be needed. The reserved slot is released; a mid-conversation empty stop leaves the earlier entry intact (tested).

There is no retry and no fallback. Recording and cache already exclude `length`.

## 8. Gemini continuation configuration

| Setting | Default | Accepted range | Notes |
| --- | --- | --- | --- |
| `ZEROCOST_GEMINI_CONTINUATION_TTL_SECONDS` | 600 | 60–1800 | Counted from each write; reads never extend it |
| `ZEROCOST_GEMINI_CONTINUATION_MAX_ENTRIES` | 128 | 1–256 | One entry per assistant turn, across all Gemini conversations |
| Per-entry payload | 65,536 bytes | fixed | Unchanged |

**Properties:**
- **Operator-only.** Environment settings; the request contract rejects them as extra fields (tested).
- **Bounded twice.** Settings validation, and again in `ContinuationStore` (1800 s, 256 entries, 64 KiB, entries × bytes ≤ 16 MiB).
- **Bindings and storage unchanged.** Principal, target and prefix binding, HMAC tags, process-local storage and the absence of eviction are unchanged.

**Memory measured** (`tracemalloc`, a full store of 256 entries of about 64 KiB): payload ≤ 16 MiB, total traced allocation ≤ 16 MiB + 256 KiB. Implementation overhead is under 1 KiB per entry.

**Retention.** A longer lifetime keeps native model parts, which may hold sensitive context or thought signatures, in process memory longer. This is documented in `docs/SECURITY.md` and `docs/M06_AGENT_COMPATIBILITY.md`.

**Tests, with a deterministic clock:**
- lifetimes 600 and 1800: success at ttl−10 s, `continuation_unavailable` before dispatch after ttl;
- 256 entries with two interleaved conversations finishing while the store fills;
- the 257th entry refused before dispatch, with nothing evicted;
- room again after expiry;
- restart loses every entry.

**Behaviour to keep in mind:** a full store also refuses the *next turn of an active conversation*, because every turn stores an entry. With 256 entries, that is for example 25 concurrent 10-turn tasks.

## 9. OpenRouter and Gemini diagnostics

The OpenAI-compatible normalizer, which serves Groq and OpenRouter, keeps the reason `invalid_tool_call` and the UNKNOWN accounting. It now adds a closed `detail` code (`TOOL_CALL_DETAILS`), derived only from the validation error's location and type:

| Shape (H01) | `detail` |
| --- | --- |
| extra `index` key | `call_unexpected_field` |
| extra function key | `function_unexpected_field` |
| `arguments` not a string | `arguments_not_string` |
| empty or non-JSON `arguments` | `arguments_not_json` |
| array `arguments` | `arguments_not_object` |
| `arguments` too long | `arguments_too_long` |
| missing / empty / too-long `id` | `id_missing` / `id_empty` / `id_too_long` |
| `type` not `function` | `type_not_function` |
| invalid function name | `name_invalid` |
| `tool_calls` not a list | `tool_calls_not_list` |

Other closed codes (`call_not_object`, `function_missing`, `name_missing`, …) and a final `other` cover the remaining shapes.

**Gemini native reasons now used instead of `unspecified`:**
- `unexpected_parallel_tool_calls` (N4);
- `too_many_tool_calls`;
- `finish_reason_mismatch`;
- `unsupported_finish_reason`;
- `missing_content`.

`upstream_status` is 200 for these.

**Logging tests.** No argument value, tool name, content, thought text or signature reaches the log or the response. A synthetic secret argument and a dotted tool name are both checked. The streaming parser's reasons are unchanged.

## 10. Accounting and security regression results

| Invariant | Evidence | Result |
| --- | --- | --- |
| UNKNOWN never reduced | Timeout and malformed cases unchanged (H01); Gemini empty stop without usage stays UNKNOWN; refused Gemini parses stay UNKNOWN | PASS |
| COMMITTED only with valid usage | Post-check refusals (JSON, parallel `false`) are COMMITTED only on paths with validated usage | PASS |
| No fallback, no retry | One upstream request per refused case | PASS |
| Virtual-alias history guard | LangChain, LangGraph and the JSON-after-history request on a virtual alias: 400 | PASS |
| No mid-task provider switch | H01 task-pinning tests unchanged | PASS |
| No silent drop | Unlisted `parallel_tool_calls`, Gemini `name`, non-text blocks: all 400 | PASS |
| Name never affects identity | Two names under one key: one principal, one quota scope (the third request is refused at capacity 2); `client_identity` takes only the bearer; names not logged | PASS |
| Bounded schema work | Expansion budget, depth limit, re-validation of the expanded schema | PASS |
| Recording and cache | Named and `parallel_tool_calls` requests not recordable or cacheable; block content and string content are one identity | PASS |
| Existing security suites | `test_security_audit_m09.py`, `tests/unit/test_security_m05.py`, `test_audit_m08.py` | PASS: 147 passed |

## 11. Deferred findings

- **Estimator.** Not changed. H01 synthetic data cannot justify a replacement; measure reserved against reported usage in H05.
- **UNKNOWN charges.** Not reduced.
- **N3, corrected attribution** (pinned by `test_n3_oversized_answers_are_never_stored`). H01 attributed the 70,000-character refusal to the 64 KiB entry limit. It is in fact the answer's 65,536-**character** content limit: 502, UNKNOWN, `unspecified`. The 64 KiB **byte** entry limit is reached by a valid answer of, for example, 40,000 two-byte characters. That answer is reconciled (COMMITTED), then refused with `400 continuation_unavailable` and never stored, so the client is charged and gets no answer. Both limits are kept. **Recommendation:** keep tool results and answers well below 32,000 characters on Gemini tool loops, and set `max_tokens` accordingly.
- **Streaming.** The streaming tool-call parser keeps its single `invalid_tool_call` reason. No other streaming change.
- **Strict function tools (`strict: true`), image, audio and file content.** Still refused.
- **Separator for text blocks.** Text blocks are joined with `\n`. Providers that receive a list would see separate parts; the gateway always sends one string. This is a documented transformation, not a provider behaviour.

## 12. Full verification results

All commands ran on 2026-12-07.

| Check | Command | Result |
| --- | --- | --- |
| Full suite, complete locked groups (isolated `.venv-agents`-equivalent in the scratch directory) | `env -i PATH=/usr/bin:/bin <venv>/bin/pytest -q -p no:cacheprovider -rs` | **1,446 passed, 0 skipped** |
| Full suite, unmodified `.venv-local` | `env -i PATH=/usr/bin:/bin .venv-local/bin/pytest -q -p no:cacheprovider -rs` | 1,438 passed, **8 skipped** (LangGraph not installed; these are skips, not passes) |
| H01 integration tests | `pytest -q tests/integration/*_h01.py` | 176 (included in the 272 below) |
| H02 regression tests | `pytest -q tests/integration/test_agent_compat_h02.py` | 96 passed |
| H01 and H02 agent tests together | both | 272 passed |
| Pinned refusals | `pytest -m baseline_refusal` | 6 (H01: 19; 13 turned into supported behaviour with negative cases kept) |
| Security and audit suites | `pytest -q tests/integration/test_security_audit_m09.py tests/unit/test_security_m05.py tests/integration/test_audit_m08.py` | 147 passed |
| Ruff | `.venv-local/bin/ruff check .` and `ruff format --check .` | PASS |
| `uv lock --check`, CI-equivalent non-root container run, Docker offline validation, `git diff --check`, secret and privacy scans | see section 12.1 | PASS (section 12.1) |

Test count: 1,446 = 1,339 (H01 baseline) + 96 (new H02 file) + 5 net from H01 tests split into success and negative cases (171 → 176) + 6 net from the two updated contract unit tests.

### 12.1 Results of the final checks

| Check | Result |
| --- | --- |
| `uv lock --check` (uv 0.9.26, Linux container `python:3.12-slim@sha256:5b5f…`, uid 1000) | PASS: "Resolved 96 packages" (no dependency change in H02) |
| `uv sync --locked --all-groups` and full suite, uid 1000 (non-root, so the permission tests are valid) | PASS: **1,439 passed, 7 skipped**. The skips are `test_protected_storage.py:898` "git unavailable" (no `git` in the slim image); these 7 tests pass on macOS, where `git` exists |
| `sh scripts/validate_docker.sh` (image built from the working tree; network none, read-only, no capabilities, uid 10001, synthetic data only) | **PASS 15/15**, including MOCK tools and JSON, record/replay, exact cache, audit, doctor, reliability, bound reservation and persistence across container replacement |
| `git diff --check` and a trailing-whitespace scan of the new files | PASS |
| Privacy scan of the diff and the new files (personal name, home paths, e-mail, provider key patterns) | PASS: no match |
| gitleaks (pinned image) on a scratch copy of tracked and new non-ignored files, redacted | 1 finding, the known `curl-auth-header` in `docs/milestones/M07_1_VALIDATION_REPORT.md:183`; nothing in H02 files |
| Relative links in the changed documents | PASS: 64 links, 0 broken |

## 13. Exact owner-operated offline commands

None of these needs credentials, provider network access or owner data. The first command creates the isolated environment from H01 report section 13.1 (`.venv-agents/`, ignored by Git) without modifying `.venv-local`.

```sh
# 1. Isolated environment with every locked group (once; see H01 report section 13.1):
PY=.runtime/python/cpython-3.12.16-macos-aarch64-none/bin/python3
TOOLS="${TMPDIR:-/tmp}/zcgw-uv-0.9.26"
"$PY" -m venv "$TOOLS"
printf 'uv==0.9.26 --hash=sha256:1b012e6c4dfe767f818cbb6f47d02c207c9b0c82fee69a5de6d26ffb26a3ef3c\n' > "$TOOLS/uv-requirements.txt"
"$TOOLS/bin/pip" install --require-hashes --only-binary :all: -r "$TOOLS/uv-requirements.txt"
UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT="$PWD/.venv-agents" \
  "$TOOLS/bin/uv" sync --locked --all-groups --python "$PWD/$PY"

# 2. Full suite, H02 regressions, pinned refusals:
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q -rs
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q tests/integration/test_agent_compat_h02.py
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q -m baseline_refusal

# 3. Lint, lock, Docker offline validation:
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check . && env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
"$TOOLS/bin/uv" lock --check
sh scripts/validate_docker.sh
```

**Enabling the new behaviour later (owner decision, live only after evidence):**
- Add `json_after_tool_history: true` to **both** capability sets of a verified Groq or OpenRouter model.
- Add `parallel_tool_calls` to its `supported_parameters` only after verifying that the endpoint accepts it. For OpenRouter, `require_parameters: true` already makes OpenRouter refuse endpoints without it.
- Set the continuation settings only if a Gemini task needs more than 10 minutes or 128 turns.

## 14. Revised H03–H05 plan

Each step needs explicit owner authorization.

| Step | Content | Change from H00/H01 |
| --- | --- | --- |
| **H03: configuration and documentation** | Disabled-by-default hackathon registry example including the H02 assertions as **commented** options; agent guide: physical-alias pinning per task, explicit `max_tokens`, JSON after tools (or fresh-request workaround), schema subset, `parallel_tool_calls` registry listing, Gemini lifetime and capacity planning, bounded tool results (N3) | Adds the H02 options and the N3 guidance |
| **H04: runtime rehearsal (offline)** | Unchanged from the H01 report section 10: shared network namespace, ledger *directory* mount, container replacement, image layer review | No change |
| **H05: live canary (owner-operated)** | The H01 report section 9 canary, plus: stage 3 adds **one** Groq JSON-after-tool-history request, and one with an optional nested model, but only if the owner asserts the new capability for that target after reading the provider documentation. Stage 4 adds LangChain `function_calling` with `parallel_tool_calls: false`, only if listed. Record the estimate-versus-usage ratio for each request (estimator decision deferred to after H05) | At most 3 more requests (cap 70); each new shape stops its stage on any refusal |
