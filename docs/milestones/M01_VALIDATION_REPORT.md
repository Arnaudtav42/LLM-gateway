# M01-V.1 — Risk-Based Security Review & Live Test Preparation

> **Owner decision (2026-12-03): VALIDATED** within the documented offline implementation scope. Live verification statuses recorded below are unchanged; the original status text is preserved as the historical record.

> Historical snapshot: statements below about live inference not being verified describe the time of the original report. The later owner-confirmed Groq evidence is recorded at the end of this file; it does not constitute formal milestone validation.

## Status and scope

**Prepared for one owner-operated localhost smoke test; not a security certification or milestone validation.** M01 remains READY_FOR_REVIEW. No live provider request was performed, no API key was requested or observed by the assistant, and M02 was not started. The assessment assumes a trusted single-user macOS host, no reverse proxy, one non-sensitive prompt, one authorized Groq Free-plan account/model, and a fresh owner attestation. Do not extrapolate it to public deployment or repeated automation.

## Owner-attested billing evidence

The owner reported a personal authorized Groq account on the Free plan, no registered payment method, and an available personal API key. In response to a follow-up, the owner confirmed having verified for the specific account and model that inference cannot incur charges, including after free limits are exhausted. The attestation was **recorded at 2026-12-01 03:35:21 UTC** and expires **2026-12-02 03:35:21 UTC** (04:35:21 Europe/Paris). Recording time is not an independently observed provider-verification time. The gateway did not inspect the account, payment settings or key.

