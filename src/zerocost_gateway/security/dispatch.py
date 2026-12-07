"""Request- and target-specific checks shared by every live dispatch."""

import hashlib
import json

from zerocost_gateway.domain.contracts import NamedToolChoice, validate_schema
from zerocost_gateway.domain.errors import UnsupportedCapabilityError, ZeroCostPolicyError
from zerocost_gateway.providers.http_adapter import HTTPProvider
from zerocost_gateway.providers.litellm_adapter import LiteLLMProvider
from zerocost_gateway.providers.streaming import StreamingProvider
from zerocost_gateway.quotas.models import DispatchBinding


def request_fingerprint(request):
    """Transient integrity check only; payload and digest are never persisted or logged."""
    data = request.model_dump_json().encode()
    return hashlib.sha256(
        data + request._native_context_digest + str(request._native_input_bytes).encode()
    ).digest()


def binding_for(settings, registry, target, scopes, logical_request_id, attempt_id):
    if registry is None:
        target_id = f"legacy:{target.model_id}"
        details = (
            "legacy",
            target.provider_id,
            target.model_id,
            target.account_id,
            target.project_id,
            target.credential_id,
            target.secret_reference,
            settings.provider_model,
        )
    else:
        model = registry.get_model(target.model_id)
        credential = registry.get_credential(target.credential_id)
        target_id = target.id
        details = (
            "registry",
            target.id,
            target.provider_id,
            target.model_id,
            target.account_id,
            target.project_id,
            target.credential_id,
            credential.secret_reference,
            model.external_model_id,
            target.openrouter_provider,
        )
    # This digest binds configuration identifiers only; it is not an authorization token
    # and never contains a prompt, response, API key, or authorization header.
    fingerprint = hashlib.sha256(json.dumps(details, separators=(",", ":")).encode()).hexdigest()
    return DispatchBinding(
        logical_request_id, attempt_id, target_id, fingerprint, tuple(sorted(scopes))
    )


def enforce_request_limits(settings, request):
    """Mode-independent request bounds, shared by live dispatch and the offline mock."""
    try:
        for tool in request.tools or []:
            validate_schema(
                tool.function.parameters, settings.max_schema_bytes, settings.max_schema_depth
            )
        if request.response_format and request.response_format.json_schema:
            validate_schema(
                request.response_format.json_schema.schema_definition,
                settings.max_schema_bytes,
                settings.max_schema_depth,
            )
    except (ValueError, TypeError, RecursionError):
        raise UnsupportedCapabilityError() from None
    if request.uses_tools() and (
        len(request.tools or []) > settings.max_tools
        or any(
            len(t.model_dump_json().encode()) > settings.max_tool_definition_bytes
            for t in request.tools or []
        )
        or any(
            len(m.tool_calls or []) > settings.max_tool_calls
            or (m.role == "tool" and len(m.content.encode()) > settings.max_tool_result_bytes)
            or any(
                len(c.function.arguments.encode()) > settings.max_tool_arguments_bytes
                for c in m.tool_calls or []
            )
            for m in request.messages
        )
    ):
        raise UnsupportedCapabilityError()


