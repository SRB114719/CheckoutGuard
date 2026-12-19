from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import Column, Integer, MetaData, Table, insert, select
from sqlalchemy.exc import StatementError

from app.core.db import create_db_engine
from app.core.types import UTCDateTime

pytestmark = [
    pytest.mark.severity("major"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]

metadata = MetaData()
events = Table(
    "events",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("happened_at", UTCDateTime, nullable=True),
)


@pytest.fixture
def engine(tmp_path):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'types.db').as_posix()}")
    metadata.create_all(engine)
    yield engine
    engine.dispose()


def read_back(engine):
    with engine.connect() as conn:
        return conn.execute(select(events.c.happened_at)).scalar_one()


def test_round_trips_a_utc_value(engine):
    value = datetime(2026, 3, 4, 5, 6, 7, tzinfo=UTC)
    with engine.begin() as conn:
        conn.execute(insert(events).values(happened_at=value))

    result = read_back(engine)

    assert result == value
    assert result.utcoffset() == timedelta(0)


def test_converts_other_timezones_to_utc(engine):
    ist = timezone(timedelta(hours=5, minutes=30))
    with engine.begin() as conn:
        conn.execute(insert(events).values(happened_at=datetime(2026, 3, 4, 10, 30, tzinfo=ist)))

    result = read_back(engine)

    assert result == datetime(2026, 3, 4, 5, 0, tzinfo=UTC)
    assert result.hour == 5  # stored and returned as UTC, not as 10:30 local


def test_rejects_naive_datetimes(engine):
    with pytest.raises(StatementError):
        with engine.begin() as conn:
            conn.execute(insert(events).values(happened_at=datetime(2026, 3, 4, 5, 0)))


def test_allows_null(engine):
    with engine.begin() as conn:
        conn.execute(insert(events).values(happened_at=None))

    assert read_back(engine) is None
