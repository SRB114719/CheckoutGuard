import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import create_db_engine, create_session_factory

pytestmark = [
    pytest.mark.severity("blocker"),
    pytest.mark.area("system"),
    pytest.mark.flow("foundation"),
]


@pytest.fixture
def engine(tmp_path):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'fk.db').as_posix()}")
    yield engine
    engine.dispose()


def test_sqlite_foreign_keys_are_enabled(engine):
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1


def test_foreign_key_violations_are_rejected(engine):
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE parent (id INTEGER PRIMARY KEY)"))
        conn.execute(
            text(
                "CREATE TABLE child (id INTEGER PRIMARY KEY, "
                "parent_id INTEGER NOT NULL REFERENCES parent(id))"
            )
        )

    with pytest.raises(IntegrityError):
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO child (id, parent_id) VALUES (1, 999)"))


def test_session_factory_does_not_commit_implicitly(engine):
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE item (id INTEGER PRIMARY KEY)"))

    session = create_session_factory(engine)()
    session.execute(text("INSERT INTO item (id) VALUES (1)"))
    session.close()  # closed without commit, so the insert is rolled back

    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM item")).scalar_one() == 0
