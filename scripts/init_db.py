"""Cross-platform placeholder entrypoint to initialize the QIS DuckDB database."""

from __future__ import annotations

import argparse
from pathlib import Path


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
    print(f"[init_db] Placeholder entrypoint. Target DB path: {args.db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
