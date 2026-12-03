"""UTC accounting boundaries, including civil days in their configured timezone."""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from zerocost_gateway.quotas.models import Window


def bounds(window: Window, now: datetime) -> tuple[datetime | None, datetime | None]:
    now = now.astimezone(timezone.utc)
    if window.type == "concurrent":
        return None, None
    if window.type == "rolling":
        return now - timedelta(seconds=window.duration_seconds), None
    if window.type == "fixed":
        anchor = window.anchor.astimezone(timezone.utc)
        duration = timedelta(seconds=window.duration_seconds)
        start = anchor + ((now - anchor) // duration) * duration
        return start, start + duration
    zone = ZoneInfo(window.timezone)
    day = now.astimezone(zone).date()
    start = datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(timezone.utc)
    return start, end
