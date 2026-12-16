"""Copy v2 tables to testdev on the same SQL Server; default is read-only preview.

Run with --apply to replace destination rows. The source is never modified.
See COPY_V2_TO_TESTDEV.md for prerequisites and limitations.
"""

import argparse
from decimal import Decimal
import os
from pathlib import Path
import sys


SOURCE = "savingstracker_v2"
DESTINATION = "savingstracker_v2_testdev"


def quote(name):
    return "[" + name.replace("]", "]]") + "]"


def qualified(database, table):
    return ".".join(quote(part) for part in (database, *table))


def odbc_value(value):
    return "{" + value.replace("}", "}}") + "}"


def connection_string():
    server = os.environ.get("DB_SERVER")
    if not server:
        raise RuntimeError("Set DB_SERVER in .env or the environment.")
    values = {
        "DRIVER": os.getenv("DB_DRIVER", "ODBC Driver 17 for SQL Server"),
        "SERVER": server,
        "DATABASE": DESTINATION,
    }
    if os.getenv("DB_TRUSTED_CONNECTION", "yes").lower() == "yes":
        values["Trusted_Connection"] = "yes"
    else:
        values.update(UID=os.getenv("DB_USER", ""), PWD=os.getenv("DB_PASSWORD", ""))
    return ";".join(f"{key}={odbc_value(value)}" for key, value in values.items())


def catalog(cursor, database):
    prefix = quote(database) + ".sys."
    rows = cursor.execute(f"""
        SELECT s.name, t.name, t.temporal_type, t.is_memory_optimized,
               t.is_filetable
        FROM {prefix}tables t JOIN {prefix}schemas s ON s.schema_id=t.schema_id
        WHERE t.is_ms_shipped=0 ORDER BY s.name, t.name
    """).fetchall()
    result = {}
    for schema, name, temporal, memory, filetable in rows:
        if temporal or memory or filetable:
            raise RuntimeError(f"Unsupported special table: {database}.{schema}.{name}")
        columns = cursor.execute(f"""
            SELECT c.name, ts.name, ty.name, c.max_length, c.precision, c.scale,
                   c.is_nullable, c.is_identity, c.is_computed, c.generated_always_type,
                   c.collation_name, c.system_type_id
            FROM {prefix}columns c
            JOIN {prefix}tables t ON t.object_id=c.object_id
            JOIN {prefix}schemas s ON s.schema_id=t.schema_id
            JOIN {prefix}types ty ON ty.user_type_id=c.user_type_id
            JOIN {prefix}schemas ts ON ts.schema_id=ty.schema_id
            WHERE s.name=? AND t.name=? ORDER BY c.column_id
        """, schema, name).fetchall()
        result[(schema, name)] = [tuple(column) for column in columns]
    return result


def plan(source, destination):
    if not source:
        raise RuntimeError("Source has no visible tables; check metadata permissions.")
    for table, columns in source.items():
        if table not in destination:
            raise RuntimeError(f"Destination is missing table {table}; deploy its schema first.")
        if columns != destination[table]:
            raise RuntimeError(f"Column schema differs for {table}; reconcile schemas first.")
        if any(c[9] for c in columns):
            raise RuntimeError(f"Generated-always columns are unsupported: {table}")
    return sorted(source)