def enforce_capabilities(settings, registry, target, request, estimator):
    enforce_request_limits(settings, request)
    supplied = set(request.model_fields_set) & {"temperature", "top_p", "stop", "max_tokens"}
    supplied.add("max_tokens")
    if registry is None:
        supported = {"temperature", "top_p", "stop", "max_tokens"}
        context = settings.legacy_context_window
    else:
        model = registry.get_model(target.model_id)
        supported = set(model.supported_parameters)
        context = model.context_window
    if target.provider_id == "gemini" and any(m.name is not None for m in request.messages):
        # H02: Gemini (native or OpenAI-compatible) has no participant name: refused,
        # never dropped silently.
        raise UnsupportedCapabilityError()
    if request.uses_tools():
        if target.provider_id != "gemini" and any(
            call.id.startswith("gmc_")
            for message in request.messages
            for call in message.tool_calls or []
        ):
            raise UnsupportedCapabilityError()
        if (
            registry is None
            or target.provider_id not in {"groq", "gemini", "openrouter"}
            or model.upstream_capabilities.tool_calling is not True
            or model.gateway_capabilities.tool_calling is not True
        ):
            raise UnsupportedCapabilityError()
        capabilities = (model.upstream_capabilities, model.gateway_capabilities)
        history = any(m.tool_calls or m.role == "tool" for m in request.messages)
        multiple = any(len(m.tool_calls or []) > 1 for m in request.messages)
        # Tool histories require the explicitly configured native signature policy.
        if target.provider_id == "gemini" and (
            (history and model.gemini_signature_policy is None)
            or request.stream
            or request.tool_choice == "required"
            or isinstance(request.tool_choice, NamedToolChoice)
        ):
            raise UnsupportedCapabilityError()
        if request.parallel_tool_calls is not None and target.provider_id != "gemini":
            # Forwarded verbatim: the operator must list it as supported by the endpoint.
            # Gemini has no such field: ``False`` is enforced by the gateway only.
            supplied.add("parallel_tool_calls")
        requirements = (
            (history, "tool_history"),
            (multiple or request.parallel_tool_calls is True, "multiple_tool_calls"),
            (request.tool_choice == "required", "required_tool_selection"),
            (isinstance(request.tool_choice, NamedToolChoice), "named_tool_selection"),
        )
        if any(
            needed and not all(getattr(c, name) is True for c in capabilities)
            for needed, name in requirements
        ):
            raise UnsupportedCapabilityError()
    if request.response_format and request.response_format.type in {"json_object", "json_schema"}:
        feature = (
            "json_output" if request.response_format.type == "json_object" else "json_schema_output"
        )
        if (
            registry is None
            or target.provider_id not in {"groq", "openrouter"}
            or getattr(model.upstream_capabilities, feature) is not True
            or getattr(model.gateway_capabilities, feature) is not True
            or (
                # H02: a JSON answer after a completed tool history (no tools declared:
                # enforced by the contract) needs an explicit assertion for this target.
                request.uses_tools()
                and not all(
                    c.json_after_tool_history is True
                    for c in (model.upstream_capabilities, model.gateway_capabilities)
                )
            )
        ):
            raise UnsupportedCapabilityError()
    if request.stream:
        if (
            registry is None
            or target.provider_id not in {"groq", "gemini", "openrouter"}
            or model.upstream_capabilities.streaming is not True
            or model.gateway_capabilities.streaming is not True
            or (
                request.uses_tools()
                and (
                    model.upstream_capabilities.tool_call_streaming is not True
                    or model.gateway_capabilities.tool_call_streaming is not True
                )
            )
            or request.response_format is not None
            or (
                request.stream_options
                and request.stream_options.include_usage
                and (
                    model.upstream_capabilities.stream_usage is not True
                    or model.gateway_capabilities.stream_usage is not True
                )
            )
        ):
            raise UnsupportedCapabilityError()
    if context is None or not supplied <= supported:
        raise UnsupportedCapabilityError()
    try:
        estimated = estimator.estimate_input(request)
    except (ValueError, TypeError, NotImplementedError):
        raise UnsupportedCapabilityError() from None
    if type(estimated) is not int or estimated < 1 or estimated + request.max_tokens > context:
        raise UnsupportedCapabilityError()


def enforce_adapter(settings, registry, target, provider, *, allow_injected):
    """Known adapters must match the configured provider and exact model/upstream."""
    if registry is None:
        model_id = settings.provider_model
        provider_id = target.provider_id
        upstream = None
        reasoning_exclude = False
    else:
        model = registry.get_model(target.model_id)
        model_id = model.external_model_id
        provider_id = target.provider_id
        upstream = target.openrouter_provider
        reasoning_exclude = model.openrouter_reasoning == "exclude"
    if isinstance(provider, StreamingProvider):
        valid = (
            request_provider_matches(provider, provider_id, model_id, upstream)
            and provider.reasoning_exclude is reasoning_exclude
        )
    elif isinstance(provider, LiteLLMProvider):
        valid = provider_id == "groq" and provider.provider_model == model_id
    elif isinstance(provider, HTTPProvider):
        valid = (
            provider.provider_id == provider_id
            and provider.model == model_id
            and (provider_id != "openrouter" or provider.upstream == upstream)
            # The configured reasoning policy is part of the authorized outbound request.
            and provider.reasoning_exclude is reasoning_exclude
        )
    else:
        # Only application-supplied dependency injection can reach this branch; clients cannot.
        valid = allow_injected and provider is not None
    if not valid:
        raise ZeroCostPolicyError("outbound_destination_denied")


def request_provider_matches(provider, provider_id, model_id, upstream):
    return (
        provider.provider_id == provider_id
        and provider.model == model_id
        and (provider_id != "openrouter" or provider.upstream == upstream)
    )
