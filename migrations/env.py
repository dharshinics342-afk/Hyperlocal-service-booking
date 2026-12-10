"""Alembic environment for explicit schema migrations."""

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from database_urls import prepare_database_url
from models import metadata


config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = metadata


def _database_url():
    """Use DATABASE_URL when supplied; otherwise use the safe ini URL.

    The checked-in default is an in-memory SQLite database so a bare Alembic
    command cannot accidentally target the application's real local database.
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    return url or config.get_main_option("sqlalchemy.url")


def run_migrations_offline():
    database_url, _connection_options = prepare_database_url(_database_url())
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    database_url, connection_options = prepare_database_url(_database_url())
    connectable = create_engine(
        database_url,
        poolclass=pool.NullPool,
        **connection_options,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
