# H03 — Hackathon Configuration and Operator Guide

| Item | Value |
| --- | --- |
| Status | **VALIDATED** (owner, 2026-12-07, within the documented offline scope; the H04 container commands had not yet been run) |
| Branch | `hackathon-readiness`, on top of `8839bb0` (`feat(h02): improve bounded agent and structured output compatibility`) |
| Date | 2026-12-07 |
| Scope | Configuration, documentation, offline examples and their tests. **No production code change** |
| Live inference | None. Synthetic providers only (`httpx.MockTransport`); sockets and DNS blocked |
| Commit | `docs(h03): add hackathon agent configuration and operator guide` on `hackathon-readiness` (local commit authorized by the owner at H03 closure; not pushed) |

**Labels used in this report:**
- **OFFLINE:** passes against the real gateway with synthetic providers.
- **LIVE (owner-reported):** earlier owner evidence (H00 report, section 2).
- **NOT VERIFIED:** not tested.

## 1. H02 closure (section 0)

H02 was marked VALIDATED and H03 IN_PROGRESS in the H02 report, ROADMAP and `CLAUDE.md`. They were committed locally as `8839bb0`, `feat(h02): improve bounded agent and structured output compatibility`.

The following checks ran on the staged content before that commit:
- the corrected privacy gate (exits 1 on a match), after verifying that it rejects a staged synthetic sentinel, which was then removed;
- the credential scan;
- `git diff --cached --check`.

The H01 commit was not rewritten. Nothing was pushed or merged.

## 2. Deliverables

| Deliverable | File |
| --- | --- |
| Generic agent configuration example | [`config/agent.example.yaml`](../../config/agent.example.yaml), [`config/agent.example.env`](../../config/agent.example.env) |
| Candidate capability declarations for H05, kept separate | [`config/agent.h05-candidates.example.yaml`](../../config/agent.h05-candidates.example.yaml) |
| Agent integration guide: profiles, budgets, lifecycle, Gemini capacity, quota planning | [`AGENT_GUIDE.md`](AGENT_GUIDE.md) |
| Minimal offline examples | [`examples/agents/`](../../examples/agents/): six examples, the shared `_offline.py`, and the H04 registry generator |
| Smoke tests and measured facts | `tests/integration/test_agent_examples_h03.py` (26 tests) |
| Exact H04 rehearsal instructions | [`H04_REHEARSAL.md`](H04_REHEARSAL.md) |
| Revised H05 canary plan | [`H05_CANARY_PLAN.md`](H05_CANARY_PLAN.md) |
| Harness reuse (test-only refactor) | `tests/agent_harness/synthetic.py`. The bodies of the `verified_settings` and `registry_data` fixtures moved out of `tests/conftest.py` unchanged, so the examples can reuse them. `conftest.py` now calls them (+7 / −208 lines) |

**Not changed:**
- `src/`, `pyproject.toml` and `uv.lock`;
- `.env.example` and the existing `config/*.example.yaml`;
- any private file;
- production defaults.

## 3. Provider profiles (guide section 2)

| Profile | Role | LIVE (owner-reported) | OFFLINE only (H01/H02) | Unsupported |
| --- | --- | --- | --- | --- |
| A: Groq | Primary agent | Text, 2-turn tools, text streaming, one streamed tool call | Loops of 5 to 20 turns, `json_object`/`json_schema`, JSON after tool history, nested schemas, `parallel_tool_calls`, `name`, text blocks | Vision, audio, server tools |
| B: Gemini native | Secondary agent | Text, 2-turn native continuation | Loops of 5 to 20 turns, text blocks, token-limit stops | JSON output (with or without history), `parallel_tool_calls`, `name`, tool streaming, named or required `tool_choice` |
| C: OpenRouter | Complementary text | Text (one free endpoint) | Tools, JSON, H02 features | Tools DEFERRED live (H00 findings) |

Two things are not established by any of this:
- **Model availability, pricing and quotas.** No current provider model availability, pricing or quota is stated anywhere.
- **Live readiness of new features.** No new capability is enabled because synthetic tests passed.

## 4. Configuration examples

