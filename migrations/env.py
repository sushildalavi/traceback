from alembic import context
from sqlalchemy import create_engine

from tracebackEngine.persistence.models import Base
from tracebackEngine.settings import Settings

target_metadata = Base.metadata


def run_migrations_online() -> None:
    engine = create_engine(context.config.get_main_option("sqlalchemy.url") or Settings().databaseUrl)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


run_migrations_online()
