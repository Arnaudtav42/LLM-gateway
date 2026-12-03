"""Typed quota policies; values are explicit local operator configuration."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator


@dataclass(frozen=True)
class DispatchBinding:
    """Non-secret identity of one logical request, attempt, target and scopes."""

    logical_request_id: str
    attempt_id: str
    target_id: str
    target_fingerprint: str
    scope_ids: tuple[str, ...]


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    type: Literal["fixed", "rolling", "calendar_day", "concurrent"]
    duration_seconds: int | None = Field(default=None, strict=True, ge=1, le=31_536_000)
    anchor: datetime | None = None
    timezone: str | None = None

    @model_validator(mode="after")
    def validate_window(self):
        if self.type in {"fixed", "rolling"}:
            if self.duration_seconds is None or self.timezone is not None:
                raise ValueError("duration required for fixed or rolling windows")
            if self.type == "fixed" and (self.anchor is None or self.anchor.utcoffset() is None):
                raise ValueError("fixed windows require an aware anchor")
            if self.type == "rolling" and self.anchor is not None:
                raise ValueError("rolling window does not take an anchor")
        elif self.type == "calendar_day":
            if not self.timezone or self.duration_seconds is not None or self.anchor is not None:
                raise ValueError("calendar day requires a timezone")
            try:
                ZoneInfo(self.timezone)
            except ZoneInfoNotFoundError:
                raise ValueError("unknown timezone") from None
        elif (
            self.duration_seconds is not None
            or self.anchor is not None
            or self.timezone is not None
        ):
            raise ValueError("concurrent window has no reset")
        return self


class QuotaLimit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    scope_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
    metric: Literal["REQUESTS", "TOKENS", "INPUT_TOKENS", "OUTPUT_TOKENS", "CONCURRENT_REQUESTS"]
    capacity: int = Field(strict=True, gt=0, le=1_000_000_000)
    window: Window
    accounting_basis: Literal["actual", "estimated", "reserved_maximum", "provider_admission"]
    source: Literal["local", "operator", "provider_verified"]
    source_reference: str | None = Field(default=None, min_length=12, max_length=512, repr=False)
    verified_at: datetime | None = None
    expires_at: datetime | None = None
    enabled: StrictBool = False
    allow_estimates: StrictBool = False

    @model_validator(mode="after")
    def validate_policy(self):
        if (self.metric == "CONCURRENT_REQUESTS") != (self.window.type == "concurrent"):
            raise ValueError("concurrent metric requires concurrent window")
        if self.source != "local" and (self.verified_at is None or self.expires_at is None):
            raise ValueError("external quota evidence requires dates")
        if self.source != "local" and not self.source_reference:
            raise ValueError("external quota evidence requires a reference")
        if (self.verified_at is None) != (self.expires_at is None):
            raise ValueError("quota evidence dates must be paired")
        if self.verified_at is not None and (
            self.verified_at.utcoffset() is None
            or self.expires_at.utcoffset() is None
            or self.expires_at <= self.verified_at
        ):
            raise ValueError("invalid quota evidence dates")
        return self
