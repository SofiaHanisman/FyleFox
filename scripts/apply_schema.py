"""Apply db/schema.sql to the database configured in backend/.env.

Usage (from backend/):
    python -m scripts.apply_schema            # apply
    python -m scripts.apply_schema --dry-run  # apply inside a transaction, then roll back

The schema is idempotent, so running it again is safe. Everything runs in a
single transaction: if any statement fails, nothing is changed.
"""

import argparse
import sys
from pathlib import Path

import psycopg

from app.core.config import get_settings

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "db" / "schema.sql"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="roll back instead of committing")
    args = parser.parse_args()

    settings = get_settings()
    sql = SCHEMA_PATH.read_text(encoding="utf-8")

    target = f"{settings.database_user}@{settings.database_host}:{settings.database_port}/{settings.database_name}"
    print(f"Applying {SCHEMA_PATH.name} to {target} ...")

    try:
        # Pass credentials as keyword args (not a URL) so special characters in
        # the password don't need escaping.
        with psycopg.connect(
            host=settings.database_host,
            port=settings.database_port,
            dbname=settings.database_name,
            user=settings.database_user,
            password=settings.database_password,
            sslmode=settings.database_sslmode,
            connect_timeout=15,
        ) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                cur.execute(
                    "SELECT count(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                )
                (table_count,) = cur.fetchone()

            if args.dry_run:
                conn.rollback()
                print(f"Dry run OK: schema is valid ({table_count} tables). Rolled back.")
            else:
                conn.commit()
                print(f"Done. public schema now has {table_count} tables.")
    except psycopg.Error as exc:
        print(f"Failed, nothing was changed:\n{exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
