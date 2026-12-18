import re
from datetime import datetime, timezone

from hub.timefmt import format_age, format_timestamp, parse_timestamp


def test_format_timestamp_uses_local_24h_time():
    value = "2026-12-15T10:05:00+00:00"
    expected = datetime(2026, 12, 15, 10, 5, tzinfo=timezone.utc).astimezone().strftime(
        "%Y-%m-%d %H:%M"
    )
    result = format_timestamp(value)
    assert result == expected
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", result)


def test_format_timestamp_naive_is_utc_and_fallback_safe():
    expected = datetime(2026, 12, 15, 10, 5, tzinfo=timezone.utc).astimezone().strftime(
        "%Y-%m-%d %H:%M"
    )
    assert format_timestamp("2026-12-15T10:05:00") == expected
    assert format_timestamp("2026-12-15T10:05:00Z") == expected
    assert format_timestamp("not-a-date") == "not-a-date"
    assert format_timestamp(None) == "—"
    assert format_timestamp("") == "—"


def test_format_timestamp_accepts_datetime_and_seconds():
    stamp = datetime(2026, 12, 15, 10, 5, 7, tzinfo=timezone.utc)
    result = format_timestamp(stamp, seconds=True)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:07", result)
    assert parse_timestamp("bad") is None


def test_format_age():
    assert format_age(None) == "—"
    assert format_age(42) == "42 s"
    assert format_age(120) == "2 m"
    assert format_age(7200) == "2.0 h"
    assert format_age(172800) == "2.0 d"
