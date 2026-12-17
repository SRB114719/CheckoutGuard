"""CLI entrypoint: ``python -m app.seed``."""

from app.core.config import Settings
from app.core.db import create_db_engine, create_session_factory
from app.seed.demo_data import seed_demo_data


def main() -> None:
    settings = Settings()
    engine = create_db_engine(settings.database_url)
    try:
        session_factory = create_session_factory(engine)
        with session_factory() as db:
            seed_demo_data(db)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
