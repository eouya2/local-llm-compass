"""SQL-first PostgreSQL migrations; DATABASE_URL is never logged or put in ini."""
from alembic import context
from sqlalchemy import create_engine, pool

from database import database_url


if context.is_offline_mode():
    context.configure(url=database_url(), literal_binds=True, dialect_opts={"paramstyle": "named"})
    with context.begin_transaction():
        context.run_migrations()
else:
    def migrate(connection):
        context.configure(connection=connection)
        with context.begin_transaction():
            context.run_migrations()

    supplied = context.config.attributes.get("connection")
    if supplied is not None:
        migrate(supplied)
    else:
        with create_engine(database_url(), poolclass=pool.NullPool, hide_parameters=True).connect() as connection:
            migrate(connection)