[Groq's billing FAQ](https://console.groq.com/docs/billing-faqs) distinguishes the Free tier from paid Developer and says usage-based charges stop on the Free tier; [its rate-limit documentation](https://console.groq.com/docs/rate-limits) says exceeding limits returns 429. These sources plus the owner's explicit account/model confirmation support this narrowly scoped owner-attested policy, not an unconditional guarantee. Reverify if the account, model, payment configuration, policies or expiry change. No local estimate, Boolean, missing payment method or prompt bound can independently guarantee zero charges.

A separate, Git-ignored, mode-0600 `.env.owner-local` records these assertions and target aliases, contains no keys, and defaults to mock mode with live inference disabled. It is not automatically loaded. Existing `.env.local` was preserved. The attestation is tied to the configured account alias, credential alias and exact Groq model. Owner-attested execution requires explicit local-development authorization, no-charge confirmation, Free plan, no payment method, all existing free-only/billing/authorization checks, and an evidence lifetime at most 24 hours. Contradictions, missing evidence, expiration, paid fallback and nonlocal contexts fail closed. The normal application entry point does not activate the owner path; the dedicated `zerocost_gateway.local_server` binds `127.0.0.1`, disables Uvicorn proxy headers, rejects forwarded request headers and requires a loopback client and server address. A local proxy that strips headers cannot be reliably detected; do not use one. The earlier legacy/provider-verified policy retains its existing checks; `provider_verified` is still an operator assertion, not an independent lookup by this gateway.

## Dependency findings and risk disposition

See the complete component table and 91 advisory links in [DEPENDENCY_SECURITY_REVIEW.md](../DEPENDENCY_SECURITY_REVIEW.md). The last scan contained one critical and 32 high CVSS-vector matches, plus 45 medium, eight low and five unscored. Debian reported 89 open and two undetermined; 65 had urgency unassigned and 26 were marked unimportant. CVSS labels are generic severity, not proof of reachability here.

- **BLOCKING for the chosen path: none identified after mitigation.** The original host `.venv` used Python 3.12.2 and OpenSSL 3.2.1, preceding relevant security fixes; it is not the recommended smoke runtime. A separate ignored `.venv-local` now uses Python 3.12.16 and OpenSSL 3.5.9. The local launcher rejects older Python and unreviewed OpenSSL branches. [Python's security release](https://blog.python.org/2026/10/python-3152-31410-31318-31216-31118/) describes the compromised-CA mitigation. No base image migration or major gateway dependency upgrade was made.
- **REQUIRES_FURTHER_INVESTIGATION:** native-library reachability for the Debian image's glibc, libstdc++, OpenSSL, SQLite and util-linux matches is not fully proven. The critical [glibc mitigation-bypass entry](https://security-tracker.debian.org/tracker/CVE-2019-1010022) requires a separate stack overflow; Debian labels it unimportant and upstream disputes it. The selected host does not run Debian glibc. OpenSSL remains a real TLS dependency: QUIC, DANE, CRL-checked CMS, and GCM-SIV preconditions are not used in the reviewed request path, but native code was not exhaustively audited. Reassess before wider deployment.
- **ACCEPTABLE_WITH_DOCUMENTED_RISK for the specified one-request local test:** the reviewed executable, filesystem, package-manager and local privilege findings have no identified gateway request path under the stated assumptions; several tools remain installed and a hostile local user or privileged deployment changes the risk. LiteLLM's known supply-chain incidents remain relevant even though the pinned release is not among those identified and wheel hashes match PyPI metadata. Provenance and an OSV result do not establish that a package is harmless.
- **NOT_APPLICABLE only to the specific reviewed execution paths:** the bzip2 finding targets `bzip2recover`, absent from the image. The systemd matches concern daemons, service operations or sealed journals; only systemd libraries are installed and Uvicorn is PID 1. This is not a claim that the libraries are universally safe.

The 73 locked PyPI entries had no OSV matches in the prior 2026-12-01 batch scan; two Debian security fixes were applied and verified on rescan. Remaining package/version matches, source URLs and technical conditions are preserved in the dependency review. Local Python/native dependencies and publisher compromise carry residual risk; no exhaustive source, native-binary or builder-stage audit was performed.

## Offline validation

- Before changes: Ruff and 61 tests passed.
- Final: `.venv-local/bin/ruff check .` and `.venv-local/bin/ruff format --check .` passed; `.venv-local/bin/pytest -q` passed **95 tests**. A focused security/adapter/smoke-client run passed **45 tests**.
- Tests block outbound sockets and DNS. They exercise valid owner-attested local evidence, missing/expired/contradictory evidence, paid fallback, target and account/credential/model binding, disallowed remote/forwarded contexts, launcher binding, previously supported policy, and a mocked smoke client issuing one bounded request without proxies or redirects.
- An early test run found the OpenSSL version-tuple comparison interpreted the patch field incorrectly; this was corrected and the full suite passed. An initial offline environment sync failed because the newer uv cache lacked wheels; the exact locked wheels were subsequently downloaded, then tests ran offline.
- A credential-free localhost launcher check returned health 200 and unauthenticated models 401; a second check with synthetic credentials and evidence returned the configured model list. No inference endpoint was called. `docker compose config` and the locked Docker image build succeeded. An isolated container running as UID 10001 rejected a synthetic owner-attested request on the normal application with 403 and zero provider calls.

## Required local configuration

The following instructions are for the owner to run locally, not for sharing a key with the assistant. They use the prepared `.venv-local` and `.env.owner-local`; do not source `.env.local` or unrelated credential files. The owner-attestation file expires at the time above. After expiry, independently recheck the account and model and update the recorded timestamps and evidence; do not simply extend stale evidence.

Start a clean interactive shell from the repository. This clears inherited environment variables and does not read user startup files:

```sh
env -i PATH=/usr/bin:/bin TERM="${TERM:-dumb}" /bin/zsh -f
```

In that clean shell, explicitly load only the prepared non-secret evidence file. Enter the personal Groq key **only into the local hidden terminal prompt**. A separate random gateway client key is generated in memory and is not printed. The supplied Groq key must belong to the attested account.

```zsh
cd /path/to/zero-cost-llm-gateway   # your local clone
set -a
source .env.owner-local
set +a
read -rs 'GROQ_API_KEY?Groq key (hidden, local only): '
print
export GROQ_API_KEY
ZEROCOST_GATEWAY_API_KEY="$(.venv-local/bin/python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export ZEROCOST_GATEWAY_API_KEY
export ZEROCOST_EXECUTION_MODE=live ZEROCOST_LIVE_INFERENCE_ENABLED=true
```

Do not use these instructions with a proxy, shared host, paid account, a changed model or a stale attestation. Environment variables remain visible to sufficiently privileged processes and may be exposed by debugging tools; the host and same-user processes must be trusted.

## Gateway startup command

In the same shell:

```zsh
.venv-local/bin/python -m zerocost_gateway.local_server &
GATEWAY_PID=$!
sleep 1
kill -0 "$GATEWAY_PID" && curl --noproxy '*' -fsS http://127.0.0.1:8000/health
```

Proceed only if the launcher reports that it is listening on `127.0.0.1:8000`, the process is still running, and the health check succeeds. Stop if that port is already in use. The normal `uvicorn zerocost_gateway.main:app` and Docker entry points intentionally cannot use the owner-attested path.

## Live smoke test command

Only the owner may invoke the following, in the same shell after the checks above. It sends one short non-sensitive prompt with `max_tokens=16`; the client does not use proxies or redirects, and the provider adapter rejects retries and fallback.

```zsh
kill -0 "$GATEWAY_PID" && ZEROCOST_SMOKE_CONFIRM=I_HAVE_VERIFIED_FREE_BILLING .venv-local/bin/python examples/smoke_groq.py
```

Afterward stop the process, clear both secrets from the shell and disable live settings:

```zsh
kill "$GATEWAY_PID"
wait "$GATEWAY_PID" 2>/dev/null
unset GROQ_API_KEY ZEROCOST_GATEWAY_API_KEY GATEWAY_PID
export ZEROCOST_EXECUTION_MODE=mock ZEROCOST_LIVE_INFERENCE_ENABLED=false
exit
```

The smoke test was **NOT RUN** by the assistant. A successful response, billing outcome, or account-side configuration has not been independently verified.

## Remaining risks and limitations

There is no full security certification, no provider-side account check, no persistent quota accounting, no automatic live disable on a later plan change, and no comprehensive native dependency or builder-stage audit. The attestation expires after 24 hours; stop and reverify on any configuration or policy change. The local path assumes no reverse proxy and a trusted single-user host. CI did not run live inference, hosted CI has not been checked, and M01 has not been marked VALIDATED.

## Owner-confirmed live verification (reported 2026-12-01)

The project owner reports that the localhost Groq smoke test returned HTTP 200 and later appeared in the Groq usage dashboard after reporting delay. This is owner-provided evidence, not an independently observed test. Response content, latency and token usage were not supplied. The report remains a review record; formal M01 validation has not been inferred.
