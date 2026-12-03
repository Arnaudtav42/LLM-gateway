"""Conservative, bounded parsing of documented provider rate-limit feedback."""

import math
import re
import time

_DURATION = re.compile(r"(?:(\d{1,5})h)?(?:(\d{1,3})m)?(?:(\d{1,3}(?:\.\d{1,3})?)s)?\Z")


def groq_cooldown(headers):
    durations = []
    for metric in ("requests", "tokens"):
        remaining = headers.get(f"x-ratelimit-remaining-{metric}", "")
        value = headers.get(f"x-ratelimit-reset-{metric}", "")
        match = _DURATION.fullmatch(value)
        if remaining == "0" and match and any(match.groups()):
            hours, minutes, seconds = match.groups()
            total = math.ceil(int(hours or 0) * 3600 + int(minutes or 0) * 60 + float(seconds or 0))
            if 0 < total <= 86400:
                durations.append(total)
    return max(durations, default=None)


def openrouter_cooldown(headers, *, now=None):
    remaining, reset = (
        headers.get("x-ratelimit-remaining", ""),
        headers.get("x-ratelimit-reset", ""),
    )
    if remaining != "0" or not reset.isascii() or not reset.isdigit() or len(reset) > 16:
        return None
    seconds = math.ceil(int(reset) / 1000 - (time.time() if now is None else now))
    return seconds if 0 < seconds <= 86400 else None
