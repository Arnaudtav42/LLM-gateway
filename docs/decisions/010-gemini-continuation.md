# ADR 010: Bound Gemini native continuation

**Status:** Implemented for offline review; live behavior not verified.

## Context

Gemini `generateContent` returns ordered model content parts; function calls may carry opaque thought signatures. Google documents that signature requirements differ by model and that parallel calls must be returned together before function responses. The OpenAI client shape does not guarantee that all SDKs/frameworks preserve native metadata. Dropping, inventing or substituting a signature can break continuation or weaken validation.

## Decision

For a Gemini model explicitly configured with `gemini_signature_policy: required` or `optional`, use the official fixed `generateContent` endpoint for non-streaming requests. Store bounded original model parts in process memory, keyed by an HMAC of the configured target fingerprint, authenticated gateway principal, conversation prefix and normalized assistant message. Reconstruct the original model parts without merging them; translate tool results to ordered native `functionResponse` parts, retaining native IDs where present. Clients receive ordinary OpenAI-compatible call IDs and do not receive opaque metadata. The request fingerprint and quota estimator include the prepared native body; metadata validity is checked again at dispatch. Missing, mismatched or expired state fails closed. Tool streaming remains disabled for Gemini.

## Alternatives

1. Pass opaque metadata through the OpenAI-compatible API: smaller, but depends on every client preserving provider-specific fields and would expose untrusted sensitive metadata to clients.
2. Use Gemini's OpenAI-compatible endpoint for every turn: existing text/initial-call path works, but its documented compatibility alone does not establish lossless signature handling across both requested clients.
3. Persist a general agent session: unnecessary infrastructure and retention for this milestone. The selected bounded store is per process and is not a general session API.

## Consequences

The store retains up to 128 native assistant entries of at most 64 KiB each for at most 600 seconds, plus bounded in-flight slots. It holds no provider credentials and no raw user-message history; native parts may contain sensitive response text or reasoning metadata and must be treated as sensitive process memory. A restart, expiry or request reaching another worker loses state and prevents continuation; use a single gateway process or sticky instance. The one configured Bearer key represents one principal; people sharing that key cannot be separated. Owners must independently verify model-specific signature policy and capability before enabling it. An explicit `optional` assertion is not evidence that a signature is unnecessary. Existing configurations without the policy keep the prior text/initial-call path and deny tool continuation.

## Sources

Reviewed 2026-12-02: [Gemini native content API](https://ai.google.dev/api/generate-content), [Gemini thought signatures for generateContent](https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures), [Gemini function calling](https://ai.google.dev/gemini-api/docs/function-calling), [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai).
