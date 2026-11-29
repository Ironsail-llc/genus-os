"""A relative day is counted from the local day of the moment it was said."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone

from robothor.memory.relative_dates import relative_days


def test_one_instant_in_two_zones_counts_from_each_local_day() -> None:
    """Aware datetimes for one instant compare equal in any zone; their local
    days differ, and "yesterday" follows the local day."""
    late_utc = datetime(2026, 7, 1, 23, 30, tzinfo=UTC)
    same_instant_east = late_utc.astimezone(timezone(timedelta(hours=2)))
    assert late_utc == same_instant_east
    assert relative_days("I ran yesterday.", late_utc) == {date(2026, 6, 30)}
    assert relative_days("I ran yesterday.", same_instant_east) == {date(2026, 7, 1)}
