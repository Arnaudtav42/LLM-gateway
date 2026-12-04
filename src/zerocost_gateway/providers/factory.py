"""Composition of provider adapters; no provider decisions in the API layer."""

from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider


def create_provider(target, model, timeout):
    builders = {
        "groq": lambda: LiteLLMProvider(model.external_model_id, timeout),
        "gemini": lambda: HTTPProvider("gemini", model.external_model_id, timeout),
        "openrouter": lambda: HTTPProvider(
            "openrouter",
            model.external_model_id,
            timeout,
            target.openrouter_provider,
            reasoning_exclude=model.openrouter_reasoning == "exclude",
        ),
    }
    return builders[target.provider_id]()
