"""Create (or re-secure) the SELECT-only role the public API connects with.

Run by the trusted seeder with the owner/seeding credentials, never by the public server. The role
gets: LOGIN, no superuser/createdb/createrole/replication/bypassrls, a connection limit, a
statement timeout and read-only transactions as ROLE-level defaults (so a client that skips the
API's own guard still cannot write), CONNECT on the demo database, USAGE on schema `public`, and
SELECT on its tables. PUBLIC loses CREATE on the schema and TEMPORARY on the database.

Re-run it after a migration adds a table (there are no default privileges on purpose). The
password is a SecretStr, is sent only inside the CREATE/ALTER statement and is never logged.
`verify.verify_role` then checks the EFFECTIVE privileges as PostgreSQL reports them.
"""

import re

from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Engine

ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]{2,40}$")
MIN_PASSWORD_CHARS = 16
CONNECTION_LIMIT = 10  # the API's pool can open at most POOL_SIZE + MAX_OVERFLOW = 10
STATEMENT_TIMEOUT = "10s"
IDLE_IN_TRANSACTION_TIMEOUT = "30s"


class RoleError(ValueError):
    """Fixed text; never contains the password."""


def provision_readonly_role(engine: Engine, *, role: str, password: SecretStr) -> None:
    if not ROLE_NAME.fullmatch(role):
        raise RoleError("the read-only role name must be lowercase letters, digits and _")
    secret = password.get_secret_value()
    if len(secret) < MIN_PASSWORD_CHARS:
        raise RoleError(
            f"the read-only role's password needs at least {MIN_PASSWORD_CHARS} characters"
        )
    raw = engine.raw_connection()
    try:
        conn = raw.driver_connection
        assert conn is not None
        r = sql.Identifier(role)
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_database(), (SELECT count(*) FROM pg_roles WHERE rolname = %s)",
                (role,),
            )
            row = cur.fetchone()
            assert row is not None
            database, exists = sql.Identifier(row[0]), row[1] > 0
            attributes = sql.SQL(
                "LOGIN PASSWORD {pw} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS "
                "INHERIT CONNECTION LIMIT {limit}"
            ).format(pw=sql.Literal(secret), limit=sql.Literal(CONNECTION_LIMIT))
            verb = "ALTER" if exists else "CREATE"
            cur.execute(sql.SQL(f"{verb} ROLE {{r}} ").format(r=r) + attributes)
            for setting, value in (
                ("default_transaction_read_only", "on"),
                ("statement_timeout", STATEMENT_TIMEOUT),
                ("idle_in_transaction_session_timeout", IDLE_IN_TRANSACTION_TIMEOUT),
            ):
                cur.execute(
                    sql.SQL("ALTER ROLE {r} SET {s} = {v}").format(
                        r=r, s=sql.Identifier(setting), v=sql.Literal(value)
                    )
                )
            for statement in (
                "REVOKE ALL ON DATABASE {d} FROM PUBLIC",
                "REVOKE CREATE ON SCHEMA public FROM PUBLIC",
                "GRANT CONNECT ON DATABASE {d} TO {r}",
                "GRANT USAGE ON SCHEMA public TO {r}",
                "REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {r}",
                "GRANT SELECT ON ALL TABLES IN SCHEMA public TO {r}",
            ):
                cur.execute(sql.SQL(statement).format(d=database, r=r))
        conn.commit()
    finally:
        raw.close()
