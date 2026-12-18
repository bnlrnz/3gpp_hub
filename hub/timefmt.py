"""Deterministic timestamp formatting helpers."""

from __future__ import annotations

from datetime import datetime, timezone


def parse_timestamp(value: object) -> datetime | None:
    """Parse an ISO timestamp (or datetime) into an aware datetime.

    Naive values are assumed to be UTC because stored hub timestamps are UTC.
    Returns ``None`` when the value cannot be parsed.
    """
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


def format_timestamp(value: object, seconds: bool = False) -> str:
    """Format *value* as local 24-hour time ``YYYY-MM-DD HH:MM``.

    Unparseable values are returned unchanged as a string; empty values become
    an em dash so templates can use the filter directly.
    """
    if value is None or value == "":
        return "—"
    stamp = parse_timestamp(value)
    if stamp is None:
        return str(value)
    local = stamp.astimezone()
    if seconds:
        return local.strftime("%Y-%m-%d %H:%M:%S")
    return local.strftime("%Y-%m-%d %H:%M")


def format_age(seconds: object) -> str:
    """Compact age string used by health/job views."""
    if seconds is None:
        return "—"
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        return "—"
    if value < 60:
        return f"{int(value)} s"
    if value < 3600:
        return f"{int(value // 60)} m"
    if value < 86400:
        return f"{value / 3600:.1f} h"
    return f"{value / 86400:.1f} d"
