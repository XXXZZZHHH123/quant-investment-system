"""Cross-platform entrypoint to initialize the QIS DuckDB database schema."""

from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

from qis.data.schema import apply_schema


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Initialize QIS DuckDB database.")
    parser.add_argument(
        "--db-path",
        type=Path,
        default=Path("data/db/qis.duckdb"),
        help="Path to the DuckDB database file.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    db_path: Path = args.db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(db_path)) as conn:
        apply_schema(conn)
    print(f"[init_db] Schema initialized at: {db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
