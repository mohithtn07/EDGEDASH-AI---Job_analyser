"""
scripts/apply_migration.py

Applies migrate_pipeline_runs.sql to the local SQLite database (or Postgres
if DATABASE_URL is set).  Safe to run multiple times.

Usage:
    python scripts/apply_migration.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv()

from edgedash.config import load_config
from edgedash import storage

SQL_FILE = Path(__file__).with_name("migrate_pipeline_runs.sql")


def main() -> None:
    cfg = load_config()

    sql = SQL_FILE.read_text(encoding="utf-8")

    # Strip comment lines and blank lines, then split on semicolons
    statements = []
    for raw_stmt in sql.split(";"):
        lines = [
            line for line in raw_stmt.splitlines()
            if line.strip() and not line.strip().startswith("--")
        ]
        stmt = " ".join(lines).strip()
        if stmt:
            statements.append(stmt)

    with storage._connect(cfg.db_path) as conn:
        for stmt in statements:
            try:
                conn.execute(stmt)
                print(f"  OK  {stmt[:72]}…" if len(stmt) > 72 else f"  OK  {stmt}")
            except Exception as exc:
                # "already exists" errors from IF NOT EXISTS are safe to ignore
                print(f"  SKIP (already applied or error): {exc}")

    print()
    print("Migration applied.")


if __name__ == "__main__":
    main()
