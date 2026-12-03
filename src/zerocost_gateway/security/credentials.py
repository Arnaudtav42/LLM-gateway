"""Resolve environment-backed credential references without exposing their values."""

import os
import re
from collections.abc import Mapping

from zerocost_gateway.domain.errors import ZeroCostPolicyError


def resolve_secret(reference: str, environ: Mapping[str, str] | None = None) -> str:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,127}", reference):
        raise ZeroCostPolicyError("credential_unavailable")
    value = (os.environ if environ is None else environ).get(reference, "").strip()
    lowered = value.lower()
    if (
        not value
        or lowered in {"placeholder", "changeme", "your-api-key", "example", "test"}
        or "<" in value
        or ">" in value
        or lowered.startswith(("your_", "your-", "replace", "placeholder"))
    ):
        raise ZeroCostPolicyError("credential_unavailable")
    return value