**`config/agent.example.yaml`** follows the existing registry format:
- **Aliases:** physical `agent-groq`, `agent-gemini` and `agent-openrouter`; independent-task virtual aliases `agent-task` and `text-task`.
- **Routing:** one provider attempt, no 429 fallback, a 60 s deadline.
- **Local quota caps:** concurrency 2 per agent provider, per-minute and daily windows, and a **Gemini continuation guard** (see section 6).
- **Capabilities:** only the LIVE ones.
- **Fail-closed:** everything is disabled, evidence is expired (year 2000), and `free_only: true, live_enabled: false, paid_fallback_enabled: false`.

**`config/agent.example.env`:**
- output cap 1024 and provider timeout 30 s;
- the request and tool bounds;
- Gemini continuation at 1800 s and 256 entries (64 KiB per entry is fixed in code);
- live inference and paid fallback set to false;
- production defaults (256, 600 s, 128) are unchanged and asserted by a test.

**H05 candidates file:**
- **Groq:** `json_output`, `json_schema_output`, `json_after_tool_history`, `multiple_tool_calls`, `parallel_tool_calls`.
- **Gemini:** `multiple_tool_calls` only.
- **OpenRouter:** tools with `openrouter_reasoning: exclude`.

Each candidate names the H05 stage that must pass first. A test merges the candidates and validates the result, and checks that adding `json_after_tool_history` to the Gemini model is refused by the registry.

## 5. Offline examples (OFFLINE, all PASS)

| Example | Shows | Bounds | Result |
| --- | --- | --- | --- |
| `openai_agent_loop.py` | OpenAI SDK loop on a physical alias | 6 requests, 8 tool calls, 2 KiB results, `max_tokens` 512 | 4 requests, 3 tools, 4 COMMITTED |
| `langchain_tool_loop.py` | LangChain `bind_tools` and `ToolMessage` on Gemini native | 5 requests, 2 KiB, 512 | 3 requests, 2 tools, 3 COMMITTED |
| `langgraph_structured.py` | LangGraph loop, then `with_structured_output(strict=True)` on the same alias (capability asserted synthetically) | `recursion_limit` 8, 2 KiB, 512 | 2 tools, schema-valid answer, 4 COMMITTED |
| `fresh_request_workaround.py` | Gemini tool loop, then one fresh strict-schema request restating application-owned findings (no history, no tools, no signature) | 5 requests, 6 tool calls, 2 KiB, 4 KiB of findings | 4 COMMITTED |
| `pinned_task.py` | First turn on a virtual alias, then pin to the reported physical alias; two independent tasks | 4 requests and 4 tool calls per task | 2 tasks × 3, 6 COMMITTED |
| `quota_exhaustion.py` | A 429 `local_quota_exhausted` at request 4 stops the task; findings are kept; a separately authorized new task follows | 6 requests, 6 tool calls, 2 KiB | 3 + 1 COMMITTED, nothing dispatched for the refused request |

**Safeguards in every example:**
- it refuses to run if any `ZEROCOST_*` variable is set;
- it replaces `socket.connect`, `create_connection` and `getaddrinfo`;
- it uses a temporary ledger;
- it runs the allowlisted fictional tools only, with no `eval`, `exec` or `subprocess`.

The tests assert these points.

## 6. Gemini continuation findings (measured, not assumed)

Measured by `test_agent_examples_h03.py`, using the real store with a deterministic clock:
- **Entries per task.** One agent with 5, 10 or 20 turns holds 5, 10 or 20 entries **after it finishes**. They remain one second before the lifetime ends and are gone only after it.
- **Concurrent agents.** 2, 4 or 8 concurrent 5-turn agents hold 10, 20 or 40 entries.
- **Text-only answers.** A text-only native answer with no tools also takes one entry.
- **New finding: no sharing.** A repeated, identical task **does not share** entries (6 entries for 2 × 3 turns). The gateway issues new tool-call IDs on every answer, so the transcript is never identical. The store-level reuse described in H02 applies only to byte-identical transcripts, so capacity planning must assume no sharing.
- **Task longer than the lifetime.** Turns at t, t+590 s and t+601 s with a 600 s lifetime: the third turn is refused with 400 `continuation_unavailable` **before dispatch** (2 COMMITTED, no reservation for the third).
- **Full store.** A full store refuses the next turn of an **active** task.
- **Continuation guard (new, using existing features only).** A rolling `REQUESTS` limit whose window equals the lifetime and whose capacity is below `max_entries` turns store exhaustion into a pre-dispatch 429 `local_quota_exhausted`. The store never fills.

