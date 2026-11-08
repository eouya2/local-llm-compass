"""Explicit database connection; importing the API never connects or creates tables."""
import os

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url


def database_url():
    value = os.environ.get("DATABASE_URL")
    if not value or make_url(value).drivername != "postgresql+psycopg":
        raise ValueError("DATABASE_URL must use postgresql+psycopg")
    return value


def engine():
    return create_engine(database_url(), pool_pre_ping=True, hide_parameters=True)
