"""Gateway-controlled Groq reasoning suppression for GPT-OSS models.

Groq returns GPT-OSS reasoning in ``message.reasoning`` (and in streamed deltas) by
default. The gateway never forwards reasoning text and refuses opaque metadata next to
tool calls, so for these exact upstream models it asks Groq not to return reasoning
(``include_reasoning: false``; https://console.groq.com/docs/reasoning). This is fixed by
the gateway per model: clients cannot set it, and no other provider or model receives it.
Reasoning tokens are still generated and billed; usage is taken from the provider.
"""

from types import MappingProxyType

# Upstream Groq model IDs (without the ``groq/`` routing prefix) documented to accept
# ``include_reasoning``. Exact matches only.
GROQ_REASONING_SUPPRESSED_MODELS = frozenset({"openai/gpt-oss-20b", "openai/gpt-oss-120b"})

_SUPPRESS = MappingProxyType({"include_reasoning": False})
_NONE = MappingProxyType({})


def groq_reasoning_controls(provider_id: str, upstream_model: str) -> MappingProxyType:
    """Return the exact extra upstream fields for this provider and model (possibly none)."""
    if provider_id == "groq" and upstream_model in GROQ_REASONING_SUPPRESSED_MODELS:
        return _SUPPRESS
    return _NONE