**Recommendations** (guide section 5), for 1800 s and 256 entries:
- at most 4 concurrent Gemini tasks;
- at most 20 turns per task;
- each task finished within 20 minutes;
- at most 2 KiB per tool result and at most 2048 output tokens per turn;
- the guard at 240 requests per 1800 s.

The guide also documents the post-inference oversized-state failure (COMMITTED and charged, no answer), restart loss, and the longer retention of sensitive data in memory. No eviction mechanism or cleanup API was added.

## 7. Quota planning (guide section 6)

The guide explains:
- reservations (input estimate plus the full `max_tokens`);
- `actual` against the other accounting bases;
- UNKNOWN, kept in full;
- the rolling, fixed, calendar-day and concurrent windows.

It reproduces the H01 synthetic table, clearly labelled as synthetic. It shows that a 6,000-token per-minute limit refuses turn 10 of a 10-turn task (6,232-token reservation) although the task uses far less. The estimator and accounting are unchanged.

## 8. H04 preparation

[`H04_REHEARSAL.md`](H04_REHEARSAL.md) gives exact commands for:
- **Image:** `validate_docker.sh` 15/15 and an image showing 3.12.16 with OpenSSL 3.5.10.
- **Gateway:** `local_server` under `--network none`, read-only, all capabilities dropped and `no-new-privileges`. The ledger is a **named volume directory** (uid 10001, 0700) and the registry directory is mounted read-only.
- **Clients:** a trusted standard-library client in the shared namespace; a published-port copy that the host cannot reach; restart persistence; a separate locked SDK client image.
- **Clean-up:** removes only labelled resources.

**Generator:** `examples/agents/h04_rehearsal_registry.py` writes a fake owner-attested registry from `config/agent.example.yaml`. The evidence expires after 2 hours, the credentials are `ZC_H04_*` dummies, and the generator refuses to overwrite a file.

**Verified in-process (OFFLINE):** with this registry, `/v1/models` behaves as follows:

| Request | Result |
| --- | --- |
| Loopback client | Lists the aliases |
| Bridge address (172.17.0.1) | Lists nothing |
| `X-Forwarded-For` header | Lists nothing |

At startup the ledger directory contains `quotas.sqlite3` (WAL mode) and `quotas.sqlite3.init.lock`; `-wal`, `-shm` and `.quota-locks/` appear during use. A directory mount is therefore required, not a single-file mount.

**Not verified:** the Docker commands themselves, mount-point creation under `--read-only`, and the client image build. These are H04 work.

## 9. H05 preparation

[`H05_CANARY_PLAN.md`](H05_CANARY_PLAN.md) defines eight stages in the required order:
1. Groq short loop;
2. Gemini short loop;
3. Groq structured answer after tool history;
4. nested and optional schemas;
5. a real LangChain or LangGraph client;
6. longer loops;
7. OpenRouter tools, only if an endpoint is confirmed;
8. streaming, only if time allows.

The hard cap is 48 requests. For each stage the plan gives:
- the maximum number of requests;
- the maximum reserved tokens for the stage and per request;
- `max_tokens` 1024;
- the required capabilities (candidates merged per stage);
- the expected accounting;
- shared pass criteria and stop conditions.

**Immediate stop conditions:**
- unexpected UNKNOWN;
- a malformed provider response;
- an authorization failure;
- pricing uncertainty.

**Never allowed:** stale attestations, paid fallback, quota circumvention or reset. Not executed.

## 10. Findings

