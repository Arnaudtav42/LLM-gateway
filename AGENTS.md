# Permanent project instructions

## Goal and scope
Build a self-hosted, strictly free-only gateway for authorized remote inference; it does not host models. Work on the current milestone only. Do not implement future milestone functionality prematurely or claim target designs are implemented. The owner alone validates a milestone.

## Working method
Inspect existing code, tests, docs, Git status and applicable instructions before changes. Preserve previously validated behavior and unrelated user changes. Do not commit or push without explicit authorization. Keep changes focused, small, explicit and reviewable. Report files changed, decisions, commands and actual results, limitations, and acceptance statuses; never fabricate verification.

## Architecture and conventions
Use a modular monolith, async I/O for future external operations, typed Python 3.12, dependency injection where useful, and simple designs. Domain logic must not depend on FastAPI or provider SDKs. Separate API, orchestration, domain, providers, credentials, quotas, routing, security, execution, persistence and observability. No distributed architecture or LangChain gateway dependency.

## Security invariants
Never commit keys or unnecessary real account identifiers, use unauthorized credentials, log keys, automatically enable paid fallback, bypass rate limits, infer free eligibility from names, or use former employer credentials/resources. Keep provider secrets server-side by reference, require explicit provider authorization, fail closed for unknown billing and pricing, disable sensitive payload logging and live inference by default, and never perform live inference in automated CI. Provider-side billing controls and verified eligibility are necessary; local estimates cannot guarantee zero charges.

## Tests and milestones
Add meaningful tests appropriate to changes, including failures and security boundaries. Run relevant lint, format and test commands offline from providers. Keep live smoke tests explicit and opt-in, never in CI. Update milestone documentation and report actual acceptance results as PASS, FAIL, or NOT VERIFIED; use READY_FOR_REVIEW only when implementation and local checks are satisfactory. Do not mark any milestone VALIDATED without owner approval. Do not begin the next milestone until validated.
