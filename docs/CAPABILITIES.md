# Provider capability matrix (v0.1.0)

This matrix records what has actually been demonstrated. It is not a promise of provider behaviour.

## Status categories

| Status | Meaning |
| --- | --- |
| **LIVE (owner-reported)** | The repository owner ran it against the real provider on 2026-12-04 and reported a pass (M06.2). The evidence is the owner's report in [M06_VALIDATION_REPORT.md §27.10](milestones/M06_VALIDATION_REPORT.md); it was not independently observed. |
| **OFFLINE** | Verified only by the automated suite, with mock transports, fake providers and synthetic data. |
| **DEFERRED** | Known not to work reliably, or failed live. Disabled in the example configuration and not advertised. |
| **UNSUPPORTED** | Refused by design. |
| **NOT VERIFIED** | No evidence either way. |

Each provider was exercised with one free-tier model and one account. Results can change when a provider changes its API, models, limits or pricing. Before any live use, check current eligibility, pricing and limits for your own account ([LIVE_VALIDATION.md](LIVE_VALIDATION.md)).

## Providers

| Provider and tested model | Capability | Status |
| --- | --- | --- |
| Groq, `openai/gpt-oss-20b` (LiteLLM adapter) | Text completion | LIVE (owner-reported) |
| | Two-turn non-streaming tool agent | LIVE (owner-reported) |
| | Text streaming | LIVE (owner-reported) |
| | Streamed tool-call reconstruction | LIVE (owner-reported) |
| | Complete streaming agent loop | NOT VERIFIED live; OFFLINE only |
| Gemini, `gemini-3.5-flash-lite` (native httpx adapter) | Text completion | LIVE (owner-reported) |
| | Native non-streaming tool continuation (`gemini_signature_policy`) | LIVE (owner-reported) |
| | Text streaming | DEFERRED: usage arrived before the finish event; disabled |
| | Tool-call streaming | UNSUPPORTED |
| OpenRouter, Flint free model (httpx adapter) | Text completion | LIVE (owner-reported) |
| | Tool calling | DEFERRED: failed live; disabled |
| | Streaming | DEFERRED: reasoning delta fields; disabled |
| OpenRouter, Nemotron | Any | Not a release target (tool calling failed live with `invalid_tool_call`) |
| Any other provider or model | Any | NOT VERIFIED |
| All three | Structured output (`json_object`, bounded `json_schema`) | OFFLINE only; NOT VERIFIED live. It must be asserted per model and is never streamed or combined with tools |

## Capability requirements

- A capability is used only when the model asserts it in **both** `upstream_capabilities` and `gateway_capabilities`. Anything not asserted is refused before dispatch, and nothing is silently downgraded.
- Gemini tool continuation also requires `gemini_signature_policy`. It works only in non-streaming mode and keeps the signed parts in process memory, so a gateway restart loses pending continuations. Native Gemini targets are never cached.
- The example configuration ships with every provider disabled. Enabling one needs a credential, free-tier and billing evidence with an expiry, and verified quota scopes ([M02_CONFIGURATION.md](M02_CONFIGURATION.md), [M05_SECURITY.md](M05_SECURITY.md)).

## Gateway features

| Feature | Status |
| --- | --- |
| Virtual model: text selection | LIVE (owner-reported) |
| Virtual model: agent selection with physical-alias pinning (Groq) | LIVE (owner-reported) |
| Local quota exhaustion moving to another authorized target before dispatch | LIVE (owner-reported) |
| Direct request denied before dispatch when the local quota is exhausted | LIVE (owner-reported) |
| Fallback after an upstream HTTP 429 | OFFLINE only |
| Virtual Gemini selection followed by native continuation | NOT VERIFIED live |
| MOCK mode (default) | OFFLINE: deterministic and synthetic, no network |
| RECORD against a real provider | NOT VERIFIED live; OFFLINE synthetic harness only |
| REPLAY | OFFLINE |
| Exact cache (LIVE, opt-in) | NOT VERIFIED live; OFFLINE synthetic harness only |
| Bounded responses (identity encoding, 1 MiB cap) | OFFLINE. How real providers react to `Accept-Encoding: identity` is NOT VERIFIED |
| Metrics, audit history, doctor, quota recovery | OFFLINE, plus the synthetic Docker validation |

## Accounting caveats

- The live campaign did **not** meet its original "no `UNKNOWN`" criterion. Ten `UNKNOWN` reservations stayed conservatively charged. The owner accepted the narrower scope above.
- Local counters are not provider truth. Free-tier status, billing protection and quota scopes are owner-attested; the gateway cannot verify them with the provider.
- Zero cost is a goal enforced by local, fail-closed checks. It is not a guarantee: see [SECURITY.md](SECURITY.md).
