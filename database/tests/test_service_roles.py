"""Integration checks for least-privilege PostgreSQL service roles.

Run after ``docker compose run --rm migrate``.  Passwords are read from the
untracked root ``.env`` file and are never printed.
"""

import os
from pathlib import Path

import psycopg2
import psycopg2.sql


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


def required_secret(name: str, root_env: dict[str, str]) -> str:
    value = os.environ.get(name) or root_env.get(name)
    if not value:
        raise RuntimeError(f"Missing {name}; add it to the root .env file")
    return value


def check_role(role: str, password: str, own_schema: str, other_schema: str) -> None:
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
                "has_schema_privilege(current_user, %s, 'CREATE'), "
                "has_schema_privilege(current_user, %s, 'USAGE')",
                (own_schema, own_schema, other_schema),
            )
            assert cursor.fetchone() == (True, False, False)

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
            cursor.execute(
                "SELECT c.oid, c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relkind IN ('r', 'p') ORDER BY c.relname",
                (other_schema,),
            )
            for table_oid, table in cursor.fetchall():
                cursor.execute(
                    "SELECT has_table_privilege(current_user, %s, 'SELECT')",
                    (table_oid,),
                )
                assert not cursor.fetchone()[0], f"{role} can read {other_schema}.{table}"
    finally:
        conn.close()


def test_service_role_isolation() -> None:
    root_env = load_root_env()
    check_role(
        "central_iam_svc",
        required_secret("CENTRAL_IAM_DB_PASSWORD", root_env),
        "iam",
        "pii",
    )
    check_role(
        "pii_svc",
        required_secret("PII_DB_PASSWORD", root_env),
        "pii",
        "iam",
    )


if __name__ == "__main__":
    test_service_role_isolation()
    print("PostgreSQL service-role isolation checks passed.")
