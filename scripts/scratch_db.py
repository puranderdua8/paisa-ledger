"""Create an empty, migrated database from scratch, replacing one of the same name.

The ledger cannot be emptied (it is append-only), so anything that needs clean books, such
as the reconciliation tests and the performance run, builds its own database. This needs
the Postgres superuser; the roles come from db/init/01-roles.sql.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parent.parent


def admin_url() -> str:
    return os.environ.get(
        "ADMIN_DATABASE_URL", "postgresql://postgres:postgres@localhost:5544/postgres"
    )


def url_for(database: str, role: str, password: str) -> str:
    """A connection URL to `database` on the same server as the admin URL."""
    host = urlsplit(admin_url()).netloc.rsplit("@", 1)[-1]
    return urlunsplit(("postgresql", f"{role}:{password}@{host}", f"/{database}", "", ""))


def app_url(database: str) -> str:
    return url_for(database, "ledger_app", "app")


def owner_url(database: str) -> str:
    return url_for(database, "ledger_owner", "owner")


def drop(database: str) -> None:
    with psycopg.connect(admin_url(), autocommit=True) as conn:
        name = sql.Identifier(database)
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))


def create(database: str) -> None:
    drop(database)
    name = sql.Identifier(database)
    with psycopg.connect(admin_url(), autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {} OWNER ledger_owner").format(name))

    # The same schema grants the init script gives paisa_test.
    grants = (ROOT / "db/init/01-roles.sql").read_text().split("\\connect paisa_test\n", 1)[1]
    admin = urlsplit(admin_url())
    with psycopg.connect(urlunsplit(admin._replace(path=f"/{database}")), autocommit=True) as conn:
        conn.execute(grants)

    with psycopg.connect(owner_url(database), autocommit=True) as conn:
        # dbmate's bookkeeping table: a migration revokes writes on it.
        conn.execute("CREATE TABLE schema_migrations (version varchar(128) PRIMARY KEY)")
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            up = path.read_text().split("-- migrate:down", 1)[0]
            with conn.transaction():
                conn.execute(up)
                conn.execute(
                    "INSERT INTO schema_migrations VALUES (%s)", (path.name.split("_")[0],)
                )
