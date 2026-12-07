"""Immutable configuration and referential integrity for explicit execution targets."""

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError, model_validator

from zerocost_gateway.domain.contracts import is_reserved_mock_alias
from zerocost_gateway.domain.errors import ModelNotFoundError
from zerocost_gateway.quotas.models import QuotaLimit

IDENTIFIER = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$"


class ConfigError(ValueError):
    """A sanitized configuration error, safe for startup output."""


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Provider(Frozen):
    id: Literal["groq", "gemini", "openrouter"]
    display_name: str = Field(min_length=1, max_length=128)
    adapter_type: Literal["litellm", "httpx"]
    enabled: StrictBool = False
    supported_authentication_type: Literal["api_key"] = "api_key"
    documentation_references: tuple[str, ...] = ()


class Account(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    provider_id: str = Field(pattern=IDENTIFIER)
    enabled: StrictBool = False
    billing_policy: Literal["unknown", "free_only", "paid"] = "unknown"
    authorization_status: Literal["unknown", "authorized", "denied"] = "unknown"
    verification_references: tuple[str, ...] = ()


class Project(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    account_id: str = Field(pattern=IDENTIFIER)
    enabled: StrictBool = False
    external_reference: str | None = None


class Credential(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    account_id: str = Field(pattern=IDENTIFIER)
    project_id: str | None = None
    secret_reference: str = Field(pattern=r"^[A-Z][A-Z0-9_]{2,127}$", repr=False, exclude=True)
    enabled: StrictBool = False


class Capabilities(Frozen):
    text_generation: StrictBool | None = None
    tool_calling: StrictBool | None = None
    named_tool_selection: StrictBool | None = None
    required_tool_selection: StrictBool | None = None
    multiple_tool_calls: StrictBool | None = None
    tool_history: StrictBool | None = None
    tool_call_streaming: StrictBool | None = None
    stream_usage: StrictBool | None = None
    json_output: StrictBool | None = None
    json_schema_output: StrictBool | None = None
    # H02: a JSON (json_object/json_schema) final answer in a request that carries a
    # completed tool history but declares no tools. Groq and OpenRouter only.
    json_after_tool_history: StrictBool | None = None
    structured_output: StrictBool | None = None
    streaming: StrictBool | None = None
    vision: StrictBool | None = None
    reasoning: StrictBool | None = None


class Model(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    provider_id: str = Field(pattern=IDENTIFIER)
    external_model_id: str = Field(min_length=1, max_length=160)
    display_name: str = Field(min_length=1, max_length=128)
    enabled: StrictBool = False
    context_window: int | None = Field(default=None, gt=0)
    maximum_output_tokens: int | None = Field(default=None, gt=0)
    gemini_signature_policy: Literal["required", "optional"] | None = None
    # OpenRouter only: "exclude" sends the documented `reasoning: {exclude: true}` so the
    # model still reasons (billed, counts toward max_tokens) but returns no reasoning. Set
    # only after verifying that the pinned endpoint lists `reasoning` in supported_parameters.
    openrouter_reasoning: Literal["exclude"] | None = None
    upstream_capabilities: Capabilities = Capabilities()
    gateway_capabilities: Capabilities = Capabilities(text_generation=True)
    prompt_price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    completion_price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    request_price: Decimal | None = Field(default=None, ge=0, allow_inf_nan=False)
    pricing_verified_at: datetime | None = None
    source_references: tuple[str, ...] = ()
    supported_parameters: tuple[
        Literal["temperature", "top_p", "stop", "max_tokens", "parallel_tool_calls"], ...
    ] = ("max_tokens",)

    @model_validator(mode="after")
    def gateway_features(self):
        if self.gemini_signature_policy is not None and self.provider_id != "gemini":
            raise ValueError("Gemini signature policy requires a Gemini model")
        if self.openrouter_reasoning is not None and self.provider_id != "openrouter":
            raise ValueError("OpenRouter reasoning policy requires an OpenRouter model")
        if len(set(self.supported_parameters)) != len(self.supported_parameters):
            raise ValueError("duplicate supported parameter")
        # H02: Gemini generateContent has no parallel-call control and no JSON output in
        # this gateway; these assertions cannot be honoured there.
        if self.provider_id not in {"groq", "openrouter"} and (
            "parallel_tool_calls" in self.supported_parameters
            or self.gateway_capabilities.json_after_tool_history
        ):
            raise ValueError("unsupported gateway capability")
        if any(
            (
                self.gateway_capabilities.structured_output,
                self.gateway_capabilities.vision,
                self.gateway_capabilities.reasoning,
            )
        ):
            raise ValueError("unsupported gateway capability")
        return self


class QuotaScope(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    provider_id: str = Field(pattern=IDENTIFIER)
    scope_type: Literal[
        "provider",
        "organization",
        "account",
        "project",
        "credential",
        "model",
        "shared_model_group",
    ]
    entity_ids: tuple[str, ...] = ()
    policy_metadata: str | None = None


class Evidence(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    provider_id: str = Field(pattern=IDENTIFIER)
    account_id: str = Field(pattern=IDENTIFIER)
    project_id: str | None = None
    credential_id: str = Field(pattern=IDENTIFIER)
    model_id: str = Field(pattern=IDENTIFIER)
    source: Literal["owner_attested", "provider_verified"]
    free_tier_verified: StrictBool = False
    billing_protection_verified: StrictBool = False
    no_charge_confirmed: StrictBool = False
    account_plan: Literal["unknown", "free", "paid"] = "unknown"
    payment_method: Literal["unknown", "none", "registered"] = "unknown"
    local_development_authorized: StrictBool = False
    byok_disabled: StrictBool = False
    upstream_provider: str | None = None
    evidence_reference: str = Field(min_length=12, max_length=256, repr=False)
    documentation_reference: str
    verified_at: datetime
    expires_at: datetime


class Target(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    provider_id: str = Field(pattern=IDENTIFIER)
    model_id: str = Field(pattern=IDENTIFIER)
    account_id: str = Field(pattern=IDENTIFIER)
    project_id: str | None = None
    credential_id: str = Field(pattern=IDENTIFIER)
    quota_scope_ids: tuple[str, ...] = ()
    quota_scopes_verified: StrictBool = False
    priority: int = Field(default=50, ge=0, le=100, strict=True)
    quality_preference: float | None = Field(
        default=None, ge=0, le=1, allow_inf_nan=False, strict=True
    )
    enabled: StrictBool = False
    public_model_alias: str = Field(pattern=IDENTIFIER)
    verification_evidence_id: str | None = None
    openrouter_provider: str | None = Field(
        default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}/[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
    )


class Policies(Frozen):
    free_only: StrictBool = True
    live_enabled: StrictBool = False
    paid_fallback_enabled: StrictBool = False


class ScoreWeights(Frozen):
    priority: float = Field(default=0, ge=0, le=1, allow_inf_nan=False, strict=True)
    quota: float = Field(default=0, ge=0, le=1, allow_inf_nan=False, strict=True)
    latency: float = Field(default=0, ge=0, le=1, allow_inf_nan=False, strict=True)
    reliability: float = Field(default=0, ge=0, le=1, allow_inf_nan=False, strict=True)
    quality: float = Field(default=0, ge=0, le=1, allow_inf_nan=False, strict=True)

    @model_validator(mode="after")
    def nonzero(self):
        if sum(self.model_dump().values()) <= 0:
            raise ValueError("scoring weights must include a positive value")
        return self


class RoutingProfile(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    strategy: Literal["balanced", "latency", "quality", "quota_preserving"]
    max_provider_attempts: int = Field(default=2, ge=1, le=3, strict=True)
    max_candidate_evaluations: int = Field(default=16, ge=1, le=32, strict=True)
    deadline_seconds: float = Field(default=30, gt=0, le=120, allow_inf_nan=False, strict=True)
    allow_rate_limit_fallback: StrictBool = False
    independent_target_pairs: tuple[tuple[str, str], ...] = ()
    weights: ScoreWeights | None = None


class VirtualModel(Frozen):
    id: str = Field(pattern=IDENTIFIER)
    routing_profile_id: str = Field(pattern=IDENTIFIER)
    target_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    enabled: StrictBool = False


class GatewayConfig(Frozen):
    providers: tuple[Provider, ...] = ()
    accounts: tuple[Account, ...] = ()
    projects: tuple[Project, ...] = ()
    credentials: tuple[Credential, ...] = ()
    models: tuple[Model, ...] = ()
    quota_scopes: tuple[QuotaScope, ...] = ()
    quota_limits: tuple[QuotaLimit, ...] = ()
    targets: tuple[Target, ...] = ()
    routing_profiles: tuple[RoutingProfile, ...] = ()
    virtual_models: tuple[VirtualModel, ...] = ()
    verification_evidence: tuple[Evidence, ...] = ()
    policies: Policies = Policies()


class UniqueLoader(yaml.SafeLoader):
    pass


def _mapping(loader, node, deep=False):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if not isinstance(key, str) or key in result:
            raise ConfigError("Duplicate or invalid YAML mapping key")
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def load_config(path: str | Path) -> "Registry":
    try:
        raw = Path(path).read_bytes()
        if len(raw) > 262144:
            raise ConfigError("Configuration is too large")
        data = yaml.load(raw, Loader=UniqueLoader)
        config = GatewayConfig.model_validate(data)
        return Registry(config)
    except ConfigError:
        raise
    except (OSError, yaml.YAMLError, ValidationError, TypeError, ValueError):
        raise ConfigError("Invalid gateway configuration; check schema and references") from None


class Registry:
    def __init__(self, config: GatewayConfig):
        self.config = config
        indexes = {}
        for name in (
            "providers",
            "accounts",
            "projects",
            "credentials",
            "models",
            "quota_scopes",
            "quota_limits",
            "targets",
            "routing_profiles",
            "virtual_models",
            "verification_evidence",
        ):
            items = getattr(config, name)
            index = {x.id: x for x in items}
            if len(items) != len(index):
                raise ConfigError(f"Duplicate identifier in {name}")
            indexes[name] = MappingProxyType(index)
        self._indexes = MappingProxyType(indexes)
        aliases = {x.public_model_alias: x for x in config.targets}
        if len(aliases) != len(config.targets):
            raise ConfigError("Duplicate public model alias")
        self._aliases = MappingProxyType(aliases)
        if set(aliases) & {item.id for item in config.virtual_models}:
            raise ConfigError("Virtual alias collides with physical alias")
        if any(
            is_reserved_mock_alias(alias)
            for alias in (*aliases, *(item.id for item in config.virtual_models))
        ):
            # Never renamed: the configuration is refused as a whole.
            raise ConfigError("Public alias uses the reserved mock- namespace")
        self._validate()

    def _get(self, category, identifier):
        try:
            return self._indexes[category][identifier]
        except KeyError:
            raise ModelNotFoundError() from None

    def get_provider(self, identifier):
        return self._get("providers", identifier)

    def get_account(self, identifier):
        return self._get("accounts", identifier)

    def get_project(self, identifier):
        return self._get("projects", identifier)

    def get_credential(self, identifier):
        return self._get("credentials", identifier)

    def get_model(self, identifier):
        return self._get("models", identifier)

    def get_target(self, identifier):
        return self._get("targets", identifier)

    def get_evidence(self, identifier):
        return self._get("verification_evidence", identifier)

    def get_scope(self, identifier):
        return self._get("quota_scopes", identifier)

    def get_routing_profile(self, identifier):
        return self._get("routing_profiles", identifier)

    def get_virtual_model(self, identifier):
        return self._get("virtual_models", identifier)

    def resolve_public_model(self, alias):
        try:
            return self._aliases[alias]
        except KeyError:
            raise ModelNotFoundError() from None

    def list_public_models(self):
        return tuple(alias for alias, target in self._aliases.items() if target.enabled)

    def _validate(self):
        try:
            for profile in self.config.routing_profiles:
                seen_pairs = set()
                for pair in profile.independent_target_pairs:
                    if pair[0] == pair[1] or frozenset(pair) in seen_pairs:
                        raise ConfigError("Invalid independent target pair")
                    self.get_target(pair[0])
                    self.get_target(pair[1])
                    seen_pairs.add(frozenset(pair))
            for virtual in self.config.virtual_models:
                self.get_routing_profile(virtual.routing_profile_id)
                if len(set(virtual.target_ids)) != len(virtual.target_ids):
                    raise ConfigError("Duplicate virtual target")
                for target_id in virtual.target_ids:
                    self.get_target(target_id)
            for provider in self.config.providers:
                if (provider.id == "groq") != (provider.adapter_type == "litellm"):
                    raise ConfigError("Provider adapter does not match provider")
            for account in self.config.accounts:
                self.get_provider(account.provider_id)
            for project in self.config.projects:
                self.get_account(project.account_id)
            credential_owners = {}
            for credential in self.config.credentials:
                self.get_account(credential.account_id)
                owner = (credential.account_id, credential.project_id)
                previous = credential_owners.setdefault(credential.secret_reference, owner)
                if previous != owner:
                    raise ConfigError("Credential reference belongs to multiple account scopes")
                if (
                    credential.project_id
                    and self.get_project(credential.project_id).account_id != credential.account_id
                ):
                    raise ConfigError("Credential project belongs to another account")
            for model in self.config.models:
                self.get_provider(model.provider_id)
                name = model.external_model_id
                if model.provider_id == "groq" and not re.fullmatch(
                    r"groq/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._-]+)?", name
                ):
                    raise ConfigError("Invalid Groq model identifier")
                if model.provider_id == "gemini" and not re.fullmatch(
                    r"gemini-[A-Za-z0-9._-]+", name
                ):
                    raise ConfigError("Invalid Gemini model identifier")
                if model.provider_id == "openrouter" and (
                    not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+(?::free)?", name)
                    or name.split(":", 1)[0] in {"openrouter/auto", "openrouter/free"}
                ):
                    raise ConfigError("Invalid OpenRouter model identifier")
            for scope in self.config.quota_scopes:
                self.get_provider(scope.provider_id)
                if scope.scope_type == "provider" and any(
                    entity_id != scope.provider_id for entity_id in scope.entity_ids
                ):
                    raise ConfigError("Quota scope provider association mismatch")
                category = {
                    "account": "accounts",
                    "project": "projects",
                    "credential": "credentials",
                    "model": "models",
                    "shared_model_group": "models",
                }.get(scope.scope_type)
                if category and not scope.entity_ids:
                    raise ConfigError("Quota scope requires entity references")
                if category:
                    for entity_id in scope.entity_ids:
                        entity = self._get(category, entity_id)
                        provider_id = (
                            entity.provider_id
                            if category in {"accounts", "models"}
                            else self.get_account(entity.account_id).provider_id
                        )
                        if provider_id != scope.provider_id:
                            raise ConfigError("Quota scope provider mismatch")
            for limit in self.config.quota_limits:
                self.get_scope(limit.scope_id)
            for evidence in self.config.verification_evidence:
                account = self.get_account(evidence.account_id)
                credential = self.get_credential(evidence.credential_id)
                model = self.get_model(evidence.model_id)
                if (
                    account.provider_id != evidence.provider_id
                    or model.provider_id != evidence.provider_id
                    or credential.account_id != account.id
                    or credential.project_id != evidence.project_id
                    or evidence.verified_at.utcoffset() is None
                    or evidence.expires_at.utcoffset() is None
                    or evidence.expires_at <= evidence.verified_at
                ):
                    raise ConfigError("Invalid verification evidence associations or dates")
                official_hosts = {
                    "groq": {"console.groq.com"},
                    "gemini": {"ai.google.dev", "aistudio.google.com"},
                    "openrouter": {"openrouter.ai"},
                }
                try:
                    url = urlparse(evidence.documentation_reference)
                    valid_source = (
                        url.scheme == "https"
                        and url.hostname in official_hosts[evidence.provider_id]
                        and url.username is None
                        and url.password is None
                        and url.port in (None, 443)
                    )
                except (KeyError, ValueError):
                    valid_source = False
                if not valid_source:
                    raise ConfigError("Invalid verification documentation reference")
            for target in self.config.targets:
                if len(set(target.quota_scope_ids)) != len(target.quota_scope_ids):
                    raise ConfigError("Duplicate target quota scope")
                provider = self.get_provider(target.provider_id)
                model = self.get_model(target.model_id)
                account = self.get_account(target.account_id)
                credential = self.get_credential(target.credential_id)
                if (
                    model.provider_id != provider.id
                    or account.provider_id != provider.id
                    or credential.account_id != account.id
                    or credential.project_id != target.project_id
                ):
                    raise ConfigError("Target association mismatch")
                if (
                    target.project_id
                    and self.get_project(target.project_id).account_id != account.id
                ):
                    raise ConfigError("Target project account mismatch")
                for scope_id in target.quota_scope_ids:
                    scope = self.get_scope(scope_id)
                    if scope.provider_id != provider.id:
                        raise ConfigError("Target quota provider mismatch")
                    expected = {
                        "account": target.account_id,
                        "project": target.project_id,
                        "credential": target.credential_id,
                        "model": target.model_id,
                        "shared_model_group": target.model_id,
                    }.get(scope.scope_type)
                    if (
                        scope.scope_type
                        in {"account", "project", "credential", "model", "shared_model_group"}
                        and expected not in scope.entity_ids
                    ):
                        raise ConfigError("Target quota scope association mismatch")
                if target.verification_evidence_id:
                    evidence = self.get_evidence(target.verification_evidence_id)
                    if (
                        evidence.provider_id,
                        evidence.account_id,
                        evidence.project_id,
                        evidence.credential_id,
                        evidence.model_id,
                    ) != (provider.id, account.id, target.project_id, credential.id, model.id):
                        raise ConfigError("Evidence target association mismatch")
                    if (
                        target.provider_id == "openrouter"
                        and evidence.upstream_provider != target.openrouter_provider
                    ):
                        raise ConfigError("Evidence upstream association mismatch")
                if target.enabled and not target.verification_evidence_id:
                    raise ConfigError("Enabled target requires verification evidence")
                if (
                    target.provider_id == "openrouter"
                    and target.enabled
                    and not target.openrouter_provider
                ):
                    raise ConfigError("OpenRouter target requires exactly one approved upstream")
                if target.enabled and not (
                    provider.enabled
                    and account.enabled
                    and account.authorization_status == "authorized"
                    and model.enabled
                    and credential.enabled
                    and (not target.project_id or self.get_project(target.project_id).enabled)
                ):
                    raise ConfigError("Enabled target has disabled or unauthorized dependencies")
        except ModelNotFoundError:
            raise ConfigError("Unknown configuration reference") from None
