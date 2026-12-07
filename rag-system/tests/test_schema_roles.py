"""Integration checks for rag_system_svc's least-privilege isolation.

Mirrors database/tests/test_service_roles.py's check_role() pattern exactly
(same queries/assertions), duplicated here rather than imported because this
is rag-system's own, separately-versioned test suite -- same reasoning as
migrations/0001_init.sql being self-contained rather than editing the shared
database/bootstrap/service_roles.sql.

Run against the REAL deployed rag_system/rag_system_svc after
`docker compose up rag-migrate` -- not the disposable rag_system_test schema
used by the other test files here, since this specifically validates the
actually-granted privileges, not application logic.
"""

import os
from pathlib import Path

import psycopg2
import psycopg2.sql
import pytest

ROOT = Path(__file__).resolve().parents[2]


def load_root_env() -> dict[str, str]:
    values: dict[str, str] = {}
    env_path = ROOT / ".env"
    if env_path.exists():
        for line in env_path.read_text(encoding="utf-8-sig").splitlines():
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key, value = stripped.split("=", 1)
                values[key.strip()] = value.strip()
    return values


def required_secret(name: str, root_env: dict[str, str]):
    value = os.environ.get(name) or root_env.get(name)
    if not value:
        pytest.skip(f"Missing {name}; add it to the root .env file (skipping DB-backed test)")
    return value


def check_role(role: str, password: str, own_schema: str, other_schemas: list[str]) -> None:
    conn = psycopg2.connect(
        host=os.environ.get("PGHOST", "127.0.0.1"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "platform"),
        user=role,
        password=password,
    )
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication "
                "FROM pg_roles WHERE rolname = current_user"
            )
            assert cursor.fetchone() == (False, False, False, False)

            cursor.execute(
                "SELECT has_schema_privilege(current_user, %s, 'USAGE'), "
                "has_schema_privilege(current_user, %s, 'CREATE')",
                (own_schema, own_schema),
            )
            assert cursor.fetchone() == (True, False)

            for other_schema in other_schemas:
                cursor.execute("SELECT has_schema_privilege(current_user, %s, 'USAGE')", (other_schema,))
                assert cursor.fetchone() == (False,), f"{role} should not have USAGE on {other_schema}"

            cursor.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename",
                (own_schema,),
            )
            own_tables = [row[0] for row in cursor.fetchall()]
            assert own_tables, f"No tables found in {own_schema}"
            for table in own_tables:
                cursor.execute(
                    "SELECT has_table_privilege(current_user, %s, 'SELECT,INSERT,UPDATE,DELETE')",
                    (f"{own_schema}.{table}",),
                )
                assert cursor.fetchone()[0], f"{role} lacks DML privileges on {own_schema}.{table}"
                cursor.execute(
                    psycopg2.sql.SQL("SELECT * FROM {}.{} LIMIT 0").format(
                        psycopg2.sql.Identifier(own_schema),
                        psycopg2.sql.Identifier(table),
                    )
                )

            # Use relation OIDs here: resolving a qualified table name itself
            # correctly fails when the role has no USAGE on the other schema.
            for other_schema in other_schemas:
                cursor.execute(
                    "SELECT c.oid, c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = %s AND c.relkind IN ('r', 'p') ORDER BY c.relname",
                    (other_schema,),
                )
                for table_oid, table in cursor.fetchall():
                    cursor.execute("SELECT has_table_privilege(current_user, %s, 'SELECT')", (table_oid,))
                    assert not cursor.fetchone()[0], f"{role} can read {other_schema}.{table}"
    finally:
        conn.close()


def check_no_schema_access(role: str, password: str, schema: str) -> None:
    conn = psycopg2.connect(
        host=os.environ.get("PGHOST", "127.0.0.1"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PGDATABASE", "platform"),
        user=role,
        password=password,
    )
    try:
        with conn.cursor() as cursor:
            try:
                cursor.execute("SELECT has_schema_privilege(current_user, %s, 'USAGE')", (schema,))
            except psycopg2.errors.InvalidSchemaName:
                # rag-migrate hasn't been run against this database yet --
                # the schema genuinely doesn't exist, so "can't read it" is
                # trivially true. Same "not deployed yet" precondition as
                # required_secret's skip above, just discovered a different
                # way (missing schema instead of missing password).
                conn.rollback()
                pytest.skip(f"schema {schema} does not exist yet -- run `docker compose up rag-migrate` first")
            assert cursor.fetchone() == (False,), f"{role} should not have USAGE on {schema}"
    finally:
        conn.close()


def test_rag_system_svc_isolated_from_other_schemas() -> None:
    root_env = load_root_env()
    check_role(
        "rag_system_svc",
        required_secret("RAG_SYSTEM_DB_PASSWORD", root_env),
        "rag_system",
        ["iam", "pii", "edutrack"],
    )


def test_other_service_roles_cannot_read_rag_system() -> None:
    root_env = load_root_env()
    check_no_schema_access("central_iam_svc", required_secret("CENTRAL_IAM_DB_PASSWORD", root_env), "rag_system")
    check_no_schema_access("pii_svc", required_secret("PII_DB_PASSWORD", root_env), "rag_system")


if __name__ == "__main__":
    test_rag_system_svc_isolated_from_other_schemas()
    test_other_service_roles_cannot_read_rag_system()
    print("rag-system service-role isolation checks passed.")
