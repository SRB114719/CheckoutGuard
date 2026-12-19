from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.clock import FixedClock, SystemClock

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


def test_fixed_clock_returns_start_time():
    start = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
    assert FixedClock(start).now() == start


def test_fixed_clock_only_moves_when_advanced():
    clock = FixedClock(datetime(2026, 1, 1, 12, 0, tzinfo=UTC))

    assert clock.now() == clock.now()
    clock.advance(timedelta(minutes=45))

    assert clock.now() == datetime(2026, 1, 1, 12, 45, tzinfo=UTC)


def test_fixed_clock_normalises_to_utc():
    ist = timezone(timedelta(hours=5, minutes=30))
    clock = FixedClock(datetime(2026, 1, 1, 17, 30, tzinfo=ist))

    assert clock.now().utcoffset() == timedelta(0)
    assert clock.now() == datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def test_fixed_clock_rejects_naive_datetime():
    with pytest.raises(ValueError):
        FixedClock(datetime(2026, 1, 1, 12, 0))


def test_system_clock_returns_aware_utc_time():
    now = SystemClock().now()

    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)