| ID | Finding | Action in H03 |
| --- | --- | --- |
| H03-F1 | LangChain `with_structured_output(method="json_schema")` sends `strict: false` by default. The contract accepts only `strict: true` and refuses the request with 400 `invalid_request`. | Documented. The examples pass `strict=True`, and a test pins the refusal. No production change. Accepting `strict: false` would weaken schema enforcement and would need a separate owner decision. |
| H03-F2 | Repeated tasks never share Gemini continuation entries. | Capacity guidance assumes no sharing (section 6). |
| H03-F3 | The quota ledger needs a writable directory (WAL sidecars, init lock, dispatch locks). | H04 uses a directory volume. Live migration of the owner ledger is an H04 owner decision. |
| — | No blocking production defect was found. | — |

## 11. Verification results

All commands ran on 2026-12-07.

| Check | Command | Result |
| --- | --- | --- |
| Full suite, complete locked groups (isolated environment equivalent to `.venv-agents`) | `env -i PATH=/usr/bin:/bin <venv>/bin/pytest -q -p no:cacheprovider -rs` | **1,472 passed, 0 skipped** (= 1,446 at H02 + 26 new) |
| Full suite, unmodified `.venv-local` | same with `.venv-local` | 1,463 passed, **9 skipped** (LangGraph not installed: the 8 H01 skips plus `langgraph_structured`). These are skips, not passes |
| Linux, locked, non-root (uid 1000; `python:3.12-slim@sha256:5b5f…`, uv 0.9.26, offline cache) | `uv lock --check`, `uv sync --locked --all-groups`, `uv run --locked --all-groups pytest -q` | Lock **PASS** ("Resolved 96 packages"); **1,465 passed, 7 skipped** (`test_protected_storage.py:898`, git unavailable in the image) |
| Agent compatibility tests (H01, H02, H03) | `pytest -q tests/integration/*_h01.py *_h02.py *_h03.py` | **298 passed** |
| Example smoke tests | `pytest -q tests/integration/test_agent_examples_h03.py` | 26 passed (all-groups environment); 25 passed and 1 skipped in `.venv-local` |
| Ruff | `ruff check .` and `ruff format --check .` | PASS (199 files) |
| `docker compose config --quiet` | — | PASS |
| `git diff --check` and a trailing-whitespace scan of the new files | — | PASS |
| Privacy scan (added lines plus the new files: personal name, home paths, e-mail, key patterns) | scratch script, exits 1 on a match | PASS: 0 matches. An earlier run matched the test's own macOS home-directory pattern string, which was then split |
| gitleaks (pinned image, redacted, scratch copy of tracked and new files) | — | 1 finding: the known `curl-auth-header` in `docs/milestones/M07_1_VALIDATION_REPORT.md:183`. Two first-run findings on key-shaped synthetic strings in the H03 test were removed by using the harness value `gateway-test-secret` |
| Relative links in the H03 and hackathon documents and configuration files | link checker | PASS: 0 broken |
| `sh scripts/validate_docker.sh` | — | **NOT RUN in H03**: no image input changed. It is H04 step 2.1 |

## 12. Limitations

- **Not live:** every H02 capability, every long loop and every H05 figure remains NOT VERIFIED live. The budget caps are planning ceilings built from synthetic estimator measurements.
- **H04 commands:** not executed (see section 8).
- **Owner live ledger:** its location for container use is not decided.
- **`.venv-local`:** lacks LangGraph, so 9 tests skip there. Use `.venv-agents` (H01 report section 13.1).

## 13. Owner-operated offline commands

```sh
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q -rs
env -i PATH=/usr/bin:/bin .venv-agents/bin/pytest -q tests/integration/test_agent_examples_h03.py
for f in openai_agent_loop langchain_tool_loop fresh_request_workaround pinned_task quota_exhaustion langgraph_structured; do
  env -i PATH=/usr/bin:/bin .venv-agents/bin/python examples/agents/$f.py || break
done
env -i PATH=/usr/bin:/bin .venv-local/bin/ruff check . && env -i PATH=/usr/bin:/bin .venv-local/bin/ruff format --check .
```

## 14. Status

H03 is **VALIDATED** (owner, 2026-12-07, offline scope). It was committed locally as `docs(h03): add hackathon agent configuration and operator guide`; nothing was pushed or merged.
