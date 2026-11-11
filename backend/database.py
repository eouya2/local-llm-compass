"""Explicit database connection; importing the API never connects or creates tables."""
import os
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError


def database_url():
    value = os.environ.get("DATABASE_URL")
    if not value or make_url(value).drivername != "postgresql+psycopg":
        raise ValueError("DATABASE_URL must use postgresql+psycopg")
    return value


def engine():
    return create_engine(database_url(), pool_pre_ping=True, hide_parameters=True,
                         connect_args={"connect_timeout": 2, "options": "-c statement_timeout=2000"})


def is_ready():
    """Read-only: connection and exact migration heads, without exposing DB diagnostics."""
    connection_engine = None
    try:
        config = Config(str(Path(__file__).with_name("alembic.ini")))
        expected = set(ScriptDirectory.from_config(config).get_heads())
        connection_engine = engine()
        with connection_engine.connect() as connection:
            installed = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
        return bool(expected) and installed == expected
    except (SQLAlchemyError, ValueError, OSError, CommandError):
        return False
    finally:
        if connection_engine is not None:
            connection_engine.dispose()
