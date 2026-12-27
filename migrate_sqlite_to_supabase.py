import argparse
import os
import sqlite3
from datetime import datetime

import db


def migrate(source_path):
    if not db.SUPABASE_DB_URL:
        raise RuntimeError("Set SUPABASE_DB_URL in .env before running this migration.")
    if not os.path.isfile(source_path):
        raise FileNotFoundError(f"SQLite database not found: {source_path}")

    backup_dir = os.environ.get(
        "BACKUP_DIR", os.path.join(db.BASE_DIR, "backups"))
    os.makedirs(backup_dir, exist_ok=True)
    backup_path = os.path.join(
        backup_dir, f"rental-before-supabase-{datetime.now():%Y%m%d-%H%M%S}.db")
    source = sqlite3.connect(source_path)
    source.row_factory = sqlite3.Row
    source.execute("PRAGMA foreign_keys = ON")
    try:
        backup = sqlite3.connect(backup_path)
        try:
            source.backup(backup)
        finally:
            backup.close()
        db.init_sqlite_connection(source, seed_sample=False)
        db.init_db()

        destination = db.PostgresConnection(db.SUPABASE_DB_URL)
        try:
            destination.execute("BEGIN IMMEDIATE")
            occupied = {
                table: destination.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in db.DB_TABLES
            }
            nonempty = {table: count for table, count in occupied.items() if count}
            if nonempty:
                raise RuntimeError(
                    "Supabase tables are not empty; migration stopped without changing them: "
                    + ", ".join(f"{table}={count}" for table, count in nonempty.items())
                )

            totals = {}
            for table in db.DB_TABLES:
                rows = source.execute(f"SELECT * FROM {table}").fetchall()
                if not rows:
                    totals[table] = 0
                    continue
                columns = rows[0].keys()
                names = ",".join(columns)
                placeholders = ",".join("?" for _ in columns)
                destination.executemany(
                    f"INSERT INTO {table} ({names}) VALUES ({placeholders})",
                    [tuple(row[column] for column in columns) for row in rows],
                )
                totals[table] = len(rows)

            for table, expected in totals.items():
                actual = destination.execute(
                    f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                if actual != expected:
                    raise RuntimeError(
                        f"Row-count mismatch for {table}: copied {actual}, expected {expected}.")

            for table in db.ID_TABLES:
                destination.execute(
                    f"""SELECT setval(
                           pg_get_serial_sequence('public.{table}', 'id'),
                           COALESCE((SELECT MAX(id) FROM {table}), 1),
                           (SELECT MAX(id) IS NOT NULL FROM {table})
                       )"""
                )
            destination.commit()
        except Exception:
            destination.rollback()
            raise
        finally:
            destination.close()
    finally:
        source.close()

    print(f"SQLite backup created at: {backup_path}")
    print("Migrated row counts:")
    for table, count in totals.items():
        print(f"  {table}: {count}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Copy the local rental SQLite database to an empty Supabase project.")
    parser.add_argument(
        "--source", default=db.DB_PATH,
        help="Path to the local SQLite database (default: rental.db).")
    args = parser.parse_args()
    migrate(args.source)