def refresh(connection, apply=False):
    cursor = connection.cursor()
    try:
        cursor.execute("SET XACT_ABORT ON; SET LOCK_TIMEOUT 30000;")
        for database in (SOURCE, DESTINATION):
            # Full visibility is necessary to avoid silently skipping tables.
            cursor.execute(f"USE {quote(database)}")
            if cursor.execute("SELECT HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION')").fetchone()[0] != 1:
                raise RuntimeError(f"VIEW DEFINITION permission is required on {database}.")
        source = catalog(cursor, SOURCE)
        destination = catalog(cursor, DESTINATION)
        tables = plan(source, destination)
        print(f"Source: {SOURCE}; destination: {DESTINATION}")
        for table in sorted(destination.keys() - source.keys()):
            print(f"Preserving testdev-only table: {'.'.join(table)}")
        counts = {}
        for table in tables:
            # Keep source data stable throughout the transaction. These locks can
            # block production writers; use a maintenance window for --apply.
            hint = " WITH (TABLOCK, HOLDLOCK)" if apply else ""
            counts[table] = cursor.execute(
                f"SELECT COUNT_BIG(*) FROM {qualified(SOURCE, table)}{hint}"
            ).fetchone()[0]
            old_count = cursor.execute(
                f"SELECT COUNT_BIG(*) FROM {qualified(DESTINATION, table)}"
            ).fetchone()[0]
            print(f"{'.'.join(table)}: {counts[table]} source rows; replacing {old_count} testdev rows")
            # Reject triggers rather than allowing side effects during DELETE/INSERT.
            object_name = ".".join(quote(p) for p in table)
            if cursor.execute("SELECT COUNT(*) FROM sys.triggers WHERE parent_id=OBJECT_ID(?) AND is_disabled=0", object_name).fetchone()[0]:
                raise RuntimeError(f"Enabled destination trigger on {table}; review it before copying.")
            if cursor.execute("""
                SELECT COUNT(*) FROM (
                    SELECT parent_object_id, is_disabled, is_not_trusted FROM sys.foreign_keys
                    UNION ALL
                    SELECT parent_object_id, is_disabled, is_not_trusted FROM sys.check_constraints
                ) c WHERE parent_object_id=OBJECT_ID(?) AND (is_disabled=1 OR is_not_trusted=1)
            """, object_name).fetchone()[0]:
                raise RuntimeError(f"Disabled/untrusted destination constraint on {table}; reconcile first.")
        if not apply:
            print("Dry run complete. No data changed. Use --apply to replace testdev rows.")
            connection.rollback()
            return

        for table in tables:
            cursor.execute(f"ALTER TABLE {qualified(DESTINATION, table)} NOCHECK CONSTRAINT ALL")
        for table in tables:
            cursor.execute(f"DELETE FROM {qualified(DESTINATION, table)}")
        for table in tables:
            target = qualified(DESTINATION, table)
            # Computed and rowversion values are generated by SQL Server.
            columns = ", ".join(quote(c[0]) for c in source[table] if not c[8] and c[11] != 189)
            if not columns:
                raise RuntimeError(f"No writable columns for {table}")
            identity = any(c[7] for c in source[table])
            if identity:
                cursor.execute(f"SET IDENTITY_INSERT {target} ON")
            cursor.execute(f"INSERT INTO {target} ({columns}) SELECT {columns} FROM {qualified(SOURCE, table)}")
            if identity:
                cursor.execute(f"SET IDENTITY_INSERT {target} OFF")
                # Preserve the source counter even when its highest IDs were deleted.
                state = cursor.execute(f"""
                    SELECT CONVERT(varchar(50), i.last_value),
                           CONVERT(varchar(50), i.seed_value),
                           CONVERT(varchar(50), i.increment_value)
                    FROM {quote(SOURCE)}.sys.identity_columns i
                    JOIN {quote(SOURCE)}.sys.tables t ON t.object_id=i.object_id
                    JOIN {quote(SOURCE)}.sys.schemas s ON s.schema_id=t.schema_id
                    WHERE s.name=? AND t.name=?
                """, *table).fetchone()
                initialized = cursor.execute("SELECT last_value FROM sys.identity_columns WHERE object_id=OBJECT_ID(?)", ".".join(quote(p) for p in table)).fetchone()[0]
                if state[0] is not None:
                    reseed = Decimal(state[0]) + (Decimal(state[2]) if initialized is None else 0)
                else:
                    # DELETE leaves an initialized identity; a never-used target
                    # instead uses the reseed value itself for its first insert.
                    reseed = Decimal(state[1]) - (Decimal(state[2]) if initialized is not None else 0)
                literal = target.replace("'", "''")
                cursor.execute(f"DBCC CHECKIDENT (N'{literal}', RESEED, {reseed}) WITH NO_INFOMSGS")
            actual = cursor.execute(f"SELECT COUNT_BIG(*) FROM {target}").fetchone()[0]
            if actual != counts[table]:
                raise RuntimeError(f"Row count mismatch for {table}: {actual} != {counts[table]}")
        for table in tables:
            cursor.execute(f"ALTER TABLE {qualified(DESTINATION, table)} WITH CHECK CHECK CONSTRAINT ALL")
        connection.commit()
        print("Copy committed. Source unchanged; testdev row counts and constraints validated.")
    except BaseException:
        connection.rollback()
        raise
    finally:
        cursor.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="Replace testdev rows and commit")
    mode.add_argument("--dry-run", action="store_true", help="Preview only (the default)")
    args = parser.parse_args()
    from dotenv import load_dotenv
    import pyodbc

    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    connection = pyodbc.connect(connection_string(), autocommit=False, timeout=15)
    try:
        refresh(connection, apply=args.apply)
    finally:
        connection.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Copy failed (uncommitted changes rolled back): {exc}", file=sys.stderr)
        sys.exit(1)
