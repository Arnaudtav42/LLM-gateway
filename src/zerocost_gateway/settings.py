"""Typed configuration; all live settings are disabled or empty by default."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints
from pydantic_settings import BaseSettings, SettingsConfigDict

ReplayAlias = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,128}$")]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ZEROCOST_", extra="forbid", env_ignore_empty=True)

    execution_mode: Literal["mock", "replay", "record", "live"] = "mock"
    live_inference_enabled: bool = False
    paid_fallback_enabled: bool = False
    gateway_api_key: SecretStr | None = None
    public_model: str = Field(default="", pattern=r"^$|^[A-Za-z0-9._-]{1,128}$")
    provider_id: str = ""
    provider_model: str = ""
    account_id: str = ""
    project_id: str | None = None
    credential_id: str = ""
    credential_env: str = ""
    quota_scope_ids: tuple[str, ...] = ()
    target_authorized: bool = False
    model_approved: bool = False
    legacy_pricing_verified: bool = False
    account_eligibility: Literal["unknown", "verified"] = "unknown"
    billing_policy: Literal["unknown", "free_only"] = "unknown"
    billing_protection: Literal["unknown", "verified"] = "unknown"
    verification_source: Literal["legacy", "owner_attested", "provider_verified"] = "legacy"
    owner_account_plan: Literal["unknown", "free", "paid"] = "unknown"
    owner_payment_method: Literal["unknown", "none", "registered"] = "unknown"
    owner_no_charge_confirmed: bool = False
    owner_local_development_authorized: bool = False
    owner_attested_account_id: str = ""
    owner_attested_project_id: str | None = None
    owner_attested_credential_id: str = ""
    owner_attested_provider_model: str = ""
    legacy_verified_account_id: str = ""
    legacy_verified_project_id: str | None = None
    legacy_verified_credential_id: str = ""
    legacy_verified_provider_model: str = ""
    owner_evidence_reference: str = ""
    verification_reference: str = ""
    verified_at: datetime | None = None
    verification_expires_at: datetime | None = None
    max_output_tokens: int = Field(default=256, ge=1, le=4096)
    legacy_context_window: int | None = Field(default=None, ge=1, le=100_000_000)
    max_request_bytes: int = Field(default=65536, ge=1024, le=1048576)
    max_tools: int = Field(default=16, ge=1, le=16)
    max_tool_definition_bytes: int = Field(default=16384, ge=1, le=16384)
    max_schema_bytes: int = Field(default=16384, ge=1, le=16384)
    max_schema_depth: int = Field(default=16, ge=1, le=16)
    max_tool_calls: int = Field(default=16, ge=1, le=16)
    max_tool_arguments_bytes: int = Field(default=16384, ge=1, le=16384)
    max_tool_result_bytes: int = Field(default=65536, ge=1, le=65536)
    provider_timeout_seconds: float = Field(default=30.0, gt=0, le=120, allow_inf_nan=False)
    # H02: operator-only bounds of the process-local Gemini continuation store. A longer
    # lifetime keeps native model parts (which may contain sensitive context) in memory
    # longer. The per-entry limit stays 64 KiB; 256 entries hold at most 16 MiB of payload.
    gemini_continuation_ttl_seconds: int = Field(default=600, ge=60, le=1800)
    gemini_continuation_max_entries: int = Field(default=128, ge=1, le=256)
    registry_file: str | None = None
    quota_policy_file: str | None = None
    quota_database: str = "data/quotas.sqlite3"
    quota_scopes_verified: bool = False
    quota_estimation_margin_percent: int = Field(default=25, ge=0, le=500)
    # M07.2 protected storage foundation: disabled by default; no key, no database.
    storage_enabled: bool = False
    storage_database: str | None = None
    storage_key: SecretStr | None = None
    storage_cache_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    storage_recording_retention_seconds: int = Field(default=604800, ge=3600, le=2592000)
    storage_max_entry_bytes: int = Field(default=262144, ge=1024, le=1048576)
    storage_budget_bytes: int = Field(default=104857600, ge=1048576, le=1073741824)
    # M07.3 RECORD: explicit operator consent to persist eligible completion text. It is
    # never granted by a request. Refused outside record mode.
    recording_consent: bool = False
    # M07.3 REPLAY: explicit offline authorization of public aliases (requested and
    # response aliases), independent of live evidence. Refused outside replay mode.
    replay_aliases: tuple[ReplayAlias, ...] = Field(default=(), max_length=64)
    # M07.4 exact cache: opt-in, LIVE mode only. Both switches are required; refused in
    # every other mode and without protected storage. Never granted by a request.
    cache_enabled: bool = False
    cache_consent: bool = False
    # M08.2 durable quota audit history: disabled by default; LIVE and RECORD only. When
    # disabled nothing is created or required and the quota ledger stays at schema v4.
    audit_enabled: bool = False
    audit_database: str | None = None
    audit_retention_days: int = Field(default=30, ge=1, le=3650)
    audit_outbox_max_events: int = Field(default=10000, ge=100, le=1_000_000)
    audit_max_events: int = Field(default=1_000_000, ge=1000, le=100_000_000)
    audit_drain_interval_seconds: int = Field(default=30, ge=1, le=3600)
